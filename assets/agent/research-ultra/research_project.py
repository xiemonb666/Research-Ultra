"""Project collaboration on the workstation task ledger."""

import json
import re
import sqlite3
from contextlib import contextmanager

from task_protocol import (
    COLLAB_KIND, COLLAB_SCOPE, TaskError, artifact_inventory, bindings, bounded_int, clean_label,
    checkout_digest, fingerprint, gate_reason, ident, input_error, json_text, keys, normalize, receipt_seal, require, topology, wall,
)
from harness_trials import Trials
from research_evidence import Evidence
from research_mail import MESSAGE_EVENT_INDEX, Mail, message_refs, record_notice
from scientific_discovery import Discovery

ACTOR = re.compile(r"[a-f0-9]{24}\Z")
TEAM_ROLES = {"research-collaborator", "research-challenger"}
DEFAULT_AGENT_SLOTS = 6
WORK_LIMIT = 16_384
WORK_PREVIEW = 240
TODO_FIELDS = "title work parent deps evidence spec phase"
SPEC_FIELDS = "context goal constraints deliverables acceptance"
MAIL_TOPICS = ("coordination", "evidence", "disagreement", "falsification", "correction", "dependency", "handoff",
               "review", "evidence_request", "experiment_result")
TODO_EVENTS = ("research_task_defined", "research_task_revised", "research_task_reopened", "research_task_assigned",
               "research_task_claimed", "research_task_transfer", "research_task_release", "research_task_cancel",
               "research_task_finish", "research_task_parked", "research_result_invalidated", "knowledge_bound",
               "science_experiment_registered", "gate_attested", "gate_revoked", "research_task_ordered")
TODO_SCHEMA = (
    """CREATE TABLE IF NOT EXISTS ru_todo_revisions(
        task TEXT NOT NULL REFERENCES ru_assignments(task), revision INTEGER NOT NULL,
        event INTEGER NOT NULL REFERENCES events(seq), body TEXT NOT NULL, identity TEXT,
        phase TEXT, review_required INTEGER NOT NULL, prior_outcome TEXT,
        PRIMARY KEY(task,revision)) WITHOUT ROWID""",
    "CREATE INDEX IF NOT EXISTS ru_todo_identity ON ru_todo_revisions(identity)",
    "CREATE INDEX IF NOT EXISTS ru_task_history ON events(task,seq)",
    """CREATE TABLE IF NOT EXISTS ru_todo_assignees(
        task TEXT PRIMARY KEY REFERENCES ru_assignments(task), assignee TEXT NOT NULL REFERENCES ru_participants(id))""",
    # Keep assignment safety when a previous driver reopens the same ledger.
    """CREATE TRIGGER IF NOT EXISTS ru_todo_respect_offer BEFORE UPDATE OF owner ON ru_assignments
        WHEN new.owner IS NOT NULL AND EXISTS (
            SELECT 1 FROM ru_todo_assignees WHERE task=new.task AND assignee<>new.owner)
        BEGIN SELECT RAISE(ABORT,'task was assigned to another Agent'); END""",
    """CREATE TRIGGER IF NOT EXISTS ru_todo_consume_offer AFTER UPDATE OF owner ON ru_assignments
        WHEN new.owner IS NOT NULL
        BEGIN DELETE FROM ru_todo_assignees WHERE task=new.task AND assignee=new.owner; END""",
)
TODO_SCOPE_SCHEMA = (
    """CREATE TABLE IF NOT EXISTS ru_todo_scopes(
        task TEXT PRIMARY KEY REFERENCES ru_assignments(task), assignee TEXT NOT NULL REFERENCES ru_participants(id))""",
    "CREATE TABLE IF NOT EXISTS ru_todo_write_permit(id INTEGER PRIMARY KEY CHECK(id=1))",
    # A legacy driver can still read the ledger. It must not mutate collaborative
    # assignments once a scope exists, since it cannot check the new authority.
    """CREATE TRIGGER IF NOT EXISTS ru_todo_guard_assignment_insert BEFORE INSERT ON ru_assignments
        WHEN EXISTS(SELECT 1 FROM ru_todo_scopes) AND NOT EXISTS(SELECT 1 FROM ru_todo_write_permit)
        BEGIN SELECT RAISE(ABORT,'update Research Ultra before writing managed Todo work'); END""",
    """CREATE TRIGGER IF NOT EXISTS ru_todo_guard_assignment_update BEFORE UPDATE OF owner,fence ON ru_assignments
        WHEN EXISTS(SELECT 1 FROM ru_todo_scopes) AND NOT EXISTS(SELECT 1 FROM ru_todo_write_permit)
        BEGIN SELECT RAISE(ABORT,'update Research Ultra before writing managed Todo work'); END""",
)
MAIL_SCHEMA = """CREATE TABLE IF NOT EXISTS ru_message_meta(
    message INTEGER PRIMARY KEY REFERENCES ru_messages(id), topic TEXT, visibility TEXT NOT NULL, at REAL NOT NULL)"""
SCHEMA = (
    """CREATE TABLE ru_participants(
        id TEXT PRIMARY KEY, session TEXT NOT NULL, root TEXT NOT NULL, native TEXT NOT NULL,
        parent TEXT REFERENCES ru_participants(id), depth INTEGER NOT NULL, role TEXT NOT NULL,
        UNIQUE(root,native))""",
    """CREATE TABLE ru_assignments(
        task TEXT PRIMARY KEY REFERENCES tasks(id), work TEXT NOT NULL UNIQUE,
        owner TEXT REFERENCES ru_participants(id), fence INTEGER NOT NULL DEFAULT 0,
        bindings TEXT, result TEXT, work_json TEXT)""",
    "CREATE UNIQUE INDEX ru_one_assignment ON ru_assignments(owner) WHERE owner IS NOT NULL",
    """CREATE TABLE ru_messages(
        id INTEGER PRIMARY KEY, sender TEXT NOT NULL REFERENCES ru_participants(id), request TEXT NOT NULL,
        task TEXT REFERENCES tasks(id), body TEXT NOT NULL, priority INTEGER NOT NULL, scope TEXT NOT NULL,
        reply_to INTEGER REFERENCES ru_messages(id), UNIQUE(sender,request))""",
    """CREATE TABLE ru_delivery(
        message INTEGER NOT NULL REFERENCES ru_messages(id), recipient TEXT NOT NULL REFERENCES ru_participants(id),
        ack REAL, PRIMARY KEY(message,recipient))""",
    "CREATE INDEX ru_inbox ON ru_delivery(recipient,ack,message)",
    """CREATE TABLE ru_subscriptions(
        task TEXT NOT NULL REFERENCES tasks(id), actor TEXT NOT NULL REFERENCES ru_participants(id),
        PRIMARY KEY(task,actor))""",
    # A previous release can still use and read its own compiled DAG on rollback.
    """CREATE TRIGGER ru_agent_not_external BEFORE UPDATE OF state ON tasks
        WHEN new.state='external' AND json_extract(new.spec,'$.kind')='research-agent'
        BEGIN SELECT RAISE(ABORT,'research-agent work uses a collaborative claim'); END""",
)


class DefineRejected(TaskError):
    """A declaration failed inside its write transaction."""


@contextmanager
def defining(path):
    try:
        yield
    except TaskError as error:
        raise DefineRejected(f"{path}: {error}") from error


def definition_keys(value, allowed, path):
    if not isinstance(value, dict):
        raise DefineRejected(f"{path}: expected an object")
    fields = allowed.split()
    for key in value:
        if key not in fields:
            raise DefineRejected(f"{path}: unknown field {json_text(key[:80])}. Allowed fields: {', '.join(fields)}")


def text(value, limit, name):
    require(isinstance(value, str) and 0 < len(value) <= limit and "\0" not in value and value.strip()
            and not any(0xD800 <= ord(c) <= 0xDFFF for c in value),
            f"{name} must contain 1..{limit} Unicode characters")
    return value


def work_label(value):
    return " ".join(value.casefold().split())


def work_identity(document, deps):
    parts = [work_label(document["work"]), document["evidence"], deps]
    if document["replication"] is not None:
        parts.append(work_label(document["replication"]))
    # Native checklist work is distinct across plans, even after presentation edits.
    if "native_todo" in document:
        parts.append(document["native_todo"])
    return fingerprint(parts)


def change_document(base, changes):
    document = dict(base)
    for key in ("title", "work", "parent", "deps", "evidence", "phase"):
        if key in changes:
            document[key] = changes[key]
    if "work" in changes:
        text(document["work"], WORK_LIMIT, "original work")
    if (phase := document.get("phase")) is not None:
        require(phase and clean_label(phase) == phase, "invalid research phase")
    if "spec" in changes:
        sections = changes["spec"]
        keys(sections, SPEC_FIELDS, "research specification")
        document["spec"] = dict(document["spec"])
        for section, value in sections.items():
            if value is None:
                document["spec"].pop(section, None)
            else:
                document["spec"][section] = text(value, 4096, section)
    return document


def todo_create_args(args):
    keys(args, "request plan initial phases source expected", "native Todo declaration")
    request = text(args.get("request"), 512, "Todo request")
    plan = ident(args["plan"]) if "plan" in args else None
    initial = args.get("initial", False)
    require(type(initial) is bool, "Todo initial must be true or false")
    require(not initial or plan is None, "Todo initialization does not take a parent plan")
    expected = bounded_int(args["expected"], 1, 2**31 - 1, "expected plan revision") if "expected" in args else None
    require(expected is None or plan is not None, "select an existing plan to check its revision")
    source = args.get("source")
    if "source" in args:
        keys(source, "session entry origin", "private Todo source")
        for field in ("session", "entry"):
            value = source.get(field)
            require(value and clean_label(value, 160) == value, f"invalid private Todo source {field}")
        if "origin" in source:
            origin = source["origin"]
            if isinstance(origin, dict) and origin.get("kind") == "legacy":
                keys(origin, "kind session entry", "legacy Todo source")
                require(origin.get("session") == source["session"], "legacy Todo source belongs to another session")
                entry = origin.get("entry")
                require(entry and clean_label(entry, 160) == entry, "invalid legacy Todo source entry")
            else:
                keys(origin, "kind file sha256", "Todo file source")
                file, digest = origin.get("file"), origin.get("sha256")
                require(origin.get("kind") == "file" and isinstance(file, str) and file and len(file) <= 260 and
                        not re.search(r"[\\/:\x00-\x1f\x7f]", file) and isinstance(digest, str) and
                        re.fullmatch(r"[a-f0-9]{64}", digest), "invalid Todo file source")
        require(not plan or expected is not None, "supply the expected revision of the publication destination")
    phases = args.get("phases")
    require(isinstance(phases, list) and (initial or phases), "invalid Todo phases")
    phase_names, labels = set(), set()
    for phase in phases:
        keys(phase, "name items", "Todo phase")
        name = phase.get("name")
        require(clean_label(name) == name and bool(name), "invalid Todo phase name")
        require(name not in phase_names, "duplicate Todo phase name")
        phase_names.add(name)
        items = phase.get("items")
        require(isinstance(items, list) and (initial or items), "invalid or empty Todo phase items")
        for item in items:
            text(item, WORK_LIMIT, "original work")
            if source is None:
                label = work_label(item)
                require(label not in labels, "duplicate Todo work in declaration")
                labels.add(label)
    require(source is None or any(phase["items"] for phase in phases), "private Todo is empty")
    return request, plan, initial, phases, source, expected


def validate_origin(origin):
    keys(origin, "session root native parent depth role", "native actor")
    session, root, name, role, depth = (origin[key] for key in ("session", "root", "native", "role", "depth"))
    for value in (session, root, name):
        require(clean_label(value) == value and bool(value), "invalid native identity")
    main = role == "main"
    parent = origin.get("parent")
    require((main and depth == 0 and root == session and parent is None) or
            (role in TEAM_ROLES and depth > 0 and root != session and isinstance(parent, str)),
            "session is outside the collaboration role")
    return session, root, name, role, depth, main, parent


class Project:
    def __init__(self, store, *, setup=False):
        self.store = store
        self.db = store.db
        self.evidence = Evidence(store)
        installed, _ = store.checkout_binding()
        if installed is None and setup:
            for ddl in (*SCHEMA, *self.evidence.schema):
                self.db.execute(ddl)
            installed = checkout_digest(store.project)
            store.set(COLLAB_SCOPE, installed)
            store.event(None, "collaboration_opened")
            store.collaboration = True
        self.scope = installed
        self.ready = installed is not None

    def participant(self, origin, *, join):
        session, root, name, role, depth, main, parent_name = validate_origin(origin)
        actor = fingerprint([self.scope, session, name])[:24]
        own = self.db.execute("SELECT * FROM ru_participants WHERE id=?", (actor,)).fetchone()
        if own is not None:
            require(own["root"] == root and own["role"] == role and own["depth"] == depth, "native session identity changed")
            return actor, main
        require(join, "join the project first")
        parent = self.db.execute("SELECT id,depth FROM ru_participants WHERE root=? AND native=?", (root, parent_name)).fetchone()
        require(main or parent is not None and parent["depth"] == depth - 1, "parent has not joined this project")
        previous = self.db.execute("SELECT id FROM ru_participants WHERE root=? AND native=?", (root, name)).fetchone()
        require(previous is None, "native name was already bound to a different session")
        self.db.execute("INSERT INTO ru_participants VALUES(?,?,?,?,?,?,?)",
                        (actor, session, root, name, parent["id"] if parent else None, depth, role))
        self.store.event(None, "collaborator_joined", {"actor": actor, "parent": parent["id"] if parent else None,
                                                        "depth": depth, "role": role})
        return actor, main

    def snapshot(self, actor=None, *, include_mail=False, complete_members=False):
        if not self.ready:
            return None
        members = [dict(item) for item in self.db.execute(
            "SELECT id,native,role,parent,depth" + (",session,root" if include_mail or complete_members else "") +
            " FROM ru_participants ORDER BY rowid DESC" + ("" if complete_members else " LIMIT 64"))]
        assignments = [dict(item) for item in self.db.execute("SELECT task,owner,fence FROM ru_assignments ORDER BY rowid DESC" +
                                                               ("" if complete_members else " LIMIT 64"))]
        counts = {r[0]: r[1] for r in self.db.execute("SELECT state,count(*) FROM tasks GROUP BY state")}
        inbox = Mail(self.store).unread(actor) if actor is not None else 0
        snapshot = {"members": members, "assignments": assignments, "counts": counts, "unread": inbox,
                    "evidence": self.evidence.catalog(12), "checkpoints": self.evidence.checkpoints(12)}
        return snapshot

    def subscribe(self, actor, action, args):
        keys(args, "task", action)
        task = ident(args.get("task"))
        require(self.db.execute("SELECT 1 FROM tasks WHERE id=?", (task,)).fetchone(), "unknown task thread")
        if action == "subscribe":
            changed = self.db.execute("INSERT OR IGNORE INTO ru_subscriptions VALUES(?,?)", (task, actor)).rowcount
        else:
            changed = self.db.execute("DELETE FROM ru_subscriptions WHERE task=? AND actor=?", (task, actor)).rowcount
        if changed:
            self.store.event(task, f"mail_{action}", {"actor": actor})
        return {"task": task, "subscribed": action == "subscribe"}

    def agent_limit(self):
        capacity = self.store.setting("capacity")
        return DEFAULT_AGENT_SLOTS if capacity is None else capacity["limits"].get("agent")

    def has_table(self, name):
        return self.db.execute("SELECT 1 FROM sqlite_schema WHERE name=? AND type='table'", (name,)).fetchone() is not None

    def has_work_text(self):
        return self.db.execute("SELECT 1 FROM pragma_table_info('ru_assignments') WHERE name='work_json'").fetchone() is not None

    def setup_todo(self):
        if not self.has_table("ru_todo_revisions"):
            for statement in TODO_SCHEMA:
                self.db.execute(statement)
        if not self.has_work_text():
            self.db.execute("ALTER TABLE ru_assignments ADD COLUMN work_json TEXT")

    def revision_row(self, task, revision=None):
        if not self.has_table("ru_todo_revisions"):
            return None
        if revision is None:
            return self.db.execute("SELECT * FROM ru_todo_revisions WHERE task=? ORDER BY revision DESC LIMIT 1", (task,)).fetchone()
        return self.db.execute("SELECT * FROM ru_todo_revisions WHERE task=? AND revision=?", (task, revision)).fetchone()

    def revision(self, task):
        if self.has_table("ru_todo_revisions"):
            return self.db.execute("SELECT coalesce(max(revision),1) FROM ru_todo_revisions WHERE task=?", (task,)).fetchone()[0]
        return 1

    def creator(self, task):
        event = self.db.execute("SELECT seq,json_extract(data,'$.actor') AS actor FROM events "
                                "WHERE task=? AND name='research_task_defined' ORDER BY seq LIMIT 1", (task,)).fetchone()
        return (event["actor"], event["seq"]) if event else (None, None)

    def todo_scopes(self):
        if not self.has_table("ru_todo_scopes"):
            return {}
        return dict(self.db.execute("SELECT task,assignee FROM ru_todo_scopes"))

    def todo_authority(self, name, rows, scopes, *, inherited=False):
        """Find the nearest explicit grant and the top collaborative ancestor."""
        root = None
        cursor = name
        while cursor is not None:
            row = rows[cursor]
            if not (inherited and cursor == name) and cursor in scopes:
                return (cursor, scopes[cursor]), None
            if row["spec"]["kind"] == COLLAB_KIND:
                root = cursor
            cursor = row["spec"]["parent"]
        return None, root

    def todo_access(self, actor, name, rows, scopes, *, manage=False, inherited=False):
        if actor == "operator":
            return manage
        grant, root = self.todo_authority(name, rows, scopes, inherited=inherited)
        if grant is not None:
            return actor == grant[1]
        if root is None:
            return not manage  # A compute-only tree has no collaborative owner.
        creator, _ = self.creator(root)
        member = self.db.execute("SELECT p.depth,p.root=c.root AS same_root FROM ru_participants p,ru_participants c "
                                 "WHERE p.id=? AND c.id=?", (actor, creator)).fetchone()
        return bool(member and member["same_root"] and
                    (not manage or member["depth"] == 0 or self.creator(name)[0] == actor))

    @staticmethod
    def todo_descendants(name, rows):
        children = {}
        for task, row in rows.items():
            children.setdefault(row["spec"]["parent"], []).append(task)
        pending = list(children.get(name, ()))
        for child in pending:
            pending.extend(children.get(child, ()))
        return pending

    @staticmethod
    def idle_subtree(tasks, rows):
        active = next((name for name in tasks if rows[name]["state"] in ("claimed", "running", "external", "uncertain")), None)
        require(active is None, f"active Todo work {active} must be parked or settled first")

    def check_todo_move(self, actor, name, parent, rows, scopes):
        require(parent is None or parent in rows, "unknown destination Todo parent")
        before, _ = self.todo_authority(name, rows, scopes)
        after = self.todo_authority(parent, rows, scopes)[0] if parent is not None else None
        require(before == after and self.todo_access(actor, name, rows, scopes, manage=True) and
                (parent is None or self.todo_access(actor, parent, rows, scopes, manage=True)),
                "cannot move work outside your Todo scope")
        descendants = self.todo_descendants(name, rows)
        require(not scopes.keys() & set(descendants), "clear delegated child scopes before moving their parent")
        self.idle_subtree(descendants, rows)

    @contextmanager
    def todo_write(self):
        require(self.db.in_transaction and not self.store.read_only, "Todo changes require the task ledger write transaction")
        if not self.has_table("ru_todo_write_permit"):
            yield
            return
        self.db.execute("INSERT INTO ru_todo_write_permit VALUES(1)")
        try:
            yield
        finally:
            self.db.execute("DELETE FROM ru_todo_write_permit")

    def write_assignment(self, statement, parameters):
        with self.todo_write():
            self.db.execute(statement, parameters)

    def task_metadata(self):
        if self.has_table("ru_todo_revisions"):
            fields = "coalesce(r.revision,1) AS revision,r.phase,r.review_required"
            # Revisioned ledgers index events by task and sequence, including older tasks without revisions.
            joins = """LEFT JOIN ru_todo_revisions r ON r.task=a.task AND r.revision=(
                    SELECT max(revision) FROM ru_todo_revisions WHERE task=a.task)
                LEFT JOIN events e ON e.seq=(SELECT seq FROM events WHERE task=a.task
                    AND name='research_task_defined' ORDER BY seq LIMIT 1)"""
        else:
            fields = "1 AS revision"
            # Old ledgers may lack the task-history index. Find their definition events in one pass.
            joins = """LEFT JOIN (SELECT task,min(seq) AS seq FROM events WHERE name='research_task_defined' GROUP BY task)
                origin ON origin.task=a.task LEFT JOIN events e ON e.seq=origin.seq"""
        if self.has_table("ru_todo_assignees"):
            fields += ",s.assignee"
            joins += " LEFT JOIN ru_todo_assignees s ON s.task=a.task"
        if self.has_table("ru_todo_scopes"):
            fields += ",s2.assignee AS scope_assignee"
            joins += " LEFT JOIN ru_todo_scopes s2 ON s2.task=a.task"
        if self.has_table("ru_todo_order"):
            fields += ",o.position"
            joins += " LEFT JOIN ru_todo_order o ON o.task=a.task"
        return {r["task"]: dict(r) for r in self.db.execute(f"""SELECT a.task,a.owner,a.fence,a.bindings,
            {fields},e.seq AS definition_seq,json_extract(e.data,'$.actor') AS creator FROM ru_assignments a {joins}""")}

    def project_task(self, row, rows, gates, metadata, science):
        name, state, result = row["id"], row["state"], row["result"] or {}
        projected = {key: metadata[key] for key in (
            "owner", "assignee", "scope_assignee", "creator", "revision", "phase", "position", "definition_seq"
        ) if metadata.get(key) is not None}
        if result.get("actor"):
            projected["finisher"] = result["actor"]
        if state == "group":
            projected["group"] = True
        elif state == "interrupted" and metadata:
            projected["cancelled"] = True
        elif state == "invalid_evidence":
            projected.update(review="invalid_evidence", blocked=row["reason"])
        elif state in ("queued", "claimed", "succeeded"):
            if state == "queued" and metadata and metadata.get("owner") is None:
                parked = self.db.execute("""SELECT json_extract(e.data,'$.revision') AS revision
                    FROM events e JOIN ru_checkpoints c ON c.task=e.task AND c.revision=json_extract(e.data,'$.revision')
                    WHERE e.task=? AND e.name='research_task_parked' AND json_extract(e.data,'$.fence')=?
                      AND c.revision=(SELECT max(revision) FROM ru_checkpoints WHERE task=c.task)
                      AND json_extract(c.body,'$.status') IS NULL
                      AND json_extract(c.body,'$.task_revision')=? ORDER BY e.seq DESC LIMIT 1""",
                    (name, metadata.get("fence"), metadata.get("revision"))).fetchone()
                if parked is not None:
                    projected["parked"] = parked["revision"]
            current, error = bindings(self.store, row, rows, gates, authorize=False)
            captured = (result.get("bindings") if state == "succeeded" else
                        json.loads(metadata.get("bindings") or "null") if state == "claimed" else current)
            if not error and captured != current:
                error = "task dependency lineage changed"
            if error:
                projected["blocked"] = error
                if state == "succeeded":
                    projected["review"] = "invalid_evidence"
            elif state == "succeeded":
                acceptance, evidence = (gates.get((name, kind)) for kind in ("acceptance", "evidence"))
                if science and all(mark and mark.get("completion") == fingerprint(result) and
                                   mark.get("science_protocol") == science for mark in (acceptance, evidence)):
                    projected["review"] = "conflicting_reviews"
                elif not gate_reason(self.store.project, row, {"task": name, "require": "acceptance"}, gates):
                    projected["review"] = "accepted"
                elif science and evidence and evidence.get("science_protocol") == science and not gate_reason(
                        self.store.project, row, {"task": name, "require": "evidence"}, gates):
                    projected["review"] = "rejected"
                else:
                    projected["review"] = "awaiting_review" if science or metadata.get("review_required") else "delivered"
        return projected

    def todo_board(self, actor, snapshot):
        """Annotate the authenticated snapshot in the same read transaction as its task states."""
        from research_goals import Goals

        rows = self.store.tasks()
        discovery = Discovery(self.store)
        protected = discovery.development_exclusions(rows)
        scopes = self.todo_scopes()
        goals = Goals(self.store)
        task_rows = [item for item in snapshot["tasks"] if item["id"] not in protected]
        collaboration = snapshot["collaboration"]
        members = collaboration["members"]
        occupied = {item["owner"] for item in collaboration["assignments"] if item["owner"]}
        idle_roots = {member["root"] for member in members if member["id"] not in occupied}
        owners = {item["id"]: item.get("creator_root") for item in task_rows}
        parents = {row["spec"]["parent"] for row in rows.values()}
        criteria, goal_criteria, evidence = {}, {}, {}
        if self.has_table("ru_todo_revisions"):
            criteria = {(row[0], row[1]): row[2] for row in self.db.execute("""SELECT r.task,r.revision,
                json_extract(r.body,'$.spec.acceptance') FROM ru_todo_revisions r WHERE r.review_required
                AND r.revision=(SELECT max(revision) FROM ru_todo_revisions WHERE task=r.task)""")}
        if self.has_table("ru_goal_tasks"):
            for task, revision, criterion in self.db.execute("""SELECT l.task,l.task_revision,json_extract(r.body,'$.criterion')
                FROM ru_goal_tasks l JOIN ru_goal_revisions r ON r.id=l.goal AND r.revision=l.revision
                WHERE r.revision=(SELECT max(revision) FROM ru_goal_revisions WHERE id=r.id)
                AND json_type(r.body,'$.criterion')='text' ORDER BY l.goal"""):
                goal_criteria.setdefault((task, revision), criterion)
        for task, name, revision in self.db.execute("SELECT task,record,version FROM ru_task_evidence ORDER BY task,record"):
            evidence.setdefault(task, []).append([name, revision])

        counts = {}
        for item in task_rows:
            name, state = item["id"], item["state"]
            counts[state] = counts.get(state, 0) + 1
            if item.get("revision") is None or name in parents or state in ("group", "interrupted") or item.get("review") == "accepted":
                continue
            target = item.get("assignee") or item.get("owner")
            root = None
            if target is None:
                grant, root = self.todo_authority(name, rows, scopes)
                target = grant[1] if grant else None
            blocker = item.get("blocked")
            if state == "queued" and not blocker:
                blocker = goals.task_hold(name)
                if not blocker and discovery.ready():
                    _, blocker = discovery.admission(rows[name], verify_governance=True)
                if not blocker and (target in occupied or target is None and root is not None and
                                    owners.get(root) not in idle_roots):
                    blocker = "eligible Agent must finish or release an existing claim"
                if blocker:
                    item["blocked"] = blocker
            refs = evidence.get(name, [])
            try:
                if refs:
                    self.evidence.check(refs, verify=False)
            except (OSError, ValueError, sqlite3.Error):
                refs = None
            current = (name, item["revision"])
            item["todo"] = {"criterion": criteria.get(current) or goal_criteria.get(current), "evidence": refs,
                            "role": target or "project agent"}

        return {**{key: snapshot[key] for key in ("schema", "at", "scheduler", "capacity", "observation")},
                "counts": counts, "tasks": task_rows,
                "collaboration": {**collaboration, "actor": actor, "evidence": [], "checkpoints": [],
                                  "assignments": [item for item in collaboration["assignments"] if item["task"] not in protected]}}

    def protected_thread(self, task, rows):
        discovery = Discovery(self.store)
        inventory = discovery.sealed_inventory()
        return bool(inventory[0]) and task in discovery.development_exclusions(rows, inventory=inventory)

    def protocols(self):
        if not Discovery(self.store).ready():
            return {}
        return {r["task"]: r["digest"] for r in self.db.execute("SELECT task,digest FROM ru_experiments")}

    def history(self, task, before):
        places = ",".join("?" for _ in TODO_EVENTS)
        events = [dict(r) for r in self.db.execute(f"""SELECT seq,at,name,data FROM events
            WHERE task=? AND seq<? AND name IN ({places}) ORDER BY seq DESC LIMIT 33""", (task, before, *TODO_EVENTS))]
        for event in events[:32]:
            event["data"] = json.loads(event["data"])
        return events[:32], events[31]["seq"] if len(events) > 32 else None

    def board_index(self, args):
        keys(args, "scope after", "board task index")
        after = ident(args["after"]) if "after" in args else ""
        limit = 64
        discovery = Discovery(self.store)
        inventory = discovery.sealed_inventory()
        excluded = discovery.development_exclusions(self.store.tasks(), inventory=inventory) if inventory[0] else set()
        tasks = []
        for row in self.db.execute("""SELECT id,json_extract(spec,'$.title') AS title,
                json_extract(spec,'$.parent') AS parent FROM tasks WHERE id>? ORDER BY id""", (after,)):
            if row["id"] in excluded:
                continue
            if len(tasks) == limit:
                return {"tasks": tasks, "next_after": tasks[-1]["id"]}
            tasks.append(dict(row))
        return {"tasks": tasks, "next_after": None}

    def board(self, actor, task=None, *, revision=None, before=2**53 - 1):
        snapshot = self.snapshot(actor)
        snapshot["actor"] = actor
        rows, gates = self.store.tasks(), self.store.gates()
        metadata, protocols = self.task_metadata(), self.protocols()
        if task is not None:
            require(task in rows, 'unknown task in this project. Call research_lookup with {"operation":"board","data":{"scope":"ids"}}. '
                    "Pass next_after as data.after to continue. Use the matching tasks[].id in data.task.")
            names = [task]
        else:
            order = {"claimed": 0, "running": 0, "external": 0, "queued": 1, "group": 1}
            names = sorted(rows, key=lambda name: order.get(rows[name]["state"], 2))
        tasks = []
        slots = {"limit": self.agent_limit(), "in_use": self.store.agent_slots_in_use()}
        work_text = self.has_work_text()
        for name in names[:48]:
            row, meta = rows[name], metadata.get(name, {})
            deps, evidence = row["spec"]["deps"], self.evidence.required(name)
            item = {"id": name, "title": row["spec"]["title"], "work": None, "kind": row["spec"]["kind"],
                    "state": row["state"], "parent": row["spec"]["parent"], "deps": deps, "evidence": evidence,
                    "owner": meta.get("owner"), "fence": meta.get("fence"), "blocked": row["reason"] if row["state"] != "queued" else None}
            item.update(self.project_task(row, rows, gates, meta, protocols.get(name)))
            if (meta and item["state"] == "queued" and not item["blocked"] and slots["limit"] is not None
                    and slots["in_use"] >= slots["limit"]):
                item["blocked"] = "all project Agent claims are reserved"
            if task is None:
                if work_text and meta:
                    preview, size = self.db.execute("SELECT substr(json_extract(work_json,'$'),1,?), "
                        "length(json_extract(work_json,'$')) FROM ru_assignments WHERE task=?", (WORK_PREVIEW, name)).fetchone()
                    item["work"] = preview
                    if size is not None and size > WORK_PREVIEW:
                        item.update(work_truncated=True, work_locator={"task": name})
                if len(deps) > 8 or len(evidence) > 8:
                    item.update(deps=deps[:8], evidence=evidence[:8], related_truncated=True, work_locator={"task": name})
            else:
                history, cursor = self.history(name, before)
                item.update(history=history, history_before=cursor)
                if meta:
                    document, saved = self.document(row, self.assignment(name))
                    item.update(work=document["work"], spec=document["spec"], replication=document["replication"],
                                creator=meta.get("creator"))
                    if saved:
                        archived = self.db.execute("SELECT prior_outcome FROM ru_todo_revisions WHERE task=? "
                            "AND prior_outcome IS NOT NULL ORDER BY revision DESC LIMIT 1", (name,)).fetchone()
                        if archived:
                            item["prior_outcome"] = ({"status": "unavailable"} if self.protected_thread(name, rows)
                                                     else json.loads(archived[0]))
                    if revision is not None:
                        historical = self.revision_row(name, revision) if revision != item["revision"] else None
                        require(revision == item["revision"] or historical is not None,
                                "unknown task revision. Call research_lookup board with only data.task to see the current revision and history.")
                        item["selected_revision"] = {"revision": revision, **(json.loads(historical["body"]) if historical else document)}
                        after = self.revision_row(name, revision + 1)
                        if after and after["prior_outcome"]:
                            item["selected_revision"]["outcome"] = ({"status": "unavailable"} if self.protected_thread(name, rows)
                                                                     else json.loads(after["prior_outcome"]))
                else:
                    require(revision is None, "executable tasks use immutable declarations")
            tasks.append(item)
        snapshot.update(tasks=tasks, limited=len(names) > len(tasks), agent_slots=slots)
        return snapshot

    def document(self, row, assignment):
        name = row["id"]
        saved = self.revision_row(name)
        document = json.loads(saved["body"]) if saved else {"spec": {}, "phase": None, "group": row["state"] == "group", "replication": None}
        work = assignment["work_json"] if "work_json" in assignment.keys() else None
        document.update(work=json.loads(work) if work is not None else None, evidence=self.evidence.required(name),
                        **{key: row["spec"][key] for key in ("title", "parent", "deps")})
        return document, saved

    def compile(self, name, document, *, evidence_changed, row=None, closed=False):
        inputs = row["spec"]["inputs"] if row else {}
        if evidence_changed:
            document["evidence"], inputs = self.evidence.task_sources(document["evidence"], closed=closed)
        structure = {"title": document["title"], "deps": document["deps"]}
        if document["parent"] is not None:
            structure["parent"] = document["parent"]
        compiled = normalize({"id": name, "kind": COLLAB_KIND, "inputs": inputs, **structure}, {"limits": {}, "gpus": {}})
        document.update({key: compiled[key] for key in ("title", "parent", "deps")})
        require(not document["group"] or not (document["deps"] or document["evidence"]),
                "presentation groups cannot have work dependencies or evidence")
        return compiled if row is None else row["spec"] | {key: compiled[key] for key in ("title", "parent", "deps", "inputs")}

    def distinct_work(self, name, document):
        if document["work"] is None:
            return None
        deps = document["deps"]
        identity = work_identity(document, sorted(deps, key=json_text))
        ordered = work_identity(document, deps)
        duplicate = self.db.execute("SELECT task FROM ru_todo_revisions WHERE identity=? AND task<>? LIMIT 1",
                                    (identity, name)).fetchone()
        if duplicate is None:
            duplicate = self.db.execute("SELECT task FROM ru_assignments WHERE work=? AND task<>?", (ordered, name)).fetchone()
        if duplicate is None and len(deps) > 1:
            # Older immutable keys included dependency order. New aliases use canonical order.
            signature = {json_text(dep) for dep in deps}
            for prior in self.db.execute("""SELECT a.task,a.work,
                    coalesce(json_extract(initial.body,'$.deps'),json_extract(t.spec,'$.deps')) AS deps
                    FROM ru_assignments a JOIN tasks t ON t.id=a.task
                    LEFT JOIN ru_todo_revisions initial ON initial.task=a.task AND initial.revision=1
                    WHERE a.task<>? AND (initial.task IS NULL OR initial.identity IS NULL)
                      AND json_array_length(coalesce(json_extract(initial.body,'$.deps'),json_extract(t.spec,'$.deps')))=?""",
                    (name, len(deps))):
                known = json.loads(prior["deps"])
                if signature == {json_text(dep) for dep in known} and prior["work"] == work_identity(document, known):
                    duplicate = prior
                    break
        require(duplicate is None, f"equivalent work already exists: {duplicate['task']}" if duplicate else "")
        return identity

    def save_revision(self, task, revision, event, document, identity, prior_outcome=None):
        self.db.execute("INSERT INTO ru_todo_revisions VALUES(?,?,?,?,?,?,?,?)",
                        (task, revision, event, json_text(document), identity, document["phase"],
                         "acceptance" in document["spec"], json_text(prior_outcome) if prior_outcome is not None else None))
        if revision > 1:
            self.evidence.invalidate_checkpoint(task, revision, event, document["evidence"])

    def seed_revision(self, name, document, original_event, creator):
        if original_event is None:
            original_event = self.store.event(name, "research_task_defined", {"actor": creator, "legacy": True})
        identity = work_identity(document, sorted(document["deps"], key=json_text)) if document["work"] is not None else None
        self.save_revision(name, 1, original_event, document, identity)

    def evidence_added(self, name, previous):
        """Record a binding made by scientific registration or shared knowledge import."""
        assignment = self.assignment(name)
        if assignment is None:
            return
        row = self.store.tasks()[name]
        require(row["state"] == "queued" and assignment["owner"] is None, "bind evidence before claiming research work")
        document, saved = self.document(row, assignment)
        self.setup_todo()
        if not saved:
            creator, original_event = self.creator(name)
            self.seed_revision(name, document | {"evidence": previous}, original_event, creator)
        revision = (saved["revision"] if saved else 1) + 1
        identity = self.distinct_work(name, document)
        event = self.store.event(name, "research_task_revised", {"actor": None, "reason": "registered evidence binding",
            "from_revision": revision - 1, "revision": revision, "fence": assignment["fence"], "fields": ["evidence"]})
        self.save_revision(name, revision, event, document, identity)

    def create_task(self, name, actor, document, *, detail=None):
        identity = self.distinct_work(name, document)
        self.write_assignment("INSERT INTO ru_assignments(task,work,work_json) VALUES(?,?,?)",
                              (name, work_identity(document, document["deps"]), json_text(document["work"])))
        if document["group"]:
            self.db.execute("UPDATE tasks SET state='group' WHERE id=?", (name,))
        self.evidence.bind(name, document["evidence"], record_todo=False)
        event = self.store.event(name, "research_task_defined", {"actor": actor, "evidence": document["evidence"], **(detail or {})})
        self.save_revision(name, 1, event, document, identity)

    def defined(self, actor, args):
        definition_keys(args, "tasks", "data")
        raw = args.get("tasks")
        if not isinstance(raw, list) or not 0 < len(raw) <= 12:
            raise DefineRejected("data.tasks: supply an array of 1–12 task objects")
        self.setup_todo()
        specs, definitions, groups = [], {}, set()
        network_sources = {}
        for index, item in enumerate(raw):
            path = f"data.tasks[{index}]"
            definition_keys(item, f"id {TODO_FIELDS} group replication fromNetwork", path)
            with defining(f"{path}.id"):
                name = ident(item.get("id"))
                require(name not in definitions, "duplicate task ID in declaration")
            group = item.get("group", False)
            if type(group) is not bool:
                raise DefineRejected(f"{path}.group: expected true or false")
            if "fromNetwork" in item:
                with defining(f"{path}.fromNetwork"):
                    require(self.store.network_path is not None and not group, "network citations require an authorized work task")
                    from research_network import Network
                    session = self.db.execute("SELECT session FROM ru_participants WHERE id=?", (actor,)).fetchone()[0]
                    with Network(self.store.network_path, self.store.project, self.store.knowledge_path, read_only=True) as network, network.transaction():
                        network_sources[name] = network.message_action_source(session, item["fromNetwork"])
            replication = item.get("replication")
            if replication is not None:
                with defining(f"{path}.replication"):
                    text(replication, 80, "distinct replication label")
            if "work" not in item:
                raise DefineRejected(f"{path}.work: supply the full Markdown assignment, even when spec.goal is present")
            if "spec" in item:
                definition_keys(item["spec"], SPEC_FIELDS, f"{path}.spec")
            if isinstance(deps := item.get("deps"), list):
                for edge, dep in enumerate(deps):
                    definition_keys(dep, "task require path", f"{path}.deps[{edge}]")
            defaults = {"title": name, "work": None, "parent": None,
                        "deps": [], "evidence": [], "spec": {}, "phase": None, "group": group, "replication": replication}
            with defining(path):
                document = change_document(defaults, item)
                specs.append(self.compile(name, document, evidence_changed=True))
            definitions[name] = document
            if group:
                groups.add(name)
        if groups:
            for index, spec in enumerate(specs):
                for edge, dep in enumerate(spec["deps"]):
                    if dep["task"] in groups:
                        raise DefineRejected(f"data.tasks[{index}].deps[{edge}].task: work dependencies cannot target "
                                             f"presentation groups ({dep['task']})")
        rows, scopes = self.store.tasks(), self.todo_scopes()
        for index, (name, document) in enumerate(definitions.items()):
            parent = document["parent"]
            if name not in rows and parent in rows and not self.todo_access(actor, parent, rows, scopes):
                raise DefineRejected(f"data.tasks[{index}].parent: outside your Todo scope ({parent})")
        with defining("data.tasks"):
            added = self.store.register(None, specs)
        for index, (name, document) in enumerate(definitions.items()):
            with defining(f"data.tasks[{index}] ({name})"):
                if name in added:
                    source = network_sources.get(name)
                    self.create_task(name, actor, document, detail={"network_source": source} if source else None)
                    continue
                prior = self.assignment(name)
                require(prior is not None, "task identity or evidence closure changed")
                saved = self.revision_row(name)
                if saved:
                    previous = json.loads(saved["body"])
                    work_matches = (work_label(previous["work"]) == work_label(document["work"]) if previous["work"] is not None
                                    else prior["work"] == work_identity(document, document["deps"]))
                    same = work_matches and all(previous[key] == document[key] for key in ("spec", "phase", "group", "replication"))
                else:
                    same = (prior["work"] == work_identity(document, document["deps"]) and document["phase"] is None
                            and not (document["group"] or document["spec"]))
                require(same and self.evidence.required(name) == document["evidence"], "task identity or evidence closure changed")
                if name in network_sources:
                    _, event = self.creator(name)
                    raw_source = self.db.execute("SELECT data FROM events WHERE seq=?", (event,)).fetchone()
                    require(raw_source and json.loads(raw_source[0]).get("network_source") == network_sources[name],
                            "the original declaration has a different network citation")
                if prior["work_json"] is None:
                    self.db.execute("UPDATE ru_assignments SET work_json=? WHERE task=?", (json_text(document["work"]), name))
        return {"registered": added}

    def todo_create(self, actor, request, target, initial, phases, source=None, expected=None):
        member = self.db.execute("SELECT root,session FROM ru_participants WHERE id=?", (actor,)).fetchone()
        require(member is not None, "join the project first")
        require(source is None or source["session"] == member["session"], "private Todo source belongs to another session")
        request_key = fingerprint([actor, request])
        initial_plan = f"todo-plan-{request_key[:32]}"
        leaf_prefix = f"todo-task-{request_key[:32]}"
        first_leaf = f"{leaf_prefix}-0"
        plan = initial_plan if initial else target
        if plan is None:
            plan = f"todo-plan-{fingerprint(['default', member['root']])[:32]}"
        digest = fingerprint([plan, initial, phases] + ([source] if source is not None else []))
        # A nonempty operation records its receipt on its first leaf. An empty init records it on its plan.
        previous = self.db.execute("SELECT data FROM events WHERE task IN (?,?) AND name='native_todo_created'",
                                   (first_leaf, initial_plan)).fetchone()
        if previous is not None:
            receipt = json.loads(previous[0])
            require(receipt["request"] == request_key and receipt["fingerprint"] == digest,
                    "Todo request already binds different content")
            return {"plan": receipt["plan"], "tasks": receipt["tasks"]}

        rows = self.store.tasks()
        require(target is None or plan in rows, "unknown Todo parent plan or task")
        if expected is not None:
            require(expected == self.revision(plan), "Todo parent revision changed")
        protected = Discovery(self.store).development_exclusions(rows) if plan in rows else set()
        require(plan not in protected, "protected research cannot have native Todo work")
        scopes = self.todo_scopes()
        definitions = {}
        leaves = []

        def add(name, work, title, parent, phase, marker):
            require(name not in rows and name not in definitions, "native Todo ID already exists")
            definitions[name] = {"title": title, "work": work, "parent": parent, "phase": phase,
                                 "deps": [], "evidence": [], "spec": {}, "group": marker[1] != "task",
                                 "replication": None, "native_todo": marker}

        def group(name, title, parent, kind, phase=None):
            marker = [plan, kind, phase]
            row = rows.get(name)
            if row is None:
                add(name, title, title, parent, phase, marker)
                return
            require(name not in protected, "protected research cannot have native Todo work")
            saved = self.revision_row(name)
            require(not initial and row["state"] == "group" and row["spec"]["parent"] == parent and saved is not None
                    and json.loads(saved["body"]).get("native_todo") == marker, "native Todo group identity changed")

        if target is None:
            group(plan, "Todo plan", None, "plan")
        for phase in phases:
            label = phase["name"]
            parent = f"todo-phase-{fingerprint([plan, label])[:32]}"
            group(parent, label, plan, "phase", label)
            destination = parent if parent in rows else plan
            require(destination not in rows or self.todo_access(actor, destination, rows, scopes), "outside your Todo scope")
            for work in phase["items"]:
                name = f"{leaf_prefix}-{len(leaves)}"
                title = clean_label(" ".join(work.split())) or name
                marker = [plan, "task", None]
                if source is not None:
                    marker.extend((request_key, len(leaves)))
                add(name, work, title, parent, label, marker)
                if source is not None:
                    definitions[name]["todo_source"] = source
                leaves.append(name)

        self.setup_todo()
        specs = [self.compile(name, document, evidence_changed=True) for name, document in definitions.items()]
        self.store.register(None, specs)
        leaf_ids = set(leaves) if source is not None else ()
        for name, document in definitions.items():
            detail = {"source": source} if name in leaf_ids else None
            self.create_task(name, actor, document, detail=detail)
        result = {"plan": plan, "tasks": leaves}
        self.store.event(first_leaf if leaves else plan, "native_todo_created",
                         {"actor": actor, "request": request_key, "fingerprint": digest, **result,
                          **({"source": source} if source is not None else {})})
        return result

    def todo_order(self, actor, args):
        require(self.db.in_transaction and not self.store.read_only, "Todo changes require the task ledger write transaction")
        keys(args, "task expected position", "Todo order")
        name = ident(args.get("task"))
        expected = bounded_int(args.get("expected"), 1, 2**31 - 1, "expected task revision")
        require("position" in args, "supply a sibling position or null for automatic order")
        position = args["position"]
        if position is not None:
            position = bounded_int(position, 1, 2**53 - 1, "Todo position")
        rows, scopes = self.store.tasks(), self.todo_scopes()
        require(self.assignment(name) is not None and self.todo_access(actor, name, rows, scopes, manage=True), "outside your Todo scope")
        require(expected == self.revision(name), "task revision changed")
        require(rows[name]["state"] in ("queued", "group"), "only unclaimed Todo work can be reordered")
        require(not self.protected_thread(name, rows), "protected research cannot be reordered through Todo")
        table = self.db.execute("SELECT sql FROM sqlite_schema WHERE type='table' AND name='ru_todo_order'").fetchone()
        if table is None and position is None:
            return {"task": name, "revision": expected, "position": None}
        legacy = table is not None and position is not None and position > 512 and "BETWEEN 1 AND 512" in table[0]
        if legacy:
            self.db.execute("ALTER TABLE ru_todo_order RENAME TO ru_todo_order_legacy")
        if table is None or legacy:
            self.db.execute("""CREATE TABLE ru_todo_order(task TEXT PRIMARY KEY REFERENCES ru_assignments(task),
                position INTEGER NOT NULL CHECK(position > 0)) WITHOUT ROWID""")
        if legacy:
            self.db.execute("INSERT INTO ru_todo_order SELECT task,position FROM ru_todo_order_legacy")
            self.db.execute("DROP TABLE ru_todo_order_legacy")
        previous = self.db.execute("SELECT position FROM ru_todo_order WHERE task=?", (name,)).fetchone()
        if position != (previous[0] if previous else None):
            if position is None:
                self.db.execute("DELETE FROM ru_todo_order WHERE task=?", (name,))
            else:
                self.db.execute("INSERT INTO ru_todo_order VALUES(?,?) ON CONFLICT(task) DO UPDATE SET position=excluded.position", (name, position))
            self.store.event(name, "research_task_ordered", {"actor": actor, "revision": expected, "position": position})
        return {"task": name, "revision": expected, "position": position}

    def update_task(self, action, actor, main, args, *, origin=None):
        keys(args, "task expected reason changes" + (" fence" if action == "revise" else " successor science"), action)
        name = ident(args.get("task"))
        assignment = self.assignment(name)
        require(assignment is not None, "only shared research tasks can be revised or reopened")
        rows = self.store.tasks()
        row = rows[name]
        scopes = self.todo_scopes()
        require(actor == assignment["owner"] or self.todo_access(actor, name, rows, scopes, manage=True), "outside your Todo scope")
        creator, original_event = self.creator(name)
        expected = bounded_int(args.get("expected"), 1, 2**31 - 2, "expected task revision")
        require(expected == self.revision(name), "task revision changed")
        reason = text(args.get("reason"), 400, "task change reason")
        changes = args.get("changes", {})
        keys(changes, TODO_FIELDS, "task revision")
        if action == "revise":
            require(changes and row["state"] in ("queued", "claimed", "group"), "revise queued or claimed work; reopen a prior outcome")
            if assignment["owner"] is not None:
                require(assignment["owner"] == actor, "the current owner must release the task before revision")
                self.owned(actor, args)
                latest, error = bindings(self.store, row, rows, self.store.gates(), authorize=False)
                require(not error, error)
                require(json.loads(assignment["bindings"]) == latest, "task dependencies changed since claim")
            else:
                require("fence" not in args, "stale claim; the task is no longer owned")
        else:
            require(row["state"] in ("succeeded", "invalid_evidence", "interrupted") and assignment["owner"] is None,
                    "only completed, invalid or cancelled work can be reopened")

        discovery = Discovery(self.store)
        frozen = (self.db.execute("SELECT id,json_type(body,'$.custodian') AS custodian FROM ru_experiments WHERE task=?",
                                  (name,)).fetchone() if discovery.ready() else None)
        if action == "revise":
            require(frozen is None or changes.keys() <= {"phase"}, "research protocol is frozen; use a fresh preregistered task")
        else:
            require(frozen is not None or not args.keys() & {"successor", "science"}, "only a frozen protocol needs a preregistered successor")
            require(frozen is None or frozen["custodian"] is None, "sealed scientific protocols require a fresh operator enrollment")
            require(not self.protected_thread(name, rows), "protected research requires a fresh operator enrollment")

        old, saved = self.document(row, assignment)
        document = change_document(old, changes)
        self.setup_todo()
        if not saved:
            self.seed_revision(name, old, original_event, creator)
        if frozen is not None and action == "reopen":
            if document["parent"] != old["parent"]:
                self.check_todo_move(actor, name, document["parent"], rows, scopes)
            superseded = self.db.execute("SELECT 1 FROM events WHERE task=? AND name='research_task_reopened' "
                                         "AND json_type(data,'$.successor')='text' LIMIT 1", (name,)).fetchone()
            require(superseded is None, "continue work on the preregistered successor")
            return self.reopen_protocol(name, row, rows, assignment, actor, expected, reason, document, old, frozen, args, origin=origin)

        compiled = self.compile(name, document, evidence_changed="evidence" in changes, row=row)
        if action == "reopen":
            if old["evidence"] and not document["evidence"]:
                require(not self.evidence.task_error(name), "reopening invalid evidence requires a current replacement")
            self.evidence.check(document["evidence"], verify=True)
        require(action == "reopen" or old != document, "task revision changes no fields")
        topology({key: compiled if key == name else value["spec"] for key, value in rows.items()},
                 groups={key for key, value in rows.items() if value["state"] == "group"})
        if document["parent"] != old["parent"]:
            self.check_todo_move(actor, name, document["parent"], rows, scopes)
        identity = self.distinct_work(name, document)
        prior = None
        if action == "reopen":
            prior = self.archive_outcome(name, row, assignment, expected, old["evidence"])
            self.db.execute("DELETE FROM gates WHERE task=?", (name,))
        if "evidence" in changes:
            self.evidence.replace(name, document["evidence"])
        state = "group" if document["group"] else "queued"
        self.db.execute("UPDATE tasks SET spec=?,digest=?,state=?,ready=NULL,started=NULL,stopped=NULL,reason=NULL,"
                        "allocation=NULL,result=NULL WHERE id=?", (json_text(compiled), fingerprint(compiled), state, name))
        self.evidence.inherit_shared(name, compiled["deps"])
        fence = assignment["fence"] + 1
        self.write_assignment("UPDATE ru_assignments SET owner=NULL,fence=?,bindings=NULL,result=NULL,work_json=? WHERE task=?",
                              (fence, json_text(document["work"]) if document["work"] is not None else None, name))
        offered = self.db.execute("SELECT assignee FROM ru_todo_assignees WHERE task=?", (name,)).fetchone()
        self.db.execute("DELETE FROM ru_todo_assignees WHERE task=?", (name,))
        event = self.store.event(name, "research_task_revised" if action == "revise" else "research_task_reopened",
                                 {"actor": actor, "from_revision": expected, "revision": expected + 1, "fence": fence,
                                  "reason": reason, "owner": assignment["owner"], "assignee": offered[0] if offered else None,
                                  "fields": sorted(changes)})
        self.save_revision(name, expected + 1, event, document, identity, prior)
        return {"task": name, "revision": expected + 1, "state": state, "fence": fence}

    def archive_outcome(self, name, row, assignment, revision, evidence):
        return {"revision": revision, "state": row["state"], "reason": row["reason"], "stopped": row["stopped"],
                "completion": row["result"], "finding": assignment["result"], "evidence": evidence,
                "gates": {kind: json.loads(data) for kind, data in self.db.execute("SELECT kind,data FROM gates WHERE task=?", (name,))}}

    def reopen_protocol(self, name, row, rows, assignment, actor, expected, reason, document, old, frozen, args, *, origin=None):
        successor = ident(args.get("successor"))
        science = args.get("science")
        require(isinstance(science, dict) and not science.keys() & {"task", "parent", "evidence", "custodian"},
                "provide a fresh scientific protocol; successor binds task, parent and evidence")
        document["replication"] = successor
        spec = self.compile(successor, document, evidence_changed=True, closed="evidence" not in args.get("changes", {}))
        pending = [dep["task"] for dep in spec["deps"]]
        seen = set()
        while pending:
            dependency = pending.pop()
            require(dependency != name, "successor cannot depend on the superseded outcome")
            if dependency in rows and dependency not in seen:
                seen.add(dependency)
                pending.extend(dep["task"] for dep in rows[dependency]["spec"]["deps"])
        if old["evidence"] and not document["evidence"]:
            require(not self.evidence.task_error(name), "reopening invalid evidence requires a current replacement")
        prior = self.archive_outcome(name, row, assignment, expected, old["evidence"])
        require(document["work"] is not None, "provide the exact work for the successor")
        require(self.store.register(None, [spec]) == [successor], "successor must use a new task ID")
        self.create_task(successor, actor, document, detail={"reopens": name})
        registered = Discovery(self.store).experiment(science | {"task": successor, "parent": frozen["id"]}, origin=origin)
        self.db.execute("UPDATE tasks SET state='invalid_evidence',reason=? WHERE id=?", (f"reopened as {successor}", name))
        fence = assignment["fence"] + 1
        self.write_assignment("UPDATE ru_assignments SET fence=? WHERE task=?", (fence, name))
        self.db.execute("DELETE FROM ru_todo_assignees WHERE task=?", (name,))
        event = self.store.event(name, "research_task_reopened", {"actor": actor, "from_revision": expected,
            "revision": expected + 1, "reason": reason, "fence": fence, "successor": successor, **registered})
        # The predecessor's task, result, and original gates remain available for audit.
        identity = work_identity(old, sorted(old["deps"], key=json_text)) if old["work"] is not None else None
        self.save_revision(name, expected + 1, event, old, identity, prior)
        return {"task": name, "revision": expected + 1, "state": "invalid_evidence", "fence": fence,
                "successor": successor, **registered}

    def assign(self, actor, main, args):
        require(self.db.in_transaction and not self.store.read_only, "Todo changes require the task ledger write transaction")
        keys(args, "task expected fence to", "assign")
        name = ident(args.get("task"))
        expected = bounded_int(args.get("expected"), 1, 2**31 - 1, "expected task revision")
        fence = bounded_int(args.get("fence"), 0, 2**53 - 2, "assignment generation")
        current = self.assignment(name)
        rows, scopes = self.store.tasks(), self.todo_scopes()
        group = name in rows and rows[name]["state"] == "group"
        require(current is not None and self.todo_access(actor, name, rows, scopes, manage=True, inherited=group),
                "outside your Todo scope")
        require(self.revision(name) == expected, "task revision changed")
        require(current["fence"] == fence, "task generation changed")
        require(current["owner"] is None and (group or rows[name]["state"] == "queued"), "only unclaimed Todo work can be assigned")
        require("to" in args, "select a recipient or explicitly clear the assignment")
        recipient = self.assignee(args["to"]) if args["to"] is not None else None
        if group:
            return self.assign_scope(actor, name, rows, scopes, expected, fence, recipient)
        self.setup_todo()
        old = self.db.execute("SELECT assignee FROM ru_todo_assignees WHERE task=?", (name,)).fetchone()
        if (old[0] if old else None) != recipient:
            fence += 1
            self.write_assignment("UPDATE ru_assignments SET fence=? WHERE task=?", (fence, name))
            if recipient is None:
                self.db.execute("DELETE FROM ru_todo_assignees WHERE task=?", (name,))
            else:
                self.db.execute("INSERT INTO ru_todo_assignees VALUES(?,?) ON CONFLICT(task) DO UPDATE SET assignee=excluded.assignee",
                                (name, recipient))
            self.store.event(name, "research_task_assigned", {"actor": actor, "assignee": recipient,
                "previous_assignee": old[0] if old else None, "revision": expected, "fence": fence})
        return {"task": name, "revision": expected, "assignee": recipient, "fence": fence}

    def assign_scope(self, actor, name, rows, scopes, revision, fence, recipient):
        previous = scopes.get(name)
        if recipient != previous:
            descendants = self.todo_descendants(name, rows)
            self.idle_subtree(descendants, rows)
            self.setup_todo()
            if not self.has_table("ru_todo_scopes"):
                for statement in TODO_SCOPE_SCHEMA:
                    self.db.execute(statement)
            revoked_scopes = [task for task in descendants if task in scopes]
            offered = set(row[0] for row in self.db.execute("SELECT task FROM ru_todo_assignees"))
            revoked_offers = [task for task in descendants if task in offered]
            with self.todo_write():
                self.db.executemany("DELETE FROM ru_todo_scopes WHERE task=?", ((task,) for task in revoked_scopes))
                self.db.executemany("DELETE FROM ru_todo_assignees WHERE task=?", ((task,) for task in revoked_offers))
                if recipient is None:
                    self.db.execute("DELETE FROM ru_todo_scopes WHERE task=?", (name,))
                else:
                    self.db.execute("INSERT INTO ru_todo_scopes VALUES(?,?) ON CONFLICT(task) DO UPDATE SET assignee=excluded.assignee",
                                    (name, recipient))
                self.db.executemany("UPDATE ru_assignments SET fence=fence+1 WHERE task=?",
                                    ((task,) for task in (name, *revoked_scopes, *revoked_offers)))
            fence += 1
            self.store.event(name, "research_task_assigned", {"actor": actor, "assignee": recipient, "previous_assignee": previous,
                "revision": revision, "fence": fence, "scope": "subtree", "revoked_scopes": revoked_scopes, "revoked_offers": revoked_offers})
        return {"task": name, "revision": revision, "assignee": recipient, "fence": fence, "scope": "subtree"}

    def assignment(self, name):
        return self.db.execute("SELECT * FROM ru_assignments WHERE task=?", (name,)).fetchone()

    def assignee(self, actor):
        require(isinstance(actor, str) and ACTOR.fullmatch(actor) and self.db.execute(
            "SELECT id FROM ru_participants WHERE id=?", (actor,)).fetchone() is not None, "unknown project Agent")
        return actor

    def owned(self, actor, args):
        name = ident(args.get("task"))
        current = self.assignment(name)
        fence = bounded_int(args.get("fence"), 1, 2**53 - 1, "claim generation")
        require(current is not None and current["owner"] == actor and current["fence"] == fence,
                "stale claim, task or owner")
        return current

    def inputs(self, name, *, verify, rows=None):
        if rows is None:
            rows = self.store.tasks()
        row = rows.get(name)
        require(row and row["spec"]["kind"] == COLLAB_KIND, "unknown research task")
        value, error = bindings(self.store, row, rows, self.store.gates(), verify=verify)
        error = error or (input_error(self.store.project, row["spec"]) if verify else None)
        require(not error, error)
        return row, value

    def claim(self, actor, args):
        keys(args, "task expected", "claim")
        name = ident(args.get("task"))
        current = self.assignment(name)
        require(current is not None, "task was not defined for collaboration")
        if "expected" in args:
            expected = bounded_int(args["expected"], 1, 2**31 - 1, "expected task revision")
            require(self.revision(name) == expected, "task revision changed")
        offer = (self.db.execute("SELECT assignee FROM ru_todo_assignees WHERE task=?", (name,)).fetchone()
                 if self.has_table("ru_todo_assignees") else None)
        require(offer is None or offer[0] == actor, "task was assigned to another Agent")
        if current["owner"] == actor:
            _, latest = self.inputs(name, verify=True)
            require(json.loads(current["bindings"]) == latest, "task dependencies changed since claim")
            return {"task": name, "fence": current["fence"]}
        require(current["owner"] is None, "task is already claimed")
        rows = self.store.tasks()
        require(offer is not None or self.todo_access(actor, name, rows, self.todo_scopes()), "outside your Todo scope")
        from research_goals import Goals
        hold = Goals(self.store).task_hold(name)
        require(hold is None, hold)
        require(self.db.execute("SELECT 1 FROM ru_assignments WHERE owner=?", (actor,)).fetchone() is None,
                "release or finish your existing task first")
        slots = self.agent_limit()
        if slots is not None:
            require(self.store.agent_slots_in_use() < slots, "all project Agent claims are reserved")
        row, value = self.inputs(name, verify=True, rows=rows)
        require(row["state"] == "queued", "task is no longer queued")
        allocation = {"resources": {"agent": 1} if slots is not None else {}, "gpus": {}}
        discovery = Discovery(self.store)
        if discovery.ready():
            protocol, blocker = discovery.admission(row, allocation=allocation)
            require(not blocker, blocker)
            if protocol:
                allocation["science_protocol"] = protocol
        self.db.execute("UPDATE tasks SET state='claimed',started=?,reason=NULL,allocation=? WHERE id=?",
                        (wall(), json_text(allocation), name))
        fence = current["fence"] + 1
        self.write_assignment("UPDATE ru_assignments SET owner=?,fence=?,bindings=? WHERE task=?", (actor, fence, json_text(value), name))
        self.store.event(name, "research_task_claimed", {"actor": actor, "fence": fence})
        return {"task": name, "fence": fence}

    def transition(self, action, actor, main, args):
        keys(args, "task fence" + {"transfer": " to", "finish": " result", "cancel": " reason"}.get(action, ""), action)
        if action in ("cancel", "release"):
            name = ident(args.get("task"))
            current = self.assignment(name)
            fence = bounded_int(args.get("fence"), 0, 2**53 - 1, "claim generation")
            require(current is not None and current["fence"] == fence, "task generation changed")
            if current["owner"] != actor:
                rows, scopes = self.store.tasks(), self.todo_scopes()
                require(self.todo_access(actor, name, rows, scopes, manage=True), "outside your Todo scope")
                require(current["owner"] is None or self.todo_authority(name, rows, scopes)[0] is None,
                        "only the current owner may release or cancel active work in a managed Todo subtree")
        else:
            current = self.owned(actor, args)
            name = current["task"]
        owner, result = None, None
        reason, completion, stopped = None, None, None
        fence = current["fence"] + 1
        state = "queued"
        row_state = self.db.execute("SELECT state FROM tasks WHERE id=?", (name,)).fetchone()[0]
        require(row_state == "claimed" or action == "cancel" and row_state == "queued", "task is not active")
        if action == "transfer":
            require(not self.todo_authority(name, self.store.tasks(), self.todo_scopes())[0],
                    "park the active task before assigning it to another Agent inside a managed Todo subtree")
            owner = self.assignee(args.get("to"))
            require(owner != actor and self.db.execute("SELECT 1 FROM ru_assignments WHERE owner=?", (owner,)).fetchone() is None,
                    "recipient already has a claim")
            row, latest = self.inputs(name, verify=True)
            require(json.loads(current["bindings"]) == latest, "task dependencies changed")
            state = "claimed"
        elif action == "finish":
            result = text(args.get("result"), 6000, "task deliverable")
            row, latest = self.inputs(name, verify=True)
            require(json.loads(current["bindings"]) == latest, "task dependencies changed since claim")
            completion = {"exit_code": None, "bindings": latest, "artifacts": artifact_inventory(self.store.project, row["spec"]),
                          "receipt": receipt_seal(self.store.project, row["spec"]), "actor": actor, "fence": current["fence"],
                          "deliverable_sha256": fingerprint(result), "evidence": self.evidence.required(name),
                          "task_revision": self.revision(name)}
            state, stopped = "succeeded", wall()
        elif action == "cancel":
            reason = text(args.get("reason"), 200, "cancellation reason")
            state, stopped = "interrupted", wall()
        elif action == "release" and (reason := self.evidence.task_error(name)):
            state, stopped = "invalid_evidence", wall()
        self.db.execute("UPDATE tasks SET state=?,started=CASE WHEN ?='queued' THEN NULL ELSE started END,"
                        "allocation=CASE WHEN ?='claimed' THEN allocation ELSE NULL END,stopped=?,reason=?,result=? WHERE id=?",
                        (state, state, state, stopped, reason, json_text(completion) if completion else None, name))
        self.write_assignment("UPDATE ru_assignments SET owner=?,fence=?,result=? WHERE task=?", (owner, fence, result, name))
        if action == "cancel" and self.has_table("ru_todo_assignees"):
            self.db.execute("DELETE FROM ru_todo_assignees WHERE task=?", (name,))
        event = self.store.event(name, f"research_task_{action}", {"actor": actor, "owner": owner,
            "previous_owner": current["owner"], "fence": fence, "state": state, "reason": reason})
        if action in ("transfer", "finish", "cancel"):
            record_notice(self.store, event)
        return {"task": name, "state": state, "fence": fence}

    def send(self, actor, main, args):
        keys(args, "to task text key priority replyTo topic visibility evidence science", "project message")
        mail = Mail(self.store)
        refs = message_refs(args)
        recipient = args.get("to")
        task = ident(args["task"]) if args.get("task") is not None else None
        parent = args.get("replyTo")
        reply = None
        if parent is not None:
            parent = bounded_int(parent, 1, 2**53 - 1, "message ID")
            reply = mail.reply_scope(actor, parent, task)
        request = ident(args.get("key"))
        body = text(args.get("text"), 2000, "message")
        priority = bounded_int(args.get("priority", 0), 0, 2, "priority")
        topic, visibility = args.get("topic"), args.get("visibility", "private")
        require(topic is None or topic in MAIL_TOPICS, "unknown project message topic")
        require(visibility in ("private", "operator"), "unknown project message visibility")
        has_meta = self.has_table("ru_message_meta")
        previous = self.db.execute("SELECT * FROM ru_messages WHERE sender=? AND request=?", (actor, request)).fetchone()
        if previous:
            require((task, body, priority, recipient, parent) == tuple(previous[k] for k in ("task", "body", "priority", "scope", "reply_to")),
                    "message key already binds different content")
            metadata = self.db.execute("SELECT topic,visibility FROM ru_message_meta WHERE message=?",
                                       (previous["id"],)).fetchone() if has_meta else None
            require((topic, visibility) == (tuple(metadata) if metadata else (None, "private")) and refs == mail.refs(previous["id"]),
                    "message key already binds different content")
            return {"message": previous["id"], "duplicate": True, "recipients": []}
        if task is not None:
            require(self.db.execute("SELECT 1 FROM tasks WHERE id=?", (task,)).fetchone(), "unknown task thread")
        mail.validate_refs(task, refs)
        if recipient == "project":
            require(main and task is not None and priority < 2, "project announcements require the lead and a task at normal priority")
            recipients = [row[0] for row in self.db.execute("SELECT id FROM ru_participants WHERE id<>? ORDER BY rowid LIMIT 65", (actor,))]
        elif recipient == "team":
            require(task is not None and priority < 2, "team messages require a task at normal priority")
            recipients = [row[0] for row in self.db.execute("SELECT p.id FROM ru_participants p, ru_participants s "
                         "WHERE s.id=? AND p.id<>s.id AND p.root=s.root ORDER BY p.rowid LIMIT 65", (actor,))]
        elif recipient == "subscribers":
            require(task is not None and priority < 2, "subscriptions require a task at normal priority")
            recipients = [row[0] for row in self.db.execute("SELECT actor FROM ru_subscriptions WHERE task=? AND actor<>? "
                         "ORDER BY actor LIMIT 65", (task, actor))]
        else:
            recipients = [self.assignee(recipient)]
        require(len(recipients) <= 64, "choose a direct recipient for a larger group")
        require(recipients and actor not in recipients, "no distinct recipient")
        mail.validate_reply(reply, recipients, visibility)
        target = None
        if priority == 2 or visibility == "operator":
            require(recipient not in ("project", "team", "subscribers"), "operator visibility requires a direct same-root recipient")
            target = self.db.execute("SELECT p.native,p.session FROM ru_participants p, ru_participants s "
                                     "WHERE p.id=? AND s.id=? AND p.root=s.root", (recipients[0], actor)).fetchone()
        if visibility == "operator":
            require(target is not None, "operator visibility requires a direct same-root recipient")
        message = self.db.execute("INSERT INTO ru_messages(sender,request,task,body,priority,scope,reply_to) VALUES(?,?,?,?,?,?,?)",
                                  (actor, request, task, body, priority, recipient, parent)).lastrowid
        self.db.executemany("INSERT INTO ru_delivery(message,recipient) VALUES(?,?)", ((message, r) for r in recipients))
        event = self.store.event(task, "message_committed", {"actor": actor, "message": message, "priority": priority, "recipient_count": len(recipients)})
        if not has_meta:
            self.db.execute(MAIL_SCHEMA)
        self.db.execute("INSERT INTO ru_message_meta SELECT ?,?,?,at FROM events WHERE seq=?", (message, topic, visibility, event))
        self.db.execute(MESSAGE_EVENT_INDEX)
        mail.save_refs(message, refs)
        result = {"message": message, "duplicate": False, "recipients": recipients}
        if priority == 2 and target is not None and parent is None:
            result["live_target"] = dict(target)
        return result

    def execute(self, actor, main, action, args, *, origin=None):
        if action == "define":
            return self.defined(actor, args)
        require(isinstance(args, dict), "project tool arguments must be an object")
        if action == "join":
            keys(args, "", action)
            return self.board(actor)
        if action == "board":
            if args.get("scope") == "ids":
                return self.board_index(args)
            keys(args, "task revision before", action)
            task = ident(args["task"]) if "task" in args else None
            require(task is not None or not args, "select a task to read revision history")
            revision = bounded_int(args["revision"], 1, 2**31 - 1, "task revision") if "revision" in args else None
            before = bounded_int(args.get("before", 2**53 - 1), 1, 2**53 - 1, "audit sequence")
            return self.board(actor, task, revision=revision, before=before)
        if action == "todo_create":
            return self.todo_create(actor, *todo_create_args(args))
        if action == "todo_order":
            return self.todo_order(actor, args)
        if action in ("revise", "reopen"):
            return self.update_task(action, actor, main, args, origin=origin)
        if action == "assign":
            return self.assign(actor, main, args)
        if action == "claim":
            return self.claim(actor, args)
        if action == "claim_with_evidence":
            keys(args, "task bytes expected", action)
            capacity = bounded_int(args.get("bytes", 0), 0, 65024, "evidence headroom")
            result = self.claim(actor, {key: args[key] for key in ("task", "expected") if key in args})
            if capacity == 0:
                return {**result, "carry": {"status": "unverified_or_insufficient_headroom"}}
            try:
                packet = self.evidence.packet({"task": result["task"], "bytes": capacity})
            except TaskError as error:
                return {**result, "carry": {"status": "unavailable", "reason": str(error)}}
            return {**result, "carry": packet}
        if action in ("finish", "release", "cancel", "transfer"):
            return self.transition(action, actor, main, args)
        if action == "park":
            claim = self.owned(actor, args)
            checkpoint = self.evidence.save_checkpoint(claim, actor, args, task_revision=self.revision(claim["task"]))
            released = self.transition("release", actor, main, {"task": claim["task"], "fence": claim["fence"]})
            self.store.event(claim["task"], "research_task_parked", {"actor": actor, "fence": released["fence"],
                                                                  "revision": checkpoint["revision"]})
            return {**released, "checkpoint": checkpoint}
        if action == "send":
            return self.send(actor, main, args)
        if action in ("subscribe", "unsubscribe"):
            return self.subscribe(actor, action, args)
        if action == "inbox":
            return Mail(self.store).inbox(actor, args)
        if action == "inbox_tip":
            keys(args, "includeSubscriptions", action)
            include_subscriptions = args.get("includeSubscriptions", False)
            require(type(include_subscriptions) is bool, "includeSubscriptions must be a boolean")
            return Mail(self.store).tip(actor, include_subscriptions=include_subscriptions)
        if action == "mail_wait":
            return Mail(self.store).wait(actor, args)
        if action == "ack":
            return Mail(self.store).ack(actor, args)
        if action == "deliverable":
            keys(args, "task", action)
            name = ident(args.get("task"))
            row, latest = self.inputs(name, verify=True)
            item = self.assignment(name)
            require(item is not None and row["state"] == "succeeded" and row["result"]["bindings"] == latest and
                    fingerprint(item["result"]) == row["result"]["deliverable_sha256"], "no current deliverable")
            accepted = gate_reason(self.store.project, row, {"task": name, "require": "acceptance"}, self.store.gates(), verify=True)
            return {"result": item["result"], "independently_accepted": accepted is None}
        if action == "checkpoint":
            claim = self.owned(actor, args)
            return self.evidence.save_checkpoint(claim, actor, args, task_revision=self.revision(claim["task"]))
        if action in ("restore", "restore_with_evidence"):
            carry_requested = action == "restore_with_evidence"
            keys(args, "task bytes" if carry_requested else "task", action)
            capacity = bounded_int(args.get("bytes", 0), 0, 65024, "evidence headroom")
            task = ident(args.get("task"))
            checkpoint = self.evidence.restore({"task": task}, actor, task_revision=self.revision(task))
            if "status" not in checkpoint and checkpoint["evidence"] != self.evidence.required(task):
                checkpoint = {"task": task, "revision": checkpoint["revision"], "status": "checkpoint_evidence_changed"}
            self.inputs(task, verify=True)
            if not carry_requested:
                return checkpoint
            try:
                carry = (self.evidence.packet({"task": task, "bytes": capacity}) if capacity else
                         {"status": "unverified_or_insufficient_headroom"})
            except TaskError as error:
                carry = {"status": "unavailable", "reason": str(error)}
            return {**checkpoint, "carry": carry}
        if action == "offload_ready":
            keys(args, "task fence revision", action)
            claim = self.owned(actor, args)
            require(self.db.execute("SELECT 1 FROM tasks WHERE id<>? AND state IN ('running','external','claimed') LIMIT 1",
                                    (claim["task"],)).fetchone() is None, "pending project work blocks packet offload")
            _, latest = self.inputs(claim["task"], verify=True)
            require(json.loads(claim["bindings"]) == latest, "task dependencies changed since claim")
            checkpoint = self.evidence.restore({"task": claim["task"]}, actor, task_revision=self.revision(claim["task"]))
            require(checkpoint.get("fence") == claim["fence"] and checkpoint["action"] == "offload" and
                    checkpoint["evidence"] == self.evidence.required(claim["task"]), "current offload checkpoint required")
            if "revision" in args:
                revision = bounded_int(args["revision"], 1, 2**31 - 1, "checkpoint revision")
                require(checkpoint["revision"] == revision, "offload checkpoint revision changed")
            return checkpoint
        if action == "packet":
            return self.evidence.packet(args)
        if action == "knowledge":
            return self.evidence.search(args)
        if action == "knowledge_link":
            from research_knowledge import Knowledge
            return Knowledge(self.store).link(args)
        if action == "science_question":
            return Discovery(self.store).question(args, origin=origin)
        if action == "science_experiment":
            return Discovery(self.store).experiment(args, origin=origin)
        if action == "discovery":
            return Discovery(self.store).status(args, public_only=True)
        if action == "harness_enroll":
            require(main, "only a project lead enrolls executable development contrasts")
            return Trials(self.store).admit(args)
        if action == "harness_stage":
            return Trials(self.store).stage(args)
        if action == "harness_transfer":
            return Trials(self.store).transfer(args)
        if action == "harness_inspect":
            keys(args, "episode", action)
            return Trials(self.store).inspect(args.get("episode"))
        raise TaskError("unknown project operation")
