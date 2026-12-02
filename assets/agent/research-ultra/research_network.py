"""Authorization-scoped, workstation-local research network; task execution stays in project ledgers."""

import argparse
from contextvars import ContextVar
from contextlib import ExitStack, closing, contextmanager
import json
import os
from pathlib import Path
import re
import sqlite3
import sys
import time
from unicodedata import normalize
from uuid import uuid4

from network_task_binding import binding_target, prepare_binding, registered_binding, require_resource_envelope
from research_continuation import SESSION_OPERATIONS, Continuations, SessionLaunches, resume
from research_project import Project, validate_origin
from task_protocol import (COLLAB_KIND, COLLAB_PATH, STATE_DIR, Store, TaskError, bindings, bounded_int,
                           checkout_digest, fingerprint, gate_reason, ident, json_text, keys, require, resources)

INTERACTIVE_SCOPES = frozenset(("discover", "message", "delegation", "team", "knowledge", "impact"))
SCOPES = INTERACTIVE_SCOPES | {"knowledge_contribute", "knowledge_review", "governance"}
CONTACT_SCOPES = frozenset(("discover", "message"))
TOPICS = frozenset(("coordination", "evidence_request", "evidence", "experiment_result", "disagreement", "falsification",
                    "correction", "dependency", "handoff", "review"))
RESPONSES = frozenset(("accept", "refuse", "defer", "need_evidence", "partial", "transfer"))
LIMIT = 64
MAX_REVISION = 2**31 - 1
MAX_SEQ = 2**53 - 1
GOAL_TRAILER = "\n\n[Research Ultra frozen goal]\n"
_proofs = ContextVar("collaboration_proofs", default=None)
SCHEMA = """
CREATE TABLE projects(id TEXT PRIMARY KEY, path TEXT NOT NULL UNIQUE, enrolled REAL NOT NULL);
CREATE TABLE grants(a TEXT NOT NULL REFERENCES projects(id), b TEXT NOT NULL REFERENCES projects(id),
    scopes TEXT NOT NULL, since INTEGER NOT NULL, PRIMARY KEY(a,b));
CREATE TABLE actors(id TEXT PRIMARY KEY, project TEXT NOT NULL REFERENCES projects(id), session TEXT NOT NULL,
    root TEXT NOT NULL, native TEXT NOT NULL, parent TEXT, role TEXT NOT NULL, depth INTEGER NOT NULL,
    status TEXT NOT NULL, seen REAL NOT NULL, model TEXT, effort TEXT, profile TEXT NOT NULL DEFAULT '{}', UNIQUE(project,session));
CREATE INDEX actors_project ON actors(project,seen DESC);
CREATE TABLE events(seq INTEGER PRIMARY KEY AUTOINCREMENT, at REAL NOT NULL, kind TEXT NOT NULL,
    actor TEXT REFERENCES actors(id), subject INTEGER, data TEXT NOT NULL);
CREATE TABLE deliveries(actor TEXT NOT NULL REFERENCES actors(id), event INTEGER NOT NULL REFERENCES events(seq),
    ack REAL, PRIMARY KEY(actor,event));
CREATE INDEX deliveries_unread ON deliveries(actor,event) WHERE ack IS NULL;
CREATE TABLE accesses(actor TEXT NOT NULL REFERENCES actors(id), subject INTEGER NOT NULL REFERENCES events(seq),
    event INTEGER NOT NULL REFERENCES events(seq), PRIMARY KEY(actor,subject));
CREATE TABLE intents(actor TEXT NOT NULL REFERENCES actors(id), kind TEXT NOT NULL, key TEXT NOT NULL,
    digest TEXT NOT NULL, event INTEGER NOT NULL REFERENCES events(seq), PRIMARY KEY(actor,kind,key));
CREATE TABLE messages(id INTEGER PRIMARY KEY REFERENCES events(seq), sender TEXT NOT NULL REFERENCES actors(id),
    recipients TEXT NOT NULL, topic TEXT NOT NULL, body TEXT NOT NULL, reply_to INTEGER REFERENCES messages(id),
    team INTEGER, request INTEGER, pins TEXT NOT NULL, valid INTEGER NOT NULL DEFAULT 1);
CREATE TABLE requests(id INTEGER PRIMARY KEY REFERENCES events(seq), sender TEXT NOT NULL REFERENCES actors(id),
    recipient TEXT NOT NULL REFERENCES actors(id), reviewer TEXT NOT NULL REFERENCES actors(id),
    revision INTEGER NOT NULL, state TEXT NOT NULL, scope TEXT NOT NULL, document TEXT NOT NULL,
    pins TEXT NOT NULL, deps TEXT NOT NULL, team INTEGER, task TEXT, task_revision INTEGER,
    delivery TEXT, witness TEXT);
CREATE INDEX requests_sender ON requests(sender,id DESC);
CREATE INDEX requests_recipient ON requests(recipient,id DESC);
CREATE TABLE teams(id INTEGER PRIMARY KEY REFERENCES events(seq), owner TEXT NOT NULL REFERENCES actors(id),
    title TEXT NOT NULL, members TEXT NOT NULL);
PRAGMA application_id=1381322309;
PRAGMA user_version=1;
"""
ACCESS_SCHEMA = (
    """CREATE TABLE IF NOT EXISTS access_requests(
        id INTEGER PRIMARY KEY REFERENCES events(seq), sender TEXT NOT NULL REFERENCES actors(id),
        recipient TEXT NOT NULL REFERENCES actors(id), scopes TEXT NOT NULL, revision INTEGER NOT NULL,
        state TEXT NOT NULL DEFAULT 'pending', decision INTEGER REFERENCES events(seq))""",
    "CREATE INDEX IF NOT EXISTS access_pending ON access_requests(recipient,id) WHERE state='pending'",
    "CREATE INDEX IF NOT EXISTS access_main_sessions ON actors(session) WHERE role='main'",
)
REBIND_SCHEMA = (
    """CREATE TABLE IF NOT EXISTS checkout_rebinds(
        old_path TEXT PRIMARY KEY,path TEXT NOT NULL UNIQUE,project TEXT NOT NULL REFERENCES projects(id),
        scope TEXT NOT NULL,ledger TEXT NOT NULL,bank TEXT NOT NULL,done INTEGER NOT NULL DEFAULT 0)""",
    """CREATE TRIGGER IF NOT EXISTS guard_checkout_rebind BEFORE INSERT ON projects
        WHEN EXISTS(SELECT 1 FROM checkout_rebinds WHERE old_path=new.path OR (path=new.path AND done=0))
        BEGIN SELECT RAISE(ABORT,'checkout path is retired or reserved for rebind'); END""",
)
COMPAT_MARKER = "network_explicit_access_decision"
GOAL_TABLE = """CREATE TABLE IF NOT EXISTS message_goals(
    message INTEGER PRIMARY KEY REFERENCES messages(id), goal TEXT NOT NULL)"""


def frozen_goal(raw):
    try:
        goal = load(raw)
        require(type(goal) is dict and goal.keys() == {"id", "revision", "title", "criterion"}, "incomplete frozen goal")
        ident(goal["id"])
        bounded_int(goal["revision"], 1, MAX_REVISION, "goal revision")
        label(goal["title"], 120, "goal title")
        label(goal["criterion"], 1200, "goal criterion")
        return goal
    except (ValueError, TypeError):
        return None


def goal_receipt_guard(subject):
    return f"""EXISTS(SELECT 1 FROM message_goals g JOIN messages m ON m.id=g.message WHERE g.message={subject}
        AND CASE WHEN json_valid(g.goal) THEN (
            json_type(g.goal,'$.id') IS NOT 'text' OR json_type(g.goal,'$.revision') IS NOT 'integer'
            OR json_type(g.goal,'$.title') IS NOT 'text' OR json_type(g.goal,'$.criterion') IS NOT 'text'
            OR json_extract(g.goal,'$.id') GLOB '*[^a-zA-Z0-9_-]*' OR length(json_extract(g.goal,'$.id')) NOT BETWEEN 1 AND 72
            OR json_extract(g.goal,'$.revision') NOT BETWEEN 1 AND {MAX_REVISION}
            OR length(trim(json_extract(g.goal,'$.title'))) NOT BETWEEN 1 AND 120
            OR length(trim(json_extract(g.goal,'$.criterion'))) NOT BETWEEN 1 AND 1200
            OR (SELECT count(*) FROM json_each(g.goal))<>4
            OR substr(m.body,-length(char(10)||char(10)||'[Research Ultra frozen goal]'||char(10)||g.goal))
                <>char(10)||char(10)||'[Research Ultra frozen goal]'||char(10)||g.goal
        ) ELSE 1 END)"""


def path_key(path):
    return os.path.normcase(str(Path(path).resolve(strict=True)))


def label(value, size, name):
    require(isinstance(value, str) and 0 < len(value) <= size and value.strip() and
            all(c.isprintable() or c in "\r\n\t" for c in value), f"invalid {name}")
    return value


def seq(value):
    return bounded_int(value, 1, MAX_SEQ, "network ID")


def tokens(raw):
    require(isinstance(raw, list) and len(raw) <= 16, "supply up to 16 tags")
    return sorted(set(label(term, 64, "tag").strip().casefold() for term in raw))


def load(value, default=None):
    return json.loads(value) if value is not None else default


@contextmanager
def workstation_snapshot():
    from workstation_queue import DB_NAME, regular, root_path

    root = root_path()
    marker, path = regular(root, "owner.json"), regular(root, DB_NAME)
    with ExitStack() as stack:
        db = None
        if path.exists():
            db = stack.enter_context(closing(sqlite3.connect(path.as_uri() + "?mode=rw", uri=True, timeout=1, isolation_level=None)))
            db.execute("BEGIN IMMEDIATE")
            require(db.execute("PRAGMA user_version").fetchone()[0] == 1, "unsupported workstation queue")
        yield db, marker


def require_quiescent_checkout(store, workstation, paths):
    queue, marker = workstation
    if marker.exists():
        owner = json.loads(marker.read_bytes())
        managed_queue = owner == {"queue": 1} and queue is not None
        other_owner = isinstance(owner, dict) and isinstance(owner.get("project"), str) and os.path.normcase(owner["project"]) not in paths
        require(managed_queue or other_owner, "checkout has an outstanding workstation owner")
    if queue is not None:
        for query in ("SELECT project FROM waves WHERE state IN ('waiting','running','fenced')", "SELECT project FROM external"):
            require(not any(os.path.normcase(row[0]) in paths for row in queue.execute(query)),
                    "checkout has staged or active workstation work")
    require(not store.db.execute("SELECT 1 FROM tasks WHERE state IN ('claimed','running','external','uncertain') LIMIT 1").fetchone(),
            "checkout has claimed, running, external or uncertain tasks")
    require((store.setting("supervisor") or {}).get("state") not in ("running", "fenced"), "checkout has an outstanding task supervisor")
    for table, condition in (("ru_assignments", "owner IS NOT NULL"), ("ru_blind_pairs", "state='running'")):
        if store.db.execute("SELECT 1 FROM sqlite_schema WHERE type='table' AND name=?", (table,)).fetchone():
            require(not store.db.execute(f"SELECT 1 FROM {table} WHERE {condition} LIMIT 1").fetchone(),
                    "checkout has an active project lease or blind dispatch")


def require_registry_seed(path):
    if path.name.casefold() == "collaboration.sqlite":
        catalog = path.with_name("research-assets.sqlite")
        require(not os.path.lexists(catalog), "collaboration registry is missing or uninitialized while its research asset catalog exists")


class Network:
    def __init__(self, path, project=None, knowledge=None, *, create=False, read_only=False, prepare=False):
        self.path = Path(path)
        require(self.path.is_absolute() and self.path == self.path.resolve() and not self.path.is_junction(), "redirected network database")
        registry_present = self.path.is_file()
        require(create or registry_present, "collaboration network is not enrolled")
        if create and not registry_present:
            require_registry_seed(self.path)
        self.knowledge = Path(knowledge) if knowledge else None
        self.signal_dir = self.path.with_name(self.path.name + ".signals")
        mode = "ro" if read_only else "rwc" if create and not registry_present else "rw"
        self.db = sqlite3.connect(self.path.as_uri() + f"?mode={mode}", uri=True, isolation_level=None, timeout=1)
        self.db.row_factory = sqlite3.Row
        self.changed = set()
        try:
            self.db.execute("PRAGMA foreign_keys=ON")
            if create:
                self.db.execute("PRAGMA journal_mode=WAL")
                self.db.execute("BEGIN IMMEDIATE")
                try:
                    if self.db.execute("PRAGMA user_version").fetchone()[0] == 0:
                        require_registry_seed(self.path)
                        for statement in SCHEMA.split(";"):
                            if statement.strip():
                                self.db.execute(statement)
                    self.db.commit()
                except BaseException:
                    self.db.rollback()
                    raise
            require(self.db.execute("PRAGMA application_id").fetchone()[0] == 1381322309 and
                    self.db.execute("PRAGMA user_version").fetchone()[0] == 1, "unsupported collaboration schema")
            self.project = path_key(project) if project else None
            own = self.db.execute("SELECT id FROM projects WHERE path=?", (self.project,)).fetchone()
            self.project_id = own[0] if own else None
            self.grant_epochs, self.local_projects, self.access_requests = self.db.execute("""SELECT
                EXISTS(SELECT 1 FROM sqlite_schema WHERE name='grant_epochs' AND type='table'),
                EXISTS(SELECT 1 FROM sqlite_schema WHERE name='local_projects' AND type='table'),
                EXISTS(SELECT 1 FROM sqlite_schema WHERE name='access_requests' AND type='table')""").fetchone()
            if not read_only and (create or prepare) and not self.compat_ready():
                self.prepare_compatibility()
            self.message_goals = self.has_table("message_goals")
        except BaseException:
            self.db.close()
            raise

    def __enter__(self):
        return self

    def __exit__(self, *_error):
        self.db.close()

    @contextmanager
    def transaction(self, *, write=False, verify_binding=True):
        self.db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
        try:
            if verify_binding and self.project_id is not None:
                self.enrolled()
            yield
            self.db.commit()
        except BaseException:
            self.db.rollback()
            self.changed.clear()
            raise
        if write:
            for recipient in self.changed:
                try:
                    self.signal(recipient, create=True).touch()
                except (OSError, TaskError):
                    pass  # The committed recipient cursor remains available after notification loss.
            self.changed.clear()

    def has_table(self, name):
        return self.db.execute("SELECT 1 FROM sqlite_schema WHERE type='table' AND name=?", (name,)).fetchone() is not None

    def compat_ready(self):
        return self.db.execute("SELECT 1 FROM sqlite_schema WHERE type='trigger' AND name=?", (COMPAT_MARKER,)).fetchone() is not None

    def implicit_approvals(self, project=None):
        if not self.access_requests:
            return []
        return [dict(row) | {"scopes": load(row["scopes"])} for row in self.db.execute("""SELECT r.id AS request,
            e.seq AS decision, e.at, s.project AS source, t.project AS target, r.scopes,
            (SELECT g.seq FROM events g WHERE g.kind='grant_changed' AND g.subject=r.id AND g.seq<e.seq ORDER BY g.seq DESC LIMIT 1) AS grant_epoch
            FROM access_requests r JOIN events e ON e.seq=r.decision JOIN actors s ON s.id=r.sender JOIN actors t ON t.id=r.recipient
            WHERE e.kind='access_decided' AND json_extract(e.data,'$.answer')='timeout' AND json_extract(e.data,'$.state')='approved'
            AND (? IS NULL OR s.project=? OR t.project=?) ORDER BY e.seq DESC""", (project, project, project))]

    def prepare_compatibility(self):
        with self.transaction(write=True, verify_binding=False):
            self.access_requests = self.has_table("access_requests")
            self.grant_epochs = self.has_table("grant_epochs")
            if self.compat_ready():
                return
            self.db.execute(GOAL_TABLE)
            for row in list(self.db.execute("SELECT m.id,m.body,g.goal FROM message_goals g JOIN messages m ON m.id=g.message")):
                goal = frozen_goal(row["goal"])
                trailer = GOAL_TRAILER + json_text(goal) if goal is not None else None
                if trailer and row["body"].endswith(trailer) and row["goal"] == json_text(goal):
                    continue
                if trailer and GOAL_TRAILER not in row["body"]:
                    self.db.execute("UPDATE messages SET body=? WHERE id=?", (row["body"] + trailer, row["id"]))
                    self.db.execute("UPDATE message_goals SET goal=? WHERE message=?", (json_text(goal), row["id"]))
                # An older reader may have opened or acknowledged the body without seeing the criterion.
                self.db.execute("DELETE FROM accesses WHERE subject=?", (row["id"],))
                self.db.execute("UPDATE deliveries SET ack=NULL WHERE event=?", (row["id"],))
                self.changed.update(item[0] for item in self.db.execute("SELECT actor FROM deliveries WHERE event=?", (row["id"],)))
            self.db.execute(f"""CREATE TRIGGER network_complete_goal_read BEFORE INSERT ON accesses
                WHEN {goal_receipt_guard('new.subject')} BEGIN SELECT RAISE(ABORT,'frozen Goal handoff is incomplete'); END""")
            self.db.execute(f"""CREATE TRIGGER network_complete_goal_ack BEFORE UPDATE OF ack ON deliveries
                WHEN new.ack IS NOT NULL AND {goal_receipt_guard('new.event')}
                BEGIN SELECT RAISE(ABORT,'frozen Goal handoff is incomplete'); END""")
            # rc.9 stages grant and outbox writes before its decision. Roll back the whole old transaction on timeout.
            self.db.execute(f"""CREATE TRIGGER {COMPAT_MARKER} BEFORE INSERT ON events
                WHEN new.kind='access_decided' AND json_extract(new.data,'$.answer')='timeout'
                BEGIN SELECT RAISE(ROLLBACK,'explicit authorization approval required'); END""")

    def signal(self, actor, *, create=False):
        require(self.signal_dir.resolve() == self.signal_dir and not self.signal_dir.is_junction(), "redirected network signals")
        if create:
            self.signal_dir.mkdir(exist_ok=True)
        result = self.signal_dir / f"{actor}.signal"
        require(result.resolve() == result, "redirected network signal")
        return result

    def event(self, kind, by, subject=None, data=None, targets=()):
        event = self.db.execute("INSERT INTO events(at,kind,actor,subject,data) VALUES(?,?,?,?,?)",
                                (time.time(), kind, by, subject, json_text(data or {}))).lastrowid
        recipients = set(targets)
        if recipients:
            self.db.executemany("INSERT INTO deliveries(actor,event) VALUES(?,?)", ((target, event) for target in recipients))
            self.changed.update(recipients)
        return event

    def enrolled(self):
        require(self.project_id is not None and self.db.execute("SELECT 1 FROM projects WHERE id=? AND path=?",
                (self.project_id, self.project)).fetchone(), "this checkout is outside the authorized research network")
        if self.has_rebinds():
            require(not self.db.execute("SELECT 1 FROM checkout_rebinds WHERE project=? AND done=0", (self.project_id,)).fetchone(),
                    "checkout rebind pending; repeat the operator command")

    def has_rebinds(self):
        return self.db.execute("SELECT 1 FROM sqlite_schema WHERE type='table' AND name='checkout_rebinds'").fetchone() is not None

    def historical_checkout(self, project, path):
        return bool(self.has_rebinds() and self.db.execute(
            "SELECT 1 FROM checkout_rebinds WHERE project=? AND old_path=? AND done=1", (project, os.path.normcase(path))).fetchone())

    def rebind(self, project_id, source):
        """Bind a moved, quiescent checkout without changing recorded identities."""
        from research_knowledge import checked_path, connection

        checkout = Path.cwd().resolve(strict=True)
        require(self.project == path_key(checkout), "run rebind from the moved checkout root")
        require(source.is_absolute(), "supply the old absolute checkout path")
        old, destination = os.path.normcase(os.path.abspath(source)), self.project
        require(old != destination, "the old and moved checkout paths must differ")
        require(self.project_id in (None, project_id), "destination checkout is already registered")
        ledger = checkout / STATE_DIR / "state.sqlite"
        require(ledger.is_file(), "cannot verify a move without its collaboration ledger")
        for path in (ledger, *(ledger.with_name(ledger.name + suffix) for suffix in ("-wal", "-shm", "-journal"))):
            require(not path.is_symlink() and not path.is_junction() and (not path.exists() or path.is_file()),
                    "redirected task ledger or sidecar")
        bank_path = checked_path(self.knowledge or self.path.with_name("knowledge.sqlite"))
        with ExitStack() as stack:
            workstation = stack.enter_context(workstation_snapshot())
            bank = None
            if bank_path.exists():
                bank = stack.enter_context(closing(connection(bank_path, write=True)))
                bank.execute("BEGIN IMMEDIATE")
                require(bank.execute("PRAGMA user_version").fetchone()[0] == 1, "unsupported RU-SKB bank")
            store = stack.enter_context(Store(checkout, move_from=old))
            store.db.execute("BEGIN IMMEDIATE")
            scope, binding = store.checkout_binding(move_from=old)
            require(scope is not None, "cannot verify a move without a collaboration identity")
            metadata = ledger.stat()
            require(metadata.st_nlink == 1, "moved task ledger has multiple links")
            ledger_id = f"{metadata.st_dev}:{metadata.st_ino}"
            member = None
            if bank is not None:
                for row in bank.execute("SELECT id,scope,path FROM projects"):
                    member_path = os.path.normcase(row["path"])
                    if row["scope"] == scope or member_path in (old, destination):
                        require(row["scope"] == scope and member_path in (old, destination), "RU-SKB project or checkout is already bound")
                        member = row
            membership = [bank.execute("SELECT id FROM collection").fetchone()[0], member["id"]] if member else None
            bank_id = json_text([str(bank_path), membership])
            new_binding = checkout_digest(destination)

            # Hold workstation, bank and task locks while committing the move intent.
            with self.transaction(write=True, verify_binding=False):
                for statement in REBIND_SCHEMA:
                    self.db.execute(statement)
                prior = self.db.execute("SELECT * FROM checkout_rebinds WHERE old_path=?", (old,)).fetchone()
                registered = self.db.execute("SELECT path FROM projects WHERE id=?", (project_id,)).fetchone()
                require(registered is not None, "unknown stable Network project ID")
                if prior is not None:
                    require((prior["project"], prior["path"], prior["scope"], prior["ledger"], prior["bank"]) ==
                            (project_id, destination, scope, ledger_id, bank_id), "a different checkout rebind is recorded")
                    if prior["done"]:
                        require(registered[0] == destination and binding == new_binding and
                                (member is None or os.path.normcase(member["path"]) == destination), "recorded rebind no longer matches current authority")
                        return {"project_id": project_id, "state": "already_rebound"}
                require(registered[0] == old, "old path does not match the stable Network project")
                require(not self.db.execute("SELECT 1 FROM projects WHERE path=?", (destination,)).fetchone() and
                        not self.db.execute("SELECT 1 FROM checkout_rebinds WHERE old_path=? OR (path=? AND old_path<>?)",
                                            (destination, destination, old)).fetchone(), "destination checkout is already registered or reserved")
                require(not os.path.lexists(old), "old checkout still exists; move it before rebinding")
                if prior is None:
                    preceding = self.db.execute("SELECT scope FROM checkout_rebinds WHERE path=? AND project=? AND done=1",
                                                (old, project_id)).fetchone()
                    require(scope == (preceding[0] if preceding else checkout_digest(old)) and binding == checkout_digest(old),
                            "moved collaboration identity does not match the old checkout")
                    require(member is None or os.path.normcase(member["path"]) == old, "RU-SKB source path does not match the old checkout")
                require_quiescent_checkout(store, workstation, (old, destination))
                require(not self.db.execute("""SELECT 1 FROM actors WHERE project=? AND status IN ('running','waiting')
                    AND seen>=? LIMIT 1""", (project_id, time.time() - 900)).fetchone(), "checkout has a running or waiting Network actor")
                if prior is None:
                    self.db.execute("INSERT INTO checkout_rebinds(old_path,path,project,scope,ledger,bank) VALUES(?,?,?,?,?,?)",
                                    (old, destination, project_id, scope, ledger_id, bank_id))
            if bank is not None:
                if member is not None and os.path.normcase(member["path"]) == old:
                    bank.execute("UPDATE projects SET path=? WHERE id=?", (str(checkout), member["id"]))
                bank.commit()
            if binding != new_binding:
                store.set(COLLAB_PATH, new_binding)
            store.db.commit()
            with self.transaction(write=True, verify_binding=False):
                moved = self.db.execute("UPDATE projects SET path=? WHERE id=? AND path=?", (destination, project_id, old))
                require(moved.rowcount == 1, "Network checkout binding changed before publication")
                self.db.execute("UPDATE checkout_rebinds SET done=1 WHERE old_path=?", (old,))
                self.event("project_rebound", None, data={"project": project_id, "old": old, "path": destination})
        self.project_id = project_id
        return {"project_id": project_id, "state": "rebound"}

    def project_key(self, name):
        if self.local_projects:
            row = self.db.execute("SELECT project FROM local_projects WHERE name=?", (name,)).fetchone()
            if row:
                return row[0]
        return name

    def project_name(self, key):
        if self.local_projects and key.startswith("local-"):
            row = self.db.execute("SELECT name FROM local_projects WHERE project=?", (key,)).fetchone()
            if row and row[0] is not None:
                return row[0]
        return key

    def enroll(self, project_id=None):
        require(self.project is not None, "choose the checkout to enroll")
        with self.transaction(write=True):
            # A display name must never change the key used by mail, grants, or impact cursors.
            self.db.execute("""CREATE TABLE IF NOT EXISTS local_projects(
                project TEXT PRIMARY KEY REFERENCES projects(id), name TEXT UNIQUE) WITHOUT ROWID""")
            self.local_projects = True
            existing = self.db.execute("SELECT id FROM projects WHERE path=?", (self.project,)).fetchone()
            if project_id is not None:
                require(not self.db.execute("SELECT 1 FROM projects WHERE id=? AND path<>?",
                                            (self.project_key(project_id), self.project)).fetchone(),
                        "project ID or checkout is already enrolled")
            if existing is None:
                key = project_id if project_id is not None else f"local-{uuid4().hex}"
                require(self.project_key(key) == key, "project ID or checkout is already enrolled")
                self.db.execute("INSERT INTO projects VALUES(?,?,?)", (key, self.project, time.time()))
                if project_id is None:
                    self.db.execute("INSERT INTO local_projects(project) VALUES(?)", (key,))
                else:
                    self.event("project_enrolled", None, data={"project": key})
            else:
                key = existing[0]
                if project_id is not None and project_id != self.project_name(key):
                    renamed = self.db.execute("UPDATE local_projects SET name=? WHERE project=? AND name IS NULL", (project_id, key))
                    require(renamed.rowcount == 1, "project ID or checkout is already enrolled")
                    self.event("project_enrolled", None, data={"project": key, "name": project_id})
        self.project_id = key
        return {"project": self.project_name(key)}

    def grant(self, a, b, scopes, *, revoke=False):
        projects = sorted((a, b))
        require(scopes <= SCOPES, "unknown network authorization scope")
        with self.transaction(write=True):
            a, b = sorted(self.project_key(project) for project in projects)
            require(a != b, "a project already owns its local network scope")
            require(self.db.execute("SELECT count(*) FROM projects WHERE id IN (?,?)", (a, b)).fetchone()[0] == 2,
                    "enroll both projects first")
            self.write_grant(a, b, scopes, self.grant_row(a, b), revoke=revoke)
        return {"projects": projects, "scopes": sorted(scopes)}

    def grant_row(self, a, b):
        return self.db.execute("SELECT scopes,since FROM grants WHERE a=? AND b=?", (a, b)).fetchone()

    def scope_epochs(self, a, b, row):
        if row is None:
            return {}
        saved = self.db.execute("SELECT epochs FROM grant_epochs WHERE a=? AND b=? AND rev=?",
                                (a, b, row["since"])).fetchone() if self.grant_epochs else None
        scopes = load(row["scopes"])
        epochs = load(saved[0]) if saved else {}
        return {scope: epochs.get(scope, row["since"]) for scope in scopes}

    def write_grant(self, a, b, scopes, row, *, revoke=False, actor=None, request=None):
        prior = set(load(row["scopes"])) if row else set()
        if prior == scopes and not revoke:
            return
        active = self.scope_epochs(a, b, row)
        if not self.grant_epochs:
            self.db.execute("""CREATE TABLE IF NOT EXISTS grant_epochs(
                a TEXT NOT NULL,b TEXT NOT NULL,rev INTEGER NOT NULL,epochs TEXT NOT NULL,
                PRIMARY KEY(a,b),FOREIGN KEY(a,b) REFERENCES grants(a,b)) WITHOUT ROWID""")
        scopes = sorted(scopes)
        event = self.event("grant_changed", actor, request, {"projects": [a, b], "scopes": scopes})
        self.db.execute("INSERT INTO grants VALUES(?,?,?,?) ON CONFLICT(a,b) DO UPDATE SET scopes=excluded.scopes,since=excluded.since",
                        (a, b, json_text(scopes), event))
        epochs = {name: active.get(name, event) for name in scopes}
        self.db.execute("INSERT INTO grant_epochs VALUES(?,?,?,?) ON CONFLICT(a,b) DO UPDATE SET rev=excluded.rev,epochs=excluded.epochs",
                        (a, b, event, json_text(epochs)))
        self.grant_epochs = True

    def allowed(self, a, b, scope, origin=None):
        if a == b:
            return True
        parties = sorted((a, b))
        row = self.grant_row(*parties)
        if row is None or scope not in load(row[0]):
            return False
        if origin is None:
            return True
        return self.scope_epochs(*parties, row)[scope] <= origin

    def contact_allowed(self, a, b, origin=None):
        return all(self.allowed(a, b, scope, origin) for scope in CONTACT_SCOPES)

    def actor(self, actor_id):
        row = self.db.execute("SELECT * FROM actors WHERE id=?", (actor_id,)).fetchone()
        require(row is not None, "recipient unavailable")
        return row

    def identity(self, origin):
        self.enrolled()
        session, root, native, role, depth, _lead, parent = validate_origin(origin)
        bounded_int(depth, 0, 32, "Agent depth")
        name = fingerprint([self.project_id, session])[:32]
        row = self.db.execute("SELECT root,role,depth FROM actors WHERE id=?", (name,)).fetchone()
        require(row is None or tuple(row) == (root, role, depth), "network session identity changed")
        return name, (session, root, native, parent, role, depth)

    def touch(self, name, fields, data):
        keys(data, "status model effort", "presence")
        state = data.get("status", "idle")
        require(state in ("idle", "running", "waiting", "paused", "closed"), "invalid session state")
        metadata = [label(data[x], 100, x) if data.get(x) is not None else None for x in ("model", "effort")]
        with self.transaction(write=True):
            self.db.execute("""INSERT INTO actors(id,project,session,root,native,parent,role,depth,status,seen,model,effort)
                VALUES(?,?,?,?,?,?,?,?,?,?,?,?) ON CONFLICT(id) DO UPDATE SET native=excluded.native,
                parent=excluded.parent,status=excluded.status,seen=excluded.seen,model=coalesce(excluded.model,actors.model),
                effort=coalesce(excluded.effort,actors.effort)""", (name, self.project_id, *fields, state, time.time(), *metadata))
        return {"actor": name, "project": self.project_name(self.project_id), "signal": str(self.signal(name, create=True))}

    def subscribe(self, actor, data):
        keys(data, "tags projects", "opportunity subscription")
        tags = tokens(data.get("tags", []))
        raw = data.get("projects", [])
        require(isinstance(raw, list) and len(raw) <= 16, "choose up to sixteen source projects")
        names = sorted(set(map(ident, raw)))
        projects = sorted({self.project_key(name) for name in names})
        for project in projects:
            require(project != actor["project"] and self.db.execute("SELECT 1 FROM projects WHERE id=?", (project,)).fetchone()
                    and self.allowed(actor["project"], project, "discover"), "source project unavailable")
        self.db.execute("""CREATE TABLE IF NOT EXISTS subscriptions(
            actor TEXT PRIMARY KEY REFERENCES actors(id), tags TEXT NOT NULL, projects TEXT NOT NULL) WITHOUT ROWID""")
        if tags:
            self.db.execute("INSERT INTO subscriptions VALUES(?,?,?) ON CONFLICT(actor) DO UPDATE SET tags=excluded.tags,projects=excluded.projects",
                            (actor["id"], json_text(tags), json_text(projects)))
        else:
            self.db.execute("DELETE FROM subscriptions WHERE actor=?", (actor["id"],))
        return {"subscribed": bool(tags), "tags": tags, "projects": names}

    def opportunity_tags(self, source, target, profile, subscription, event=None):
        if not profile.get("availability") or not profile.get("question") or source["project"] == target["project"] or subscription is None:
            return []
        projects = load(subscription["projects"])
        if projects and source["project"] not in projects:
            return []
        if not all(self.allowed(source["project"], target["project"], scope, event) for scope in ("discover", "message")):
            return []
        return sorted(set(profile["tags"]).intersection(load(subscription["tags"])))

    def opportunity(self, actor, event):
        source = self.actor(event["actor"])
        profile = load(source["profile"])
        require(load(event["data"]).get("profile") == fingerprint(profile), "research opportunity changed")
        subscription = self.db.execute("SELECT tags,projects FROM subscriptions WHERE actor=?", (actor["id"],)).fetchone()
        tags = self.opportunity_tags(source, actor, profile, subscription, event["seq"])
        require(tags, "research opportunity is outside the current subscription")
        return {"id": event["seq"], "actor": source["id"], "project": self.project_name(source["project"]), "native": source["native"],
                "question": profile["question"], "matched": tags, "capabilities": profile["capabilities"], "at": event["at"]}

    def profile(self, actor, data):
        keys(data, "capabilities tags question availability", "profile")
        require(type(data.get("availability", True)) is bool, "availability must be true or false")
        profile = {"tags": tokens(data.get("tags", [])), "capabilities": tokens(data.get("capabilities", [])),
                   "availability": data.get("availability", True)}
        if data.get("question") is not None:
            profile["question"] = label(data["question"], 240, "released question")
        source = self.actor(actor["id"])
        encoded = json_text(profile)
        self.db.execute("UPDATE actors SET profile=?,seen=? WHERE id=?", (encoded, time.time(), actor["id"]))
        event = None
        if (source["profile"] != encoded and profile.get("question") and profile["tags"] and profile["availability"]
                and self.db.execute("SELECT 1 FROM sqlite_schema WHERE type='table' AND name='subscriptions'").fetchone()):
            seal = fingerprint(profile)
            if not self.db.execute("SELECT 1 FROM intents WHERE actor=? AND kind='opportunity' AND key=?", (source["id"], seal)).fetchone():
                targets = []
                for sub in self.db.execute("SELECT a.id,a.project,s.tags,s.projects FROM subscriptions s JOIN actors a ON a.id=s.actor ORDER BY a.seen DESC,a.id"):
                    if self.opportunity_tags(source, sub, profile, sub):
                        targets.append(sub["id"])
                        if len(targets) == 12:
                            break
                if targets:
                    event = self.event("opportunity", source["id"], data={"profile": seal}, targets=targets)
                    self.note_intent(source["id"], "opportunity", seal, seal, event)
        return {"actor": actor["id"], "profile": profile, "opportunity": event}

    def discover(self, actor, data, *, matching=False):
        keys(data, "tags capabilities limit" if matching else "limit", "discovery")
        limit = bounded_int(data.get("limit", LIMIT), 1, LIMIT, "discovery limit")
        wanted = set(tokens(data.get("tags", []))) | set(tokens(data.get("capabilities", [])))
        require(not matching or bool(wanted), "choose specific research tags or capabilities")
        projects = {row[0]: self.project_name(row[0]) for row in self.db.execute("SELECT id FROM projects ORDER BY id")
                    if self.allowed(actor["project"], row[0], "discover")}
        members = []
        for project, name in projects.items():
            for row in self.db.execute("SELECT * FROM actors WHERE project=? ORDER BY seen DESC LIMIT ?", (project, LIMIT)):
                profile = load(row["profile"])
                shared = wanted.intersection((*profile.get("tags", []), *profile.get("capabilities", [])))
                if matching and (not shared or not profile.get("availability") or row["id"] == actor["id"] or
                                 not self.allowed(actor["project"], project, "message")):
                    continue
                item = {key: row[key] for key in ("id", "session", "root", "native", "parent", "model", "effort", "role", "depth", "seen", "status")}
                item["project"] = name
                item["online"] = "unproven"
                if item["status"] in ("idle", "running", "waiting") and time.time() - row["seen"] > 900:
                    item["status"] = "unknown"
                item["profile"] = profile
                if matching:
                    item["matched"] = sorted(shared)
                members.append(item)
        members.sort(key=lambda row: (-len(row.get("matched", [])), -row["seen"]))
        return {"actor": actor["id"], "project": projects[actor["project"]], "projects": sorted(projects.values()),
                "actors": members[:limit], "capped": len(members) > limit}

    def knowledge_card(self, project, item, version):
        from research_knowledge import Knowledge
        path = self.db.execute("SELECT path FROM projects WHERE id=?", (project,)).fetchone()[0]
        with Store(path, read_only=True) as store:
            store.knowledge_path = self.knowledge
            return Knowledge(store).open({"id": item, "version": version})

    def pins(self, raw, owner, audience, existing=None):
        require(isinstance(raw, list) and len(raw) <= 8, "supply up to eight exact RU-SKB versions")
        result = []
        for entry in raw:
            require(isinstance(entry, list) and len(entry) == 2, "expected [knowledge ID, version]")
            item, version = ident(entry[0]), bounded_int(entry[1], 1, MAX_REVISION, "knowledge version")
            try:
                card = self.knowledge_card(owner, item, version)
                ref = {"id": item, "version": version, "collection": card["collection"], "digest": card["digest"],
                       "project": card["project"], "kind": card["kind"]}
                for project in audience - {owner}:
                    require(self.allowed(owner, project, "knowledge"), "knowledge scope is not granted")
                    peer = self.knowledge_card(project, item, version)
                    require(peer["collection"] == ref["collection"] and peer["digest"] == ref["digest"], "knowledge identity changed")
                result.append(ref)
            except (OSError, ValueError, sqlite3.Error):
                raise TaskError("a referenced knowledge version is unavailable to the complete audience") from None
        require(existing is None or result == existing, "a referenced knowledge identity changed")
        return result

    def live_pins(self, pins, sender, recipients):
        try:
            self.pins([[pin["id"], pin["version"]] for pin in pins], self.actor(sender)["project"],
                      {self.actor(target)["project"] for target in recipients}, existing=pins)
            return True
        except TaskError:
            return False

    def _goal_share(self, origin, ref):
        from research_goals import read_goal

        keys(ref, "id revision", "local goal reference")
        require(origin is not None, "goal sharing requires a registered project actor")
        name = ident(ref.get("id"))
        revision = bounded_int(ref.get("revision"), 1, MAX_REVISION, "goal revision")
        with Store(self.project, read_only=True) as store:
            goal = read_goal(store, origin, {"id": name, "revision": revision, "share": True})
        require(goal.get("id") == name and goal.get("revision") == revision and
                isinstance(goal.get("title"), str) and isinstance(goal.get("criterion"), str), "goal share unavailable")
        return {"id": name, "revision": revision, "title": goal["title"], "criterion": goal["criterion"]}

    def session_project(self, query):
        canonical = normalize("NFKC", query.strip()).casefold()
        exact_id = self.db.execute("SELECT * FROM projects WHERE id=?", (canonical,)).fetchone()
        if exact_id is not None:
            return exact_id, None
        exact, abbreviated = [], []
        for row in self.db.execute("SELECT * FROM projects"):
            labels = {normalize("NFKC", value).casefold() for value in (self.project_name(row["id"]), Path(row["path"]).name)}
            if canonical in labels:
                exact.append(row)
            elif any(term.endswith(f"-{canonical}") or term.endswith(f"_{canonical}") for term in labels):
                abbreviated.append(row)
        if len(exact) == 1:
            return exact[0], None
        if len(exact or abbreviated) > 1:
            return None, "ambiguous_project"
        return None, "exact_project_required" if abbreviated else "project_unavailable"

    def launch_delegation(self, actor, data, origin, *, legacy=False):
        keys(data, "task revision question context deliverable acceptance evidence resources", "session Todo delegation")
        task = ident(data.get("task"))
        revision = bounded_int(data.get("revision"), 1, MAX_REVISION, "delegated Todo revision")
        request = {field: label(data.get(field), size, field) for field, size in
                   (("question", 600), ("context", 2400), ("deliverable", 1000), ("acceptance", 1000))}
        evidence = data.get("evidence", [])
        require(isinstance(evidence, list) and len(evidence) <= 8, "choose up to eight published evidence versions")
        request["evidence"] = evidence
        limits = None if legacy else resources(data.get("resources"), "delegated resource envelope")
        if limits is not None:
            require("agent" in limits, "delegated resource envelope must reserve an Agent")
        with Store(self.project, read_only=True) as store:
            store.db.execute("BEGIN")
            project = Project(store)
            require(project.ready, "join the source Todo before delegating a subtree")
            member, _ = project.participant(origin, join=False)
            rows, scopes = store.tasks(), project.todo_scopes()
            require(task in rows and project.revision(task) == revision, "source Todo revision changed")
            nodes = [task, *project.todo_descendants(task, rows)]
            require(len(nodes) <= LIMIT and all(project.todo_access(member, node, rows, scopes, manage=True) and
                    not project.protected_thread(node, rows) for node in nodes), "source Todo subtree is outside the authorized scope")
            parents = {row["spec"]["parent"] for row in rows.values()}
            leaves = [{"task": node, "revision": project.revision(node)} for node in nodes
                      if node not in parents and rows[node]["state"] != "group" and
                      (rows[node]["spec"]["kind"] == COLLAB_KIND or rows[node]["spec"]["argv"] is not None)]
            require(leaves, "choose a source Todo subtree with executable leaves")
        subtree = {"project": actor["project"], "task": task, "revision": revision, "leaves": sorted(leaves, key=lambda row: row["task"])}
        if limits is not None:
            subtree["resources"] = limits
        return {"input": data, "request": request, "subtree": subtree}

    def prior_intent(self, actor, kind, data):
        key = label(data.get("key"), 120, "idempotency key")
        digest = fingerprint(data)
        row = self.db.execute("SELECT digest,event FROM intents WHERE actor=? AND kind=? AND key=?", (actor, kind, key)).fetchone()
        require(row is None or row["digest"] == digest, "idempotency key already represents another operation")
        return key, digest, row["event"] if row else None

    def note_intent(self, actor, kind, key, digest, event):
        self.db.execute("INSERT INTO intents VALUES(?,?,?,?,?)", (actor, kind, key, digest, event))

    def access_row(self, request):
        request = seq(request)
        row = self.db.execute("SELECT * FROM access_requests WHERE id=?", (request,)).fetchone() if self.access_requests else None
        require(row is not None, "cross-project authorization request unavailable")
        return row

    def access_receipt(self, row):
        state = row["state"]
        if state == "approved" and self.db.execute("SELECT 1 FROM events WHERE seq=? AND json_extract(data,'$.answer')='timeout'",
                                                     (row["decision"],)).fetchone():
            state = "review_required"
        return {"request": row["id"], "state": state, "scopes": load(row["scopes"]), "decision": row["decision"]}

    def contact_outbox(self, request):
        if self.db.execute("SELECT 1 FROM sqlite_schema WHERE type='table' AND name='contact_outbox'").fetchone():
            return self.db.execute("SELECT text,message FROM contact_outbox WHERE request=?", (request,)).fetchone()

    def contact(self, actor, data):
        keys(data, "project text key", "project contact")
        query = label(data.get("project"), 120, "project name")
        text = label(data.get("text"), 6000, "collaboration question")
        wanted = re.findall(r"[^\W_]+", normalize("NFKC", query).casefold())
        require(wanted, "choose a project name")
        key, digest, previous = self.prior_intent(actor["id"], "contact", {**data, "project": wanted})
        if previous is not None:
            kind = self.db.execute("SELECT kind FROM events WHERE seq=?", (previous,)).fetchone()[0]
            if kind == "access_requested":
                receipt = self.access_status(actor, {"request": previous})
                if receipt["state"] != "approved" or "message" not in receipt:
                    return receipt
                if receipt["message"] is None:
                    offer = self.access_row(previous)
                    peer = self.actor(offer["recipient"])
                    # An already-running older terminal can approve without draining the outbox.
                    require(self.contact_allowed(actor["project"], peer["project"], offer["decision"]),
                            "contact permissions changed after approval")
                    receipt["message"] = self.deliver_contact(offer, self.contact_outbox(previous)["text"])
                return receipt | {"state": "sent", "authorization": "approved"}
            message = self.message(actor, previous, body=False)
            require(all(self.contact_allowed(actor["project"], self.actor(recipient)["project"])
                        for recipient in message["recipients"]), "contact permissions unavailable")
            return {"state": "sent", "message": previous, "recipients": message["recipients"]}

        exact, abbreviated = [], []
        for project in self.db.execute("SELECT id,path FROM projects"):
            project_id, path = project
            labels = (self.project_name(project_id), Path(path).name)
            words = [re.findall(r"[^\W_]+", normalize("NFKC", name).casefold()) for name in labels]
            if wanted in words:
                exact.append(project_id)
            elif any(wanted == name[-len(wanted):] for name in words):
                abbreviated.append(project_id)
        matches = exact or abbreviated
        if not matches:
            return {"state": "project_unavailable", "project": query}
        if len(matches) != 1:
            return {"state": "ambiguous_project", "project": query}
        peer = self.db.execute("""SELECT id,project FROM actors WHERE project=? AND role='main' AND id<>?
            AND status IN ('idle','running','waiting') AND coalesce(json_extract(profile,'$.availability'),1)<>0
            ORDER BY seen DESC,id LIMIT 1""", (matches[0], actor["id"])).fetchone()
        if peer is None:
            return {"state": "session_unavailable", "project": query}
        if self.contact_allowed(actor["project"], peer["project"]):
            message = self.write_message(actor["id"], [peer["id"]], text)
            self.note_intent(actor["id"], "contact", key, digest, message)
            return {"state": "sent", "message": message, "recipients": [peer["id"]]}

        receipt = self.open_access(actor, peer, CONTACT_SCOPES)
        self.db.execute("""CREATE TABLE IF NOT EXISTS contact_outbox(
            request INTEGER PRIMARY KEY REFERENCES access_requests(id), text TEXT NOT NULL,
            message INTEGER REFERENCES messages(id))""")
        request = receipt["request"]
        queued = self.contact_outbox(request)
        require(queued is None or queued["text"] == text, "a different question is already queued for this authorization")
        if queued is None:
            self.db.execute("INSERT INTO contact_outbox(request,text) VALUES(?,?)", (request, text))
        self.note_intent(actor["id"], "contact", key, digest, request)
        return receipt

    def deliver_contact(self, offer, text):
        message = self.write_message(offer["sender"], [offer["recipient"]], text)
        self.db.execute("UPDATE contact_outbox SET message=?,text='' WHERE request=?", (message, offer["id"]))
        return message

    def access_request(self, actor, data):
        keys(data, "session scopes key", "cross-project authorization request")
        session = label(data.get("session"), 80, "target session ID")
        requested = data.get("scopes")
        require(isinstance(requested, list) and 0 < len(requested) <= len(INTERACTIVE_SCOPES) and
                all(isinstance(scope, str) and scope in INTERACTIVE_SCOPES for scope in requested),
                "choose interactive scopes; asset contribution, review and governance grants require the operator CLI")
        scopes = set(requested)
        key, digest, previous = self.prior_intent(actor["id"], "access", {**data, "scopes": sorted(scopes)})
        if previous is not None:
            return self.access_receipt(self.access_row(previous))
        peers = self.db.execute("SELECT id,project FROM actors WHERE session=? AND role='main' LIMIT 2", (session,)).fetchall()
        require(len(peers) == 1, "target session unavailable or ambiguous")
        result = self.open_access(actor, peers[0], scopes)
        if "request" in result:
            self.note_intent(actor["id"], "access", key, digest, result["request"])
        return result

    def open_access(self, actor, peer, scopes):
        require(actor["project"] != peer["project"], "sessions in the same project already have access")
        a, b = sorted((actor["project"], peer["project"]))
        grant = self.grant_row(a, b)
        missing = scopes - (set(load(grant["scopes"])) if grant else set())
        if not missing:
            return {"state": "already_granted", "scopes": sorted(scopes)}
        if not self.access_requests:
            for statement in ACCESS_SCHEMA:
                self.db.execute(statement)
            self.access_requests = True
        requested = json_text(sorted(missing))
        pending = self.db.execute("""SELECT * FROM access_requests
            WHERE sender=? AND recipient=? AND scopes=? AND state='pending' ORDER BY id LIMIT 1""",
                                  (actor["id"], peer["id"], requested)).fetchone()
        if pending:
            return self.access_receipt(pending)
        request = self.event("access_requested", actor["id"], targets=(peer["id"],))
        self.db.execute("INSERT INTO access_requests(id,sender,recipient,scopes,revision) VALUES(?,?,?,?,?)",
                        (request, actor["id"], peer["id"], requested, grant["since"] if grant else 0))
        return {"request": request, "state": "pending", "scopes": sorted(missing), "decision": None}

    def access_status(self, actor, data):
        keys(data, "request", "cross-project authorization status")
        row = self.access_row(data.get("request"))
        require(actor["id"] in (row["sender"], row["recipient"]), "cross-project authorization request unavailable")
        receipt = self.access_receipt(row)
        if actor["id"] == row["sender"] and receipt["state"] == "approved" and (queued := self.contact_outbox(row["id"])):
            peer = self.actor(row["recipient"])
            if self.contact_allowed(actor["project"], peer["project"], row["decision"]):
                receipt.update(message=queued["message"], recipients=[row["recipient"]])
        return receipt

    def access_ui(self, origin, action, data):
        name, _fields = self.identity(origin)
        require(action in ("pending", "decide"), "unknown terminal authorization operation")
        with self.transaction(write=action == "decide"):
            actor = self.actor(name)
            require(actor["role"] == "main" and actor["native"] == origin["native"], "target terminal session unavailable")
            if action == "pending":
                keys(data, "after", "terminal authorization inbox")
                after = bounded_int(data.get("after", 0), 0, MAX_SEQ, "authorization cursor")
                row = self.db.execute("""SELECT * FROM access_requests WHERE recipient=? AND state='pending' AND id>?
                    ORDER BY id LIMIT 1""", (name, after)).fetchone() if self.access_requests else None
                if row is None:
                    return {"pending": None}
                sender = self.actor(row["sender"])
                return {"pending": {**self.access_receipt(row), "project": self.project_name(sender["project"]),
                                    "session": sender["session"]}}
            keys(data, "request answer", "terminal authorization decision")
            answer = data.get("answer")
            require(answer in ("yes", "no", "timeout"), "choose yes or no")
            row = self.access_row(data.get("request"))
            require(row["recipient"] == name, "cross-project authorization request unavailable")
            if row["state"] != "pending" or answer == "timeout":
                return self.access_receipt(row)
            a, b = sorted((actor["project"], self.actor(row["sender"])["project"]))
            grant = self.grant_row(a, b)
            if answer == "no":
                state = "denied"
            # Popup approvals only add scopes. A newer operator replacement or revoke invalidates the offer.
            elif grant and grant["since"] > row["revision"] and self.db.execute("""SELECT 1 FROM events
                WHERE seq>? AND seq<=? AND kind='grant_changed' AND actor IS NULL
                AND json_extract(data,'$.projects[0]')=? AND json_extract(data,'$.projects[1]')=? LIMIT 1""",
                (row["revision"], grant["since"], a, b)).fetchone():
                state = "stale"
            else:
                scopes = set(load(row["scopes"])) | (set(load(grant["scopes"])) if grant else set())
                self.write_grant(a, b, scopes, grant, actor=name, request=row["id"])
                if queued := self.contact_outbox(row["id"]):
                    require(CONTACT_SCOPES <= scopes, "approved contact lacks discovery or message permission")
                    self.deliver_contact(row, queued["text"])
                state = "approved"
            decision = self.event("access_decided", name, row["id"], {"state": state, "answer": answer}, targets=(row["sender"],))
            self.db.execute("UPDATE access_requests SET state=?,decision=? WHERE id=?", (state, decision, row["id"]))
            if state != "approved":
                if self.contact_outbox(row["id"]):
                    self.db.execute("DELETE FROM contact_outbox WHERE request=?", (row["id"],))
            return self.access_receipt(self.access_row(row["id"]))

    def get_team(self, code, actor):
        row = self.db.execute("SELECT * FROM teams WHERE id=?", (seq(code),)).fetchone()
        require(row is not None and actor["id"] in load(row["members"]), "collaboration team unavailable")
        owner = self.actor(row["owner"])
        require(self.allowed(owner["project"], actor["project"], "team", row["id"]), "collaboration team unavailable")
        return dict(row) | {"members": load(row["members"])}

    def team(self, actor, data):
        keys(data, "key title members", "joint team")
        key, digest, previous = self.prior_intent(actor["id"], "team", data)
        if previous is not None:
            return {"team": previous, "duplicate": True}
        members = data.get("members")
        require(isinstance(members, list) and 1 <= len(members) <= 12 and all(isinstance(member, str) for member in members),
                "choose up to 12 exact agents for a team")
        named = sorted(set(members) | {actor["id"]})
        projects = {self.actor(member)["project"] for member in named}
        require(all(self.allowed(a, b, "team") for a in projects for b in projects), "joint team scope is not granted for all participants")
        require(len(named) >= 2, "choose a teammate")
        title = label(data.get("title"), 160, "team question")
        event = self.event("team", actor["id"], targets=set(named)-{actor["id"]})
        self.db.execute("INSERT INTO teams VALUES(?,?,?,?)", (event, actor["id"], title, json_text(named)))
        self.note_intent(actor["id"], "team", key, digest, event)
        return {"team": event, "members": named, "duplicate": False}

    def message(self, actor, code, *, body):
        row = self.db.execute("SELECT * FROM messages WHERE id=?", (seq(code),)).fetchone()
        require(row is not None, "message unavailable")
        names = load(row["recipients"])
        require(actor["id"] == row["sender"] or actor["id"] in names, "message unavailable")
        source = self.actor(row["sender"])
        recipients = [self.actor(name) for name in names]
        targets = {row["project"] for row in recipients}
        require(all(self.allowed(source["project"], target, "message", row["id"]) for target in targets), "message unavailable")
        if row["request"] is not None and row["topic"] == "handoff":
            require(Continuations(self).reply_visible(actor, row), "message unavailable")
        pins = load(row["pins"])
        live = self.live_pins(pins, row["sender"], names)
        item = {"id": row["id"], "sender": row["sender"], "sender_project": self.project_name(source["project"]), "recipients": names,
                "sender_name": source["native"], "recipient_names": [row["native"] for row in recipients],
                "recipient_projects": sorted(self.project_name(target) for target in targets),
                "topic": row["topic"], "reply_to": row["reply_to"], "team": row["team"],
                "request": row["request"], "evidence": pins if live else [], "state": "available" if live else "evidence_unavailable"}
        if live and self.message_goals:
            shared = self.db.execute("SELECT goal FROM message_goals WHERE message=?", (row["id"],)).fetchone()
            if shared is not None:
                goal = frozen_goal(shared["goal"])
                trailer = GOAL_TRAILER + json_text(goal) if goal is not None else None
                if not trailer or shared["goal"] != json_text(goal) or not row["body"].endswith(trailer):
                    item["state"] = "goal_unavailable"
                    return item
                if body:
                    item.update(body=row["body"][:-len(trailer)], goal=goal)
                return item
        if body and live:
            item["body"] = row["body"]
        return item

    def message_action_source(self, session, message):
        self.enrolled()
        peer = self.db.execute("SELECT * FROM actors WHERE project=? AND session=?", (self.project_id, session)).fetchone()
        require(peer is not None, "research network recipient unavailable")
        item = self.message(peer, message, body=False)
        require(peer["id"] in item["recipients"] and item["state"] == "available", "a current inbound message is required")
        read = self.db.execute("""SELECT a.event,e.at,original.at AS received_at FROM accesses a
            JOIN events e ON e.seq=a.event JOIN events original ON original.seq=a.subject
            WHERE a.actor=? AND a.subject=? AND e.kind='message_read'""", (peer["id"], item["id"])).fetchone()
        require(read is not None, "open the exact network message before citing it in work")
        seal = fingerprint([peer["id"], item["id"], item["sender"], item["evidence"], read["event"], read["at"], read["received_at"]])
        return {"message": item["id"], "read": read["event"], "digest": seal}

    def send(self, actor, data, *, origin=None):
        keys(data, "key to text topic replyTo evidence team request goal", "message")
        key, digest, previous = self.prior_intent(actor["id"], "message", data)
        if previous is not None:
            return {"message": self.message(actor, previous, body=False)["id"], "duplicate": True}
        team = self.get_team(data["team"], actor) if "team" in data else None
        raw = data.get("to", team["members"] if team else [])
        named = [raw] if isinstance(raw, str) else raw
        require(isinstance(named, list) and 1 <= len(named) <= 13 and all(isinstance(name, str) for name in named), "choose exact recipients")
        names = sorted(set(named)-{actor["id"]})
        require(names and (team is None or set(names) <= set(team["members"])), "recipient unavailable")
        recipients = [self.actor(name) for name in names]
        projects = {row["project"] for row in recipients}
        require(all(self.allowed(actor["project"], project, "message") for project in projects), "message scope is not granted")
        if team:
            require(all(self.allowed(actor["project"], project, "team", team["id"]) for project in projects), "team scope is not granted")
        reply, request = data.get("replyTo"), data.get("request")
        if reply is not None:
            parent = self.message(actor, reply, body=False)
            require(parent["state"] == "available" and set(names) <= ({parent["sender"]} | set(parent["recipients"])) and
                    parent["team"] == (team["id"] if team else None) and parent["request"] == request, "reply must stay in the exact original audience and thread")
        if request is not None:
            linked = self.request_row(actor, request)
            require(set(names) <= {linked["sender"], linked["recipient"], linked["reviewer"]}, "message is outside the delegation audience")
        pins = self.pins(data.get("evidence", []), actor["project"], projects)
        topic = data.get("topic", "coordination")
        require(topic in TOPICS, "unknown scientific message topic")
        text = label(data.get("text"), 6000, "message body")
        goal = self._goal_share(origin, data["goal"]) if "goal" in data else None
        event = self.write_message(actor["id"], names, text, topic=topic, reply=reply,
                                   team=team["id"] if team else None, request=request, pins=pins, goal=goal)
        self.note_intent(actor["id"], "message", key, digest, event)
        return {"message": event, "recipients": names, "duplicate": False}

    def write_message(self, sender, names, text, *, topic="coordination", reply=None, team=None, request=None, pins=(), goal=None):
        event = self.event("message", sender, data={"topic": topic}, targets=names)
        self.db.execute("INSERT INTO messages VALUES(?,?,?,?,?,?,?,?,?,1)", (event, sender, json_text(names), topic,
                        text + GOAL_TRAILER + json_text(goal) if goal is not None else text, reply, team, request, json_text(pins)))
        if goal is not None:
            self.db.execute("INSERT INTO message_goals VALUES(?,?)", (event, json_text(goal)))
        return event

    def request_row(self, actor, code):
        row = self.db.execute("SELECT * FROM requests WHERE id=?", (seq(code),)).fetchone()
        require(row is not None and actor["id"] in (row["sender"], row["recipient"], row["reviewer"]), "research delegation unavailable")
        sender, recipient = self.actor(row["sender"]), self.actor(row["recipient"])
        require(self.allowed(sender["project"], recipient["project"], "delegation", row["id"]), "research delegation unavailable")
        return row

    def request(self, actor, data, *, origin=None, subtree=None):
        keys(data, "key to question context deliverable acceptance scope evidence deps team localTask goal", "delegation")
        kind = "session_subtree" if subtree is not None else "request"
        key, digest, previous = self.prior_intent(actor["id"], kind, {**data, "subtree": subtree} if subtree is not None else data)
        if previous is not None:
            return {"request": self.request_row(actor, previous)["id"], "duplicate": True}
        to = data.get("to")
        require(isinstance(to, str), "choose an exact receiving Agent")
        peer = self.actor(to)
        require(to != actor["id"] and self.allowed(actor["project"], peer["project"], "delegation"), "delegation scope is not granted")
        team = self.get_team(data["team"], actor) if "team" in data else None
        require(team is None or to in team["members"], "delegate to a member of this joint team")
        deps = data.get("deps", [])
        require(isinstance(deps, list) and len(deps) <= 8, "choose up to eight earlier delegation prerequisites")
        resolved = {}
        for raw in deps:
            keys(raw, "request require", "delegation dependency")
            dependency = self.request_row(actor, raw.get("request"))
            kind = raw.get("require", "acceptance")
            require(kind in ("acceptance", "delivery"), "dependency requires delivery or independent acceptance")
            require(all(self.allowed(self.actor(member)["project"], peer["project"], "delegation")
                        for member in (dependency["sender"], dependency["recipient"])), "prerequisite scope is unavailable")
            require(dependency["id"] not in resolved, "duplicate delegation prerequisite")
            resolved[dependency["id"]] = {"request": dependency["id"], "revision": dependency["revision"], "require": kind}
        document = {field: label(data.get(field), size, field) for field, size in
                    (("question", 600), ("context", 2400), ("deliverable", 1000), ("acceptance", 1000))}
        if "localTask" in data:
            document["localTask"] = ident(data["localTask"])
        scope = label(data.get("scope", "research"), 80, "delegation scope")
        pins = self.pins(data.get("evidence", []), actor["project"], {peer["project"]})
        if "goal" in data:
            document["goal"] = self._goal_share(origin, data["goal"])
        if subtree is not None:
            document["subtree"] = subtree
        event = self.event("request", actor["id"], targets=(to,))
        self.db.execute("""INSERT INTO requests(id,sender,recipient,reviewer,revision,state,scope,document,pins,deps,team)
                           VALUES(?,?,?,?,1,'offered',?,?,?,?,?)""", (event, actor["id"], to, actor["id"], scope, json_text(document),
                            json_text(pins), json_text(list(resolved.values())), team["id"] if team else None))
        self.note_intent(actor["id"], kind, key, digest, event)
        return {"request": event, "revision": 1, "state": "offered", "duplicate": False}

    def active(self, row):
        sender, recipient = self.actor(row["sender"]), self.actor(row["recipient"])
        return self.allowed(sender["project"], recipient["project"], "delegation", row["id"]) and self.live_pins(
            load(row["pins"]), row["sender"], [row["recipient"]])

    @staticmethod
    def binding_limits(row):
        return load(row["document"]).get("subtree", {}).get("resources")

    def witness(self, row, *, acceptance, pending_delivery=False, with_result=False, with_review_history=False):
        delivery = load(row["delivery"])
        if not row["task"] or not self.active(row) or (not pending_delivery and (row["state"] != "delivered" or not delivery)):
            return None
        project = self.actor(row["recipient"])["project"]
        path = self.db.execute("SELECT path FROM projects WHERE id=?", (project,)).fetchone()[0]
        try:
            with Store(path, read_only=True) as store:
                store.knowledge_path, store.network_path = self.knowledge, self.path
                store.db.execute("BEGIN")
                local = Project(store)
                task = row["task"]
                tasks = store.tasks()
                item = tasks.get(task)
                if (item is None or item["state"] != "succeeded" or local.revision(task) != row["task_revision"] or
                    registered_binding(path, task, row["task_revision"]) != str(row["id"]) or local.protected_thread(task, tasks)):
                    return None
                gates = store.gates()
                current, failure = bindings(store, item, tasks, gates, verify=True, authorize=False)
                if failure or current != item["result"]["bindings"]:
                    return None
                result = item["result"]
                if result.get("task_revision") != row["task_revision"]:
                    return None
                sealed = fingerprint(result)
                if delivery and sealed != delivery["completion"]:
                    return None
                mark = gates.get((task, "acceptance"))
                science = local.protocols().get(task)
                contrary = gates.get((task, "evidence"))
                if acceptance and (not mark or gate_reason(store.project, item, {"task": task, "require": "acceptance"}, gates, verify=True) or
                    science and (mark.get("science_protocol") != science or contrary and contrary.get("completion") == sealed and
                                 contrary.get("science_protocol") == science)):
                    return None
                proof = {"completion": sealed, "review": mark.get("revision") if acceptance else None,
                         "task": task, "revision": row["task_revision"], "finisher": result.get("actor")}
                if with_review_history:
                    proof["had_acceptance"] = bool(mark and mark.get("completion") == sealed or store.db.execute(
                        """SELECT 1 FROM events WHERE task=? AND name='gate_revoked' AND json_extract(data,'$.kind')='acceptance'
                            AND json_extract(data,'$.completion')=? LIMIT 1""", (task, sealed)).fetchone())
                if with_result:
                    output = local.assignment(task)["result"]
                    if fingerprint(output) != result.get("deliverable_sha256"):
                        return None
                    proof["result"] = output
                return proof
        except (OSError, ValueError, sqlite3.Error):
            return None

    def prerequisites(self, row):
        proofs = []
        for edge in load(row["deps"]):
            if edge["request"] >= row["id"]:
                return None, "invalid collaboration dependency order"
            earlier = self.db.execute("SELECT * FROM requests WHERE id=?", (edge["request"],)).fetchone()
            if earlier is None or earlier["revision"] != edge["revision"]:
                return None, "a collaboration prerequisite revision changed"
            proof = self.witness(earlier, acceptance=edge["require"] == "acceptance")
            if proof is None:
                return None, "waiting for a current collaboration prerequisite"
            proofs.append([edge, proof])
        return proofs, None

    def transition(self, actor, action, data, *, local=None, origin=None):
        keys(data, {"respond": "request revision response reason to", "bind": "request revision task taskRevision",
                    "deliver": "request revision", "reopen": "request revision reason evidence"}[action], action)
        row = self.request_row(actor, data.get("request"))
        expected = bounded_int(data.get("revision"), 1, MAX_REVISION, "expected request revision")
        require(row["revision"] == expected, "research request revision changed")
        if action == "reopen":
            require(actor["id"] == row["sender"] and row["state"] in ("in_progress", "delivered", "refused", "deferred", "need_evidence"),
                    "requester may reopen assigned or settled work")
            peer_project = self.actor(row["recipient"])["project"]
            original = load(row["pins"])
            selections = data.get("evidence", [[pin["id"], pin["version"]] for pin in original])
            pins = self.pins(selections, actor["project"], {peer_project})
            require(expected < MAX_REVISION, "request revision limit reached")
            reason = label(data.get("reason"), 240, "reopen reason")
            self.db.execute("UPDATE requests SET revision=revision+1,state='offered',pins=?,task=NULL,task_revision=NULL,delivery=NULL,witness=NULL WHERE id=?",
                            (json_text(pins), row["id"]))
            self.event("request_reopened", actor["id"], row["id"], {"revision": expected+1, "reason": reason,
                       "prior_delivery": load(row["delivery"]), "prior_evidence": original}, (row["recipient"],))
            return {"request": row["id"], "state": "offered", "revision": expected+1}
        require(self.active(row), "research request evidence or authorization changed")
        require(actor["id"] == row["recipient"], "only the receiving Agent may act on this request")
        if action == "respond":
            require(row["state"] in ("offered", "deferred", "need_evidence", "partial", "accepted") and row["task"] is None,
                    "research request is no longer open for a response")
            response = data.get("response")
            require(response in RESPONSES, "choose an authorized response")
            reason = label(data["reason"], 500, "response reason") if "reason" in data else None
            target = row["recipient"]
            if response == "transfer":
                peer = self.actor(data.get("to"))
                require(peer["project"] == actor["project"] and peer["id"] != actor["id"], "transfer inside the executing project")
                if row["team"] is not None:
                    require(peer["id"] in self.get_team(row["team"], actor)["members"], "transfer inside the joint team")
                target = peer["id"]
            state = {"accept": "accepted", "refuse": "refused", "defer": "deferred", "transfer": "offered"}.get(response, response)
            self.db.execute("UPDATE requests SET recipient=?,state=? WHERE id=?", (target, state, row["id"]))
            targets = {row["sender"], target}-{actor["id"]}
            self.event("request_response", actor["id"], row["id"], {"state": state, "response": response, "reason": reason}, targets)
            return {"request": row["id"], "recipient": target, "revision": expected, "state": state}
        if action == "bind":
            task = ident(data.get("task"))
            version = bounded_int(data.get("taskRevision"), 1, MAX_REVISION, "local task revision")
            if row["task"] is not None:
                require((row["task"], row["task_revision"]) == (task, version), "delegate already bound to another task revision")
                return {"request": row["id"], "task": task, "task_revision": version, "state": row["state"], "duplicate": True}
            require(row["state"] in ("accepted", "partial"), "accept before binding local work")
            rows = local.store.tasks()
            binding_target(local, origin, task, version, rows, self.binding_limits(row))
            require(rows[task]["state"] == "queued" and local.assignment(task)["owner"] is None,
                    "bind a queued, unclaimed research task")
            require(registered_binding(self.project, task, version) == str(row["id"]), "local task fence changed")
            self.db.execute("UPDATE requests SET task=?,task_revision=?,state='in_progress' WHERE id=?", (task, version, row["id"]))
            self.event("request_bound", actor["id"], row["id"], {"task": task, "revision": version}, (row["sender"],))
            return {"request": row["id"], "task": task, "task_revision": version, "state": "in_progress", "duplicate": False}
        if row["state"] == "delivered":
            require(self.witness(row, acceptance=False) is not None, "previous delivery is no longer current")
            return {"request": row["id"], "revision": expected, "state": "delivered", "duplicate": True}
        require(row["state"] == "in_progress", "bind a local task before delivering")
        proof = self.witness(row, acceptance=False, pending_delivery=True)
        require(proof is not None, "a current completed task and its evidence are required")
        self.db.execute("UPDATE requests SET state='delivered',delivery=?,witness=? WHERE id=?",
                        (json_text(proof), "delivered", row["id"]))
        self.event("request_delivered", actor["id"], row["id"], data=proof, targets=(row["sender"],))
        return {"request": row["id"], "revision": expected, "state": "delivered", "completion": proof, "duplicate": False}

    def request_view(self, row, *, with_result=False, with_review_history=False):
        if not self.active(row):
            return {"id": row["id"], "revision": row["revision"], "state": "evidence_unavailable"}
        target = self.project_name(self.actor(row["recipient"])["project"])
        binding = None
        if row["task"]:
            binding = {"project": target, "task": row["task"], "revision": row["task_revision"]}
        valid = self.witness(row, acceptance=False, with_result=with_result,
                             with_review_history=with_review_history) if row["state"] == "delivered" else None
        review = self.witness(row, acceptance=True) if valid else None
        acceptance = None
        if with_review_history and valid:
            historical = valid.pop("had_acceptance")
            acceptance = "accepted" if review else "no_longer_current" if historical else "pending"
        _proofs, blocked = self.prerequisites(row)
        return {"id": row["id"], "revision": row["revision"], "sender": row["sender"], "recipient": row["recipient"],
                "source_project": self.project_name(self.actor(row["sender"])["project"]), "target_project": target,
                "state": "invalidated" if row["state"] == "delivered" and not valid else row["state"], "scope": row["scope"],
                **load(row["document"]), "binding": binding, "dependencies": load(row["deps"]), "blocked": blocked,
                "team": row["team"], "evidence": load(row["pins"]), "delivery": valid, "review": review,
                **({"work_acceptance": acceptance} if with_review_history else {})}

    def visible_event(self, actor, event):
        kind = event["kind"]
        try:
            if kind in ("message", "message_evidence_unavailable"):
                self.message(actor, event["subject"] or event["seq"], body=False)
            elif kind.startswith("request_") or kind == "request":
                self.request_row(actor, event["subject"] or event["seq"])
            elif kind == "team":
                self.get_team(event["seq"], actor)
            elif kind == "opportunity":
                self.opportunity(actor, event)
            elif kind == "access_decided":
                self.access_status(actor, {"request": event["subject"]})
            elif kind == "session_launch_ready":
                SessionLaunches(self).status(actor, {"receipt": event["subject"]})
            elif kind == "session_launch_opened":
                launches = SessionLaunches(self)
                return launches.may_open(launches.row(event["subject"]), actor)
            else:
                return False
        except TaskError:
            return False
        return True

    def wait(self, actor, data):
        keys(data, "after kind replyTo request", "network wait")
        after = bounded_int(data.get("after", 0), 0, MAX_SEQ, "network cursor")
        request, reply = data.get("request"), data.get("replyTo")
        if request is not None:
            self.request_row(actor, request)
        if reply is not None:
            self.message(actor, reply, body=False)
        for event in self.db.execute("""SELECT e.* FROM deliveries d JOIN events e ON e.seq=d.event
                                        WHERE d.actor=? AND d.event>? AND d.ack IS NULL ORDER BY d.event""", (actor["id"], after)):
            kind, subject = event["kind"], event["subject"] or event["seq"]
            if data.get("kind") is not None and data["kind"] != kind:
                continue
            if reply is not None and (kind != "message" or self.db.execute("SELECT reply_to FROM messages WHERE id=?", (subject,)).fetchone()[0] != reply):
                continue
            if request is not None and (not kind.startswith("request") or subject != request):
                continue
            if self.visible_event(actor, event):
                return {"status": "ready", "event": event["seq"], "kind": kind, "at": event["at"],
                        "messages": [subject] if kind.startswith("message") else [],
                        "requests": [subject] if kind.startswith("request") else [], "notices": [event["seq"]]}
        return {"status": "waiting"}

    def inbox(self, actor, data):
        keys(data, "message request notice after limit", "network inbox")
        if "message" in data or "request" in data:
            kind = "message" if "message" in data else "request"
            item = (self.message(actor, data[kind], body=True) if kind == "message"
                    else self.request_view(self.request_row(actor, data[kind]), with_result=True))
            if item["state"] not in ("evidence_unavailable", "goal_unavailable") and not self.db.execute(
                    "SELECT 1 FROM accesses WHERE actor=? AND subject=?", (actor["id"], item["id"])).fetchone():
                event = self.event(f"{kind}_read", actor["id"], item["id"])
                self.db.execute("INSERT INTO accesses VALUES(?,?,?)", (actor["id"], item["id"], event))
            return {kind: item}
        if "notice" in data:
            row = self.db.execute("SELECT e.* FROM deliveries d JOIN events e ON e.seq=d.event WHERE d.actor=? AND d.event=?",
                                  (actor["id"], seq(data["notice"]))).fetchone()
            require(row is not None and self.visible_event(actor, row), "network notice unavailable")
            if row["kind"] == "opportunity":
                return {"notice": {"seq": row["seq"], "kind": "opportunity", "data": self.opportunity(actor, row)}}
            return {"notice": dict(row) | {"data": load(row["data"])}}
        after = bounded_int(data.get("after", 0), 0, MAX_SEQ, "network cursor")
        limit = bounded_int(data.get("limit", 32), 1, LIMIT, "inbox limit")
        items = []
        for row in self.db.execute("""SELECT e.* FROM deliveries d JOIN events e ON e.seq=d.event
                                       WHERE d.actor=? AND d.event>? AND d.ack IS NULL ORDER BY d.event""", (actor["id"], after)):
            if self.visible_event(actor, row):
                items.append({"event": row["seq"], "kind": row["kind"], "subject": row["subject"] or row["seq"], "at": row["at"]})
                if len(items) >= limit:
                    break
        return {"items": items, "cursor": items[-1]["event"] if items else None}

    def ack(self, actor, data):
        keys(data, "messages notices events", "network acknowledgment")
        raw = data.get("events", data.get("notices", data.get("messages")))
        require(isinstance(raw, list) and len(raw) <= LIMIT, "acknowledge up to 64 addressed events")
        changed = []
        for event in sorted({seq(value) for value in raw}):
            row = self.db.execute("SELECT e.* FROM deliveries d JOIN events e ON e.seq=d.event WHERE d.actor=? AND d.event=?",
                                  (actor["id"], event)).fetchone()
            require(row is not None and self.visible_event(actor, row), "network notice unavailable")
            if row["kind"] == "message":
                require(self.message(actor, event, body=False)["state"] != "goal_unavailable", "frozen Goal handoff is incomplete")
            if self.db.execute("UPDATE deliveries SET ack=? WHERE actor=? AND event=? AND ack IS NULL", (time.time(), actor["id"], event)).rowcount:
                changed.append(event)
                self.event("ack", actor["id"], event)
        return {"acked": changed}

    def panel(self, actor):
        result = self.discover(actor, {})
        messages, requests, teams = [], [], []
        for row in self.db.execute("""SELECT id FROM messages m WHERE sender=? OR EXISTS(
                SELECT 1 FROM deliveries d WHERE d.actor=? AND d.event=m.id) ORDER BY id DESC LIMIT ?""", (actor["id"], actor["id"], LIMIT)):
            try:
                messages.append(self.message(actor, row["id"], body=True))
            except TaskError:
                pass
        for row in self.db.execute("""SELECT * FROM requests WHERE sender=? OR recipient=? OR reviewer=?
                                     ORDER BY id DESC LIMIT ?""", (actor["id"], actor["id"], actor["id"], LIMIT)):
            try:
                requests.append(self.request_view(self.request_row(actor, row["id"])))
            except TaskError:
                pass
        for row in self.db.execute("SELECT id FROM teams WHERE owner=? OR EXISTS(SELECT 1 FROM json_each(members) WHERE value=?) ORDER BY id DESC LIMIT ?",
                                   (actor["id"], actor["id"], LIMIT)):
            try:
                teams.append(self.get_team(row["id"], actor))
            except TaskError:
                pass
        opportunities = []
        for row in self.db.execute("""SELECT e.* FROM deliveries d JOIN events e ON e.seq=d.event
                                    WHERE d.actor=? AND e.kind='opportunity' ORDER BY d.event DESC LIMIT ?""", (actor["id"], LIMIT)):
            try:
                opportunities.append(self.opportunity(actor, row))
            except TaskError:
                pass
        return result | {"messages": messages, "requests": requests, "teams": teams, "opportunities": opportunities,
                         "session_launches": SessionLaunches(self).panel(actor=actor["id"], project=actor["project"] if actor["role"] == "main" else None),
                         "continuation": Continuations(self).panel(actor["id"]),
                         "coverage": {"audience": "addressed", "limit_per_view": LIMIT, "storage": "committed"}}

    def work_delegations(self, actor, data):
        keys(data, "task", "work delegations")
        task = ident(data.get("task"))
        edges = []
        args = (actor["id"], task, actor["id"], actor["project"], task, task, LIMIT)
        for row in self.db.execute("""SELECT * FROM requests r WHERE (r.recipient=? AND r.task=?) OR
                (r.sender=? AND json_extract(r.document,'$.subtree.project')=? AND
                 (json_extract(r.document,'$.subtree.task')=? OR EXISTS(
                    SELECT 1 FROM json_each(r.document,'$.subtree.leaves') WHERE json_extract(value,'$.task')=?)))
                ORDER BY r.id DESC LIMIT ?""", args):
            try:
                view = self.request_view(self.request_row(actor, row["id"]), with_review_history=True)
            except TaskError:
                continue
            source = load(row["document"]).get("subtree") if row["sender"] == actor["id"] else None
            if source is not None:
                exact = source if source["task"] == task else next(leaf for leaf in source["leaves"] if leaf["task"] == task)
                side, revision = "source", exact["revision"]
            else:
                side, revision = "target", row["task_revision"]
            edges.append({"side": side, "revision": revision, "request": view, "acceptance": view.pop("work_acceptance", None)})
        return {"project": actor["project"], "task": task, "edges": edges}

    def continuation_native(self, origin, action, data):
        with self.transaction(write=action not in ("status", "candidate")):
            name, fields = self.identity(origin)
            actor = self.actor(name)
            require(tuple(actor[key] for key in ("session", "root", "native", "parent", "role", "depth")) == fields,
                    "native receiver identity changed")
            return Continuations(self).native(actor, action, data)

    def continuation_worker(self, action, data):
        with self.transaction(write=action == "confirm"):
            return Continuations(self).worker(action, data)

    def run(self, origin, action, data):
        name, fields = self.identity(origin)
        if action == "touch":
            return self.touch(name, fields, data)
        actor = self.actor(name)
        if action in SESSION_OPERATIONS:
            return SessionLaunches(self).launch(actor, action, data, origin)
        if action == "bind":
            # Lock order is project then network at use. Install the local fail-closed
            # fence outside every network write transaction, then recheck before binding.
            keys(data, "request revision task taskRevision", "bind")
            revision = bounded_int(data.get("revision"), 1, MAX_REVISION, "expected request revision")
            with self.transaction():
                row = self.request_row(actor, data.get("request"))
                require(self.active(row) and row["revision"] == revision and row["recipient"] == name,
                        "request scope or revision changed")
                if row["task"] is None:
                    require(row["state"] in ("accepted", "partial"), "accept before binding local work")
                    pending = (row["id"], self.binding_limits(row))
                else:
                    pending = None
            if pending is not None:
                request, limits = pending
                prepare_binding(self.project, origin, request, data.get("task"), data.get("taskRevision"), limits)
                with Store(self.project) as store:
                    # Keep Todo authority stable across the network commit without changing the local ledger here.
                    store.db.execute("BEGIN IMMEDIATE")
                    with self.transaction(write=True):
                        return self.transition(actor, action, data, local=Project(store), origin=origin)
            with self.transaction():
                return self.transition(actor, action, data)
        writes = {"profile": self.profile, "subscribe": self.subscribe, "send": self.send, "ack": self.ack,
                  "request": self.request, "team": self.team, "access_request": self.access_request, "contact": self.contact}
        reads = {"discover": self.discover, "inbox": self.inbox, "wait": self.wait, "access_status": self.access_status,
                 "work_delegations": self.work_delegations}
        transitions = ("respond", "deliver", "reopen")
        exact_read = action == "inbox" and isinstance(data, dict) and ("message" in data or "request" in data)
        with self.transaction(write=action in writes or action in transitions or exact_read):
            if action in ("send", "request"):
                result = writes[action](actor, data, origin=origin)
            elif action in writes:
                result = writes[action](actor, data)
            elif action in transitions:
                result = self.transition(actor, action, data)
            elif action in reads:
                result = reads[action](actor, data)
            elif action == "session_status":
                result = SessionLaunches(self).status(actor, data)
            elif action == "match":
                result = self.discover(actor, data, matching=True)
            elif action == "panel":
                keys(data, "", "network panel")
                result = self.panel(actor)
            else:
                raise TaskError("unknown network operation")
        if action in ("deliver", "reopen"):
            try:
                reconcile_network(self.path, self.knowledge, self.project)
            except (OSError, ValueError, sqlite3.Error):
                result["notification"] = "reconciliation_unavailable"
        return result


def eligible(db_path, project):
    try:
        with Network(db_path, project, read_only=True) as network:
            network.enrolled()
            return True
    except (OSError, ValueError, sqlite3.Error):
        return False


def task_gate(db_path, knowledge_path, local_project, task, revision, request_id):
    cache = _proofs.get()
    token = None
    if cache is None:
        cache = {}
        token = _proofs.set(cache)
    key = (db_path, local_project, task, revision, request_id)
    try:
        if key in cache:
            return cache[key]
        cache[key] = (None, "recursive collaboration dependency")
        with Network(db_path, local_project, knowledge_path, read_only=True) as network, network.transaction():
            row = network.db.execute("SELECT * FROM requests WHERE id=?", (int(request_id),)).fetchone()
            require(row is not None and network.actor(row["recipient"])["project"] == network.project_id and
                    row["task"] == task and row["task_revision"] == revision and row["state"] in ("in_progress", "delivered") and
                    network.active(row), "current collaboration binding is unavailable")
            proofs, reason = network.prerequisites(row)
            limits = network.binding_limits(row)
            parts = [row["id"], row["revision"], proofs, load(row["pins"])]
            if limits is not None and reason is None:
                with Store(local_project, read_only=True) as store:
                    try:
                        require_resource_envelope(store.tasks(), task, limits)
                    except TaskError as error:
                        reason = str(error)
                parts.append(limits)
            stamp = fingerprint(parts) if reason is None else None
            cache[key] = (stamp, reason)
            return cache[key]
    except (OSError, ValueError, KeyError, sqlite3.Error, RecursionError):
        cache[key] = (None, "current collaboration binding is unavailable")
        return cache[key]
    finally:
        if token is not None:
            _proofs.reset(token)


def reconcile_network(db_path, knowledge_path, project=None):
    if not Path(db_path).is_file():
        return {"notices": 0}
    count = 0
    with Network(db_path, project, knowledge_path) as network, network.transaction(write=True):
        if project is not None and network.project_id is None:
            return {"notices": 0}
        if network.has_rebinds() and network.db.execute("SELECT 1 FROM checkout_rebinds WHERE done=0 LIMIT 1").fetchone():
            return {"notices": 0}
        has_bank = network.knowledge is not None and network.knowledge.is_file()
        if has_bank:
            for row in network.db.execute("SELECT id,sender,recipients,pins FROM messages WHERE valid=1 AND pins<>'[]'"):
                names, pins = load(row["recipients"]), load(row["pins"])
                if not network.live_pins(pins, row["sender"], names):
                    network.db.execute("UPDATE messages SET valid=0 WHERE id=?", (row["id"],))
                    network.event("message_evidence_unavailable", None, row["id"], targets=[row["sender"], *names])
                    count += 1
        for row in network.db.execute("SELECT * FROM requests WHERE state NOT IN ('refused','deferred') ORDER BY id"):
            if not has_bank and row["pins"] != "[]":
                continue
            if not network.active(row):
                stage = "evidence_unavailable"
            elif row["state"] == "delivered":
                stage = ("accepted" if network.witness(row, acceptance=True) else "delivered" if network.witness(row, acceptance=False)
                         else "invalidated")
            else:
                _proofs, error = network.prerequisites(row)
                stage = "blocked" if error else "ready" if load(row["deps"]) else None
            if stage != row["witness"] and (stage is not None or row["witness"] is not None):
                network.db.execute("UPDATE requests SET witness=? WHERE id=?", (stage, row["id"]))
                network.event(f"request_{stage or 'updated'}", None, row["id"], targets=(row["sender"], row["recipient"]))
                count += 1
    return {"notices": count}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, required=True)
    parser.add_argument("--project", type=Path)
    parser.add_argument("--knowledge", type=Path)
    commands = parser.add_subparsers(dest="command", required=True)
    commands.add_parser("enroll").add_argument("project_id", type=ident)
    rebind = commands.add_parser("rebind", help="verify and bind a moved checkout at the current directory")
    rebind.add_argument("project_id", type=ident)
    rebind.add_argument("--from", dest="old_path", type=Path, required=True)
    for action in ("grant", "revoke"):
        grant = commands.add_parser(action)
        grant.add_argument("left", type=ident)
        grant.add_argument("right", type=ident)
        if action == "grant":
            grant.add_argument("--scopes", required=True)
    for action in ("session-grant", "session-revoke"):
        grant = commands.add_parser(action)
        grant.add_argument("source", type=ident)
        grant.add_argument("--scope", choices=tuple(SESSION_OPERATIONS.values()), required=True)
    for action in ("prepare-local", "eligible", "inspect", "export", "reconcile", "actor", "access-ui",
                   "continuation-native", "continuation-worker", "session-native", "session-ui"):
        commands.add_parser(action)
    commands.add_parser("session-recover", help="verify an unconfirmed launch from its enrolled target checkout").add_argument("receipt", type=int)
    detached = commands.add_parser("resume", help="approve one bounded reply for an exact saved receiver")
    detached.add_argument("--session", required=True)
    detached.add_argument("--request", type=int, required=True)
    detached.add_argument("--max-cost", required=True, metavar="USD")
    detached.add_argument("--max-time", type=int, required=True, metavar="SECONDS")
    args = parser.parse_args(argv)
    try:
        if args.command == "eligible":
            result = {"eligible": eligible(args.db, args.project)}
        elif args.command == "prepare-local":
            require(args.project is not None, "choose the checkout to prepare")
            with Network(args.db, args.project, create=not eligible(args.db, args.project), prepare=True) as network:
                if network.project_id is None:
                    network.enroll()
            result = {"ready": True}
        elif args.command == "reconcile":
            result = reconcile_network(args.db, args.knowledge, args.project)
        else:
            with Network(args.db, args.project, args.knowledge, create=args.command == "enroll",
                         read_only=args.command in ("inspect", "export")) as network:
                if args.command in ("actor", "access-ui", "continuation-native", "continuation-worker", "session-native", "session-ui", "resume", "session-recover"):
                    os.environ["OMP_RU_NETWORK_DB"] = str(args.db)
                    if args.knowledge:
                        os.environ["OMP_RU_KNOWLEDGE_DB"] = str(args.knowledge)
                    else:
                        os.environ.pop("OMP_RU_KNOWLEDGE_DB", None)
                if args.command in ("actor", "access-ui", "continuation-native", "continuation-worker", "session-native", "session-ui"):
                    raw = sys.stdin.buffer.read(65537)
                    require(len(raw) <= 65536, "network request exceeds 64 KiB")
                    request = json.loads(raw)
                    if args.command == "continuation-worker":
                        keys(request, "action data", "worker receiver command")
                        result = network.continuation_worker(request["action"], request.get("data", {}))
                    elif args.command == "session-ui":
                        keys(request, "origin action data", "native session UI command")
                        require(request.get("action") == "open", "unknown session UI operation")
                        result = SessionLaunches(network).open_window(request["origin"], request.get("data", {}))
                    else:
                        keys(request, "origin action data", "network command")
                        dispatch = {"actor": network.run, "access-ui": network.access_ui,
                                    "continuation-native": network.continuation_native,
                                    "session-native": SessionLaunches(network).native}[args.command]
                        result = dispatch(request["origin"], request["action"], request.get("data", {}))
                elif args.command == "resume":
                    result = resume(network, args.session, args.request, args.max_cost, args.max_time)
                elif args.command == "session-recover":
                    result = SessionLaunches(network).recover(args.receipt)
                elif args.command == "enroll":
                    result = network.enroll(args.project_id)
                elif args.command == "rebind":
                    result = network.rebind(args.project_id, args.old_path)
                elif args.command in ("grant", "revoke"):
                    result = network.grant(args.left, args.right, set(args.scopes.split(",")) if args.command == "grant" else set(),
                                           revoke=args.command == "revoke")
                elif args.command in ("session-grant", "session-revoke"):
                    result = SessionLaunches(network).operator_grant(args.source, args.scope, revoke=args.command == "session-revoke")
                else:
                    network.enrolled()
                    project = network.project_id
                    name = network.project_name(project)
                    result = {"schema": 1, "project": name, "project_id": project, "grants": []}
                    launch = SessionLaunches(network)
                    result.update(implicit_approvals=network.implicit_approvals(project), session_grants=launch.grants(project),
                                  session_launches=launch.panel(project=project))
                    for row in network.db.execute("SELECT * FROM grants WHERE a=? OR b=? ORDER BY a,b", (project, project)):
                        a, b = sorted((network.project_name(row["a"]), network.project_name(row["b"])))
                        result["grants"].append(dict(row) | {"a": a, "b": b, "scopes": load(row["scopes"])})
                    if args.command == "export":
                        result["actors"] = [dict(row) | {"project": name, "profile": load(row["profile"])} for row in network.db.execute(
                            "SELECT * FROM actors WHERE project=? ORDER BY seen DESC LIMIT ?", (project, LIMIT))]
                        result["coverage"] = {"limit_per_actor": LIMIT, "audience": "addressed", "metadata_only": True}
                        views = [network.panel(row) for row in network.db.execute("SELECT * FROM actors WHERE project=? ORDER BY seen DESC LIMIT ?", (project, LIMIT))]
                        for key in ("messages", "requests", "teams"):
                            result[key] = list({row["id"]: {k: v for k, v in row.items() if k not in ("body", "context", "goal")}
                                                for view in views for row in view[key]}.values())
        print(json_text(result))
        return 0
    except TaskError as error:
        print(str(error), file=sys.stderr)
    except (OSError, ValueError, TypeError, KeyError, sqlite3.Error):
        print("Local collaboration operation could not be verified. Check the retained receipt before retrying.", file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
