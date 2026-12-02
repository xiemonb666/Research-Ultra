"""Native session launch receipts and bounded receiver continuations."""

import importlib.util
import json
import os
from hashlib import sha256
from decimal import Decimal, InvalidOperation
from pathlib import Path
from queue import Empty, Queue
import re
import sqlite3
import subprocess
import sys
from threading import Thread
import time
from uuid import uuid4

from research_project import Project
from task_protocol import STATE_DIR, Store, TaskError, bounded_int, clean_label, fingerprint, json_text, keys, require

TURN_RESERVATION = 60
SESSION_STARTUP_SECONDS = 12
SESSION_OPERATIONS = {"start_session": "session_start", "resume_session": "session_resume"}
SESSION_ID = re.compile(r"[\w-]{1,80}\Z", re.ASCII)
SESSION_RESULT_PREFIX = "RU_SESSION_RESULT "
RESULT_PREFIX = "RU_CONTINUATION_RESULT "
TOKEN = re.compile(r"[a-f0-9]{32}\Z")
SCHEMA = (
    """CREATE TABLE IF NOT EXISTS receiver_policy(
        actor TEXT PRIMARY KEY REFERENCES actors(id), enabled INTEGER NOT NULL DEFAULT 0,
        floor INTEGER NOT NULL DEFAULT 0, runtime TEXT, source TEXT) WITHOUT ROWID""",
    """CREATE TABLE IF NOT EXISTS receiver_runs(
        id TEXT PRIMARY KEY, actor TEXT NOT NULL REFERENCES actors(id), request INTEGER NOT NULL REFERENCES requests(id),
        revision INTEGER NOT NULL, mode TEXT NOT NULL, step TEXT NOT NULL, binding TEXT NOT NULL,
        state TEXT NOT NULL, reason TEXT, created REAL NOT NULL, deadline REAL NOT NULL, max_cost TEXT,
        reply INTEGER REFERENCES messages(id)) WITHOUT ROWID""",
    """CREATE UNIQUE INDEX IF NOT EXISTS receiver_step_winner ON receiver_runs(actor,step)
        WHERE state IN ('reserved','admitted','completed','unconfirmed')""",
    """CREATE INDEX IF NOT EXISTS receiver_recent ON receiver_runs(actor,created DESC)""",
)
SESSION_SCHEMA = (
    """CREATE TABLE IF NOT EXISTS session_grants(
        source TEXT NOT NULL REFERENCES projects(id), target TEXT NOT NULL REFERENCES projects(id),
        scope TEXT NOT NULL, epoch INTEGER NOT NULL REFERENCES events(seq),
        PRIMARY KEY(source,target,scope)) WITHOUT ROWID""",
    """CREATE TABLE IF NOT EXISTS session_launches(
        id INTEGER PRIMARY KEY REFERENCES events(seq), sender TEXT NOT NULL REFERENCES actors(id),
        target TEXT NOT NULL REFERENCES projects(id), checkout TEXT NOT NULL, operation TEXT NOT NULL,
        requested TEXT, branch TEXT, delegation TEXT, state TEXT NOT NULL DEFAULT 'pending',
        token TEXT UNIQUE, deadline REAL, epoch INTEGER REFERENCES events(seq), reason TEXT,
        expected_journal TEXT, expected_stamp TEXT, native TEXT, leaf TEXT, journal TEXT,
        delivery INTEGER REFERENCES requests(id), context TEXT)""",
    "CREATE INDEX IF NOT EXISTS session_launch_target ON session_launches(target,operation,requested,state)",
)


class SessionLaunches:
    def __init__(self, network):
        self.network = network
        self.db = network.db

    def available(self):
        return self.db.execute("SELECT 1 FROM sqlite_schema WHERE name='session_launches' AND type='table'").fetchone() is not None

    def ensure(self):
        if not self.available():
            for statement in SESSION_SCHEMA:
                self.db.execute(statement)

    def operator_grant(self, source, scope, *, revoke):
        require(scope in SESSION_OPERATIONS.values(), "choose session_start or session_resume")
        with self.network.transaction(write=True):
            self.network.enrolled()
            source = self.network.project_key(source)
            target = self.network.project_id
            require(source != target and self.db.execute("SELECT 1 FROM projects WHERE id=?", (source,)).fetchone(),
                    "choose an exact registered source project from the target checkout")
            self.ensure()
            if revoke:
                changed = self.db.execute("DELETE FROM session_grants WHERE source=? AND target=? AND scope=?",
                                          (source, target, scope)).rowcount
                epoch = self.network.event("session_grant_revoked", None, data={"source": source, "target": target, "scope": scope}) if changed else None
            else:
                epoch = self.epoch(source, target, scope)
                if epoch is None:
                    epoch = self.network.event("session_grant_approved", None, data={"source": source, "target": target, "scope": scope})
                    self.db.execute("INSERT INTO session_grants VALUES(?,?,?,?)", (source, target, scope, epoch))
        return {"source": source, "target": target, "scope": scope, "state": "revoked" if revoke else "approved", "decision": epoch}

    def epoch(self, source, target, scope):
        row = self.db.execute("SELECT epoch FROM session_grants WHERE source=? AND target=? AND scope=?",
                              (source, target, scope)).fetchone()
        return row[0] if row else None

    def grants(self, project):
        if not self.available():
            return []
        return [dict(row) for row in self.db.execute("SELECT * FROM session_grants WHERE source=? OR target=? ORDER BY source,target,scope",
                                                     (project, project))]

    def checkout(self, target, expected):
        row = self.db.execute("SELECT path FROM projects WHERE id=?", (target,)).fetchone()
        require(row is not None and row[0] == expected and not (self.network.has_rebinds() and self.db.execute(
            "SELECT 1 FROM checkout_rebinds WHERE project=? AND done=0", (target,)).fetchone()), "target checkout binding changed")
        path = Path(expected)
        require(path.is_absolute() and path.is_dir() and os.path.normcase(str(path.resolve(strict=True))) == expected,
                "registered target checkout is unavailable or redirected")
        if (path / STATE_DIR / "state.sqlite").exists():
            with Store(path, read_only=True):
                pass  # Opening the ledger checks its existing checkout binding.
        return path

    def row(self, receipt):
        row = self.db.execute("SELECT * FROM session_launches WHERE id=?", (receipt,)).fetchone() if self.available() else None
        require(row is not None, "session launch receipt unavailable")
        return row

    def authorized(self, row):
        source = self.network.actor(row["sender"])["project"]
        return row["epoch"] is not None and self.epoch(source, row["target"], SESSION_OPERATIONS[row["operation"]]) == row["epoch"]

    def visible(self, row, actor):
        return row["sender"] == actor["id"] or row["target"] == actor["project"] and actor["role"] == "main"

    def may_open(self, row, actor):
        return row["state"] == "ready" and self.visible(row, actor) and (
            row["target"] == actor["project"] or self.authorized(row))

    def view(self, row):
        state, reason = row["state"], row["reason"]
        source = self.network.actor(row["sender"])["project"]
        scope = SESSION_OPERATIONS[row["operation"]]
        needs_approval = state == "pending" and self.epoch(source, row["target"], scope) is None
        if needs_approval:
            reason = "target approval required"
        elif state == "pending" and reason:
            state = reason
        elif state == "dispatching" and row["deadline"] < time.time():
            state, reason = "unconfirmed", "native readiness could not be verified"
        result = {"receipt": row["id"], "operation": row["operation"], "project": row["target"], "state": state}
        result.update(target_project=self.network.project_name(row["target"]),
                      source_project=self.network.project_name(source))
        if reason:
            result["reason"] = reason
        if needs_approval:
            result["scope"] = scope
        if row["requested"] is not None:
            result.update(session=row["requested"], branch=row["branch"])
        if state == "unconfirmed" and row["native"] is not None:
            result.update(session=row["native"], branch=row["leaf"])
        if row["state"] == "ready":
            result.update(session=row["native"], branch=row["leaf"], checkout=row["checkout"],
                          actor=fingerprint([row["target"], row["native"]])[:32], context=json.loads(row["context"]))
        if row["delegation"] is not None:
            result.update(delegation=row["delivery"], delegation_state="sent" if row["delivery"] is not None else "pending")
        return result

    def status(self, actor, data):
        keys(data, "receipt", "session launch status")
        row = self.row(bounded_int(data.get("receipt"), 1, 2**53 - 1, "session launch receipt"))
        require(self.visible(row, actor), "session launch receipt unavailable")
        return self.view(row)

    def panel(self, *, actor=None, project=None):
        if not self.available():
            return []
        viewer = self.network.actor(actor) if actor is not None else None
        result = []
        for row in self.db.execute("SELECT * FROM session_launches WHERE sender=? OR target=? ORDER BY id DESC LIMIT 64",
                                   (actor, project)):
            view = self.view(row)
            if viewer and self.may_open(row, viewer):
                view["openable"] = True
            if row["sender"] == actor and row["delegation"] is not None:
                source = json.loads(row["delegation"])["subtree"]
                view["source_subtree"] = {key: source[key] for key in ("task", "revision")}
            result.append(view)
        return result

    def launch(self, actor, operation, data, origin):
        starting = operation == "start_session"
        keys(data, "project key delegation" if starting else "project session branch key", operation)
        require(actor["role"] == "main" and actor["native"] == origin["native"], "session launches require the current main actor")
        project = data.get("project")
        require(isinstance(project, str) and bool(project.strip()) and len(project) <= 120 and project.isprintable(), "choose an exact registered project")
        requested, branch = data.get("session"), data.get("branch")
        if not starting:
            require(isinstance(requested, str) and SESSION_ID.fullmatch(requested), "choose the exact native session ID")
            require("branch" in data and (branch is None or isinstance(branch, str) and SESSION_ID.fullmatch(branch)),
                    "choose the exact native branch leaf (null for an empty branch)")
        scope = SESSION_OPERATIONS[operation]
        with self.network.transaction(write=True):
            self.ensure()
            # Keep exact retries usable even after a display name changes, without ever rebinding an old key.
            key, digest, prior = self.network.prior_intent(actor["id"], "session_launch", {"operation": operation, **data})
            if prior is None:
                target, problem = self.network.session_project(project)
                if problem:
                    return {"state": problem, "project": project}
                require(target["id"] != actor["project"], "cross-project launch requires a different registered project")
                delegation = self.network.launch_delegation(actor, data["delegation"], origin) if "delegation" in data else None
                prior = self.network.event("session_launch_requested", actor["id"], data={"target": target["id"], "operation": operation})
                self.db.execute("""INSERT INTO session_launches(id,sender,target,checkout,operation,requested,branch,delegation)
                    VALUES(?,?,?,?,?,?,?,?)""", (prior, actor["id"], target["id"], target["path"], operation, requested, branch,
                                                 json_text(delegation) if delegation is not None else None))
                self.network.note_intent(actor["id"], "session_launch", key, digest, prior)
            row = self.row(prior)
            if row["state"] == "ready":
                return self.deliver(actor, row, origin)
            if row["state"] != "pending":
                return self.view(row)
            epoch = self.epoch(actor["project"], row["target"], scope)
            if epoch is None:
                return self.view(row)
        checkout = self.checkout(row["target"], row["checkout"])
        journal = stamp = None
        argv, env, profile = launch_environment(self.network, cwd=checkout)
        bucket = profile / "sessions" / f"ru-{fingerprint(row['target'])[:32]}"
        require(not starting or bucket == bucket.resolve() and not bucket.is_junction(), "native target session directory is redirected")
        if not starting:
            peer = self.db.execute("SELECT id FROM actors WHERE project=? AND session=? AND role='main'",
                                   (row["target"], requested)).fetchone()
            if peer is None:
                return self.view(row) | {"state": "session_unavailable"}
            leases = lease_report(requested, argv, env)
            if leases["held"]:
                return self.view(row) | {"state": "already_attached"}
            require(not leases["unknown"], "native journal ownership could not be verified")
            paths = list((profile / "sessions").glob(f"*/*_{requested}.jsonl"))
            require(len(paths) == 1, "exact native journal is missing or ambiguous in the private profile")
            journal = private_journal(profile, paths[0])
            stamp = journal_stamp({"journal": str(journal), "leaf": branch}, {"session": requested}, checkout, exact=True)
        with self.network.transaction(write=True):
            row = self.row(prior)
            if row["state"] != "pending":
                return self.view(row)
            self.checkout(row["target"], row["checkout"])
            require(self.epoch(actor["project"], row["target"], scope) == epoch, "session launch approval changed before dispatch")
            # An uncertain earlier attempt cannot be bypassed by changing the key or the requested branch.
            blocked = self.db.execute("""SELECT id FROM session_launches WHERE target=? AND operation=?
                AND state IN ('dispatching','unconfirmed') AND (requested=? OR requested IS NULL AND sender=?) LIMIT 1""",
                                      (row["target"], operation, requested, actor["id"])).fetchone()
            if blocked:
                return self.view(row) | {"state": "unconfirmed", "blocking_receipt": blocked["id"]}
            capability = uuid4().hex
            self.db.execute("""UPDATE session_launches SET state='dispatching',reason=NULL,token=?,deadline=?,epoch=?,expected_journal=?,expected_stamp=?
                WHERE id=?""", (capability, time.time() + SESSION_STARTUP_SECONDS, epoch, str(journal) if journal else None,
                                 json_text(stamp) if stamp else None, prior))
        entry = Path(__file__).with_name("research_network_runtime.ts")
        env.update(OMP_RU_SESSION_TOKEN=capability, OMP_RU_PROJECT_ROOT=str(checkout), OMP_RU_PROJECT_CWD=str(checkout),
                   OMP_RU_TASK_PYTHON=sys.executable, OMP_RU_TASK_DRIVER=str(Path(__file__).with_name("tasks.py")),
                   OMP_RU_NETWORK_DB=str(self.network.path))
        command = [*argv, "--mode=rpc", "--no-ui", "--no-extensions", "--no-title", "--offline", "--no-lsp",
                   "--no-skills", "--no-rules", "--no-context-files", "--no-judge", "--no-spotlight", "--trusted-extension", str(entry)]
        command.extend(("--session-dir", str(bucket)) if starting else ("--resume", str(journal)))
        reason = "native readiness could not be verified"
        try:
            _code, frame = bounded_worker(command, checkout, env, SESSION_STARTUP_SECONDS, prefix=SESSION_RESULT_PREFIX)
            stage = frame.get("stage")
            if stage in ("session_start", "reservation", "identity", "lease", "persistence", "receipt"):
                reason = f"native readiness could not be verified at {stage}"
        except (OSError, ValueError, subprocess.SubprocessError):
            pass  # The native callback may already have committed readiness when the parent loses stdout.
        with self.network.transaction(write=True):
            row = self.row(prior)
            if row["state"] == "ready":
                return self.deliver(actor, row, origin)
            if row["state"] == "dispatching":
                self.db.execute("UPDATE session_launches SET state='unconfirmed',reason=? WHERE id=?",
                                (reason, prior))
            return self.view(self.row(prior))

    def deliver(self, actor, row, origin):
        if row["delegation"] is None or row["delivery"] is not None:
            return self.view(row)
        if not self.authorized(row):
            return self.view(row) | {"delegation_reason": "session launch approval changed"}
        envelope = json.loads(row["delegation"])
        try:
            self.checkout(row["target"], row["checkout"])
            current = self.network.launch_delegation(actor, envelope["input"], origin, legacy="resources" not in envelope["subtree"])
            require(current == envelope, "source Todo subtree or acceptance changed")
            peer = fingerprint([row["target"], row["native"]])[:32]
            delivery = self.network.request(actor, {**envelope["request"], "to": peer, "key": f"session-launch:{row['id']}"},
                                            subtree=envelope["subtree"])["request"]
        except TaskError as error:
            return self.view(row) | {"delegation_reason": str(error)}
        self.db.execute("UPDATE session_launches SET delivery=? WHERE id=?", (delivery, row["id"]))
        return self.view(self.row(row["id"]))

    def exact_source(self, row, session, source, profile, *, claimed=False):
        require(source["journal"] and source["model"], "native persistent session or configured model unavailable")
        journal = private_journal(profile, Path(source["journal"]))
        if row["requested"] is not None:
            require(session == row["requested"] and os.path.normcase(str(journal)) == os.path.normcase(row["expected_journal"]) and
                    source["leaf"] == row["branch"], "native resume changed its exact journal or branch")
        else:
            require(journal.parent == profile / "sessions" / f"ru-{fingerprint(row['target'])[:32]}",
                    "native start opened a different session directory")
        if claimed and row["journal"] is not None:
            require(journal == Path(row["journal"]) and source["leaf"] == row["leaf"], "native readiness changed the claimed journal or branch")
        return journal

    def commit_ready(self, row, name, fields, source, checkout, *, recovered=False):
        active_tasks = 0
        if (checkout / STATE_DIR / "state.sqlite").is_file():
            with Store(checkout, read_only=True) as store:
                active_tasks = store.db.execute("SELECT count(*) FROM tasks WHERE state IN ('claimed','running','external','uncertain')").fetchone()[0]
        unread = self.db.execute("""SELECT count(*) FROM requests r JOIN deliveries d ON d.event=r.id AND d.actor=r.recipient
            WHERE r.recipient=? AND d.ack IS NULL AND r.state IN ('offered','accepted','partial','in_progress')""", (name,)).fetchone()[0]
        self.db.execute("""INSERT INTO actors(id,project,session,root,native,parent,role,depth,status,seen,model,effort)
            VALUES(?,?,?,?,?,?,?,?,'paused',?,?,?) ON CONFLICT(id) DO UPDATE SET native=excluded.native,status=excluded.status,
            seen=excluded.seen,model=excluded.model,effort=excluded.effort""",
                        (name, row["target"], *fields, time.time(), source["model"], source["effort"]))
        self.db.execute("UPDATE session_launches SET state='ready',token=NULL,reason=NULL,leaf=?,journal=?,context=? WHERE id=?",
                        (source["leaf"], source["journal"], json_text({"active_tasks": active_tasks, "unread_delegations": unread}), row["id"]))
        self.network.event("session_launch_ready", name, row["id"], {"verified_by": "operator"} if recovered else None, (row["sender"],))
        return self.view(self.row(row["id"]))

    def recover(self, receipt):
        """Settle the original claim under explicit target-operator review, without starting OMP."""
        receipt = bounded_int(receipt, 1, 2**53 - 1, "session launch receipt")
        with self.network.transaction():
            self.network.enrolled()
            row = self.row(receipt)
            require(row["target"] == self.network.project_id, "verify the launch from its target checkout")
            if row["state"] == "ready":
                return self.view(row)
            require(row["state"] == "unconfirmed" or row["state"] == "dispatching" and row["deadline"] < time.time(),
                    "session launch is not awaiting verification")
            require(self.authorized(row), "original session launch approval is no longer current")
            require(row["native"] and row["journal"] and row["context"], "the original native journal claim could not be verified")
            claim = json.loads(row["context"])
            source = native_source({"journal": row["journal"], "leaf": row["leaf"], "model": claim.get("model"), "effort": claim.get("effort")})
            identity = {"session": row["native"], "root": row["native"], "native": claim.get("native"), "role": "main", "depth": 0}
        checkout = self.checkout(row["target"], row["checkout"])
        argv, env, profile = launch_environment(self.network, cwd=checkout)
        self.exact_source(row, row["native"], source, profile, claimed=True)
        require_unheld(identity, argv, env)
        stamp = journal_stamp(source, identity, checkout, exact=True)
        with self.network.transaction(write=True):
            current = self.row(receipt)
            if current["state"] == "ready":
                return self.view(current)
            require(dict(current) == dict(row) and self.authorized(current), "session launch or approval changed before verification")
            self.checkout(row["target"], row["checkout"])
            require_unheld(identity, argv, env)
            require(journal_stamp(source, identity, checkout, exact=True) == stamp, "original native journal changed during verification")
            name, fields = self.network.identity(identity)
            if row["requested"] is None:
                require(not self.db.execute("SELECT 1 FROM actors WHERE id=?", (name,)).fetchone(), "the native start now has another owner record")
            return self.commit_ready(row, name, fields, source, checkout, recovered=True)

    def open_selection(self, data):
        row = self.row(bounded_int(data.get("receipt"), 1, 2**53 - 1, "session launch receipt"))
        require(row["state"] == "ready" and (data.get("project"), data.get("session"), data.get("branch")) ==
                (row["target"], row["native"], row["leaf"]) and "branch" in data, "select the exact current ready session receipt")
        return row

    def open_window(self, origin, data):
        keys(data, "receipt project session branch", "ready session selection")
        with self.network.transaction():
            name, _fields = self.network.identity(origin)
            actor = self.network.actor(name)
            row = self.open_selection(data)
            require(actor["role"] == "main" and self.may_open(row, actor), "ready session opening is unavailable to this main session")
            checkout = self.checkout(row["target"], row["checkout"])
            target = self.network.actor(fingerprint([row["target"], row["native"]])[:32])
        require(sys.platform == "win32", "opening a new native terminal requires the Windows Research Ultra launcher")
        argv, env, profile = launch_environment(self.network, cwd=checkout,
                                                window=(Path(row["journal"]), target["model"], target["effort"]))
        journal = private_journal(profile, Path(row["journal"]))
        source = {"journal": str(journal), "leaf": row["leaf"]}
        peer = {"session": row["native"]}
        require_unheld(peer, argv, env)
        stamp = journal_stamp(source, peer, checkout, exact=True)
        capability = uuid4().hex
        env["OMP_RU_SESSION_WINDOW"] = json_text({**data, "by": name, "token": capability})
        # The target's ordinary interactive startup verifies its writing lease and exact branch before publishing an opened event.
        process = None
        try:
            with self.network.transaction(write=True):
                row = self.open_selection(data)
                require(self.may_open(row, actor), "ready session opening authorization changed")
                self.checkout(row["target"], row["checkout"])
                require(journal_stamp(source, peer, checkout, exact=True) == stamp, "native journal changed before opening")
                process = subprocess.Popen(argv, cwd=checkout, env=env, close_fds=True, creationflags=subprocess.CREATE_NEW_CONSOLE)
                opening = self.network.event("session_launch_opening", name, row["id"], {
                    "launcher_pid": process.pid, "capability": fingerprint(capability), "deadline": time.time() + 8})
        except BaseException:
            if process is not None:
                process.kill()
            raise
        deadline = time.monotonic() + 8
        while time.monotonic() < deadline:
            with self.network.transaction():
                result = self.db.execute("""SELECT kind,data FROM events WHERE subject=? AND seq>?
                    AND kind IN ('session_launch_opened','session_launch_open_failed') AND json_extract(data,'$.opening')=?
                    ORDER BY seq DESC LIMIT 1""", (row["id"], opening, opening)).fetchone()
            if result is not None:
                detail = json.loads(result["data"])
                require(result["kind"] == "session_launch_opened", detail.get("reason", "native session opening failed"))
                return {"state": "opened", "receipt": row["id"], "session": row["native"], "pid": detail["pid"]}
            code = process.poll()
            # The Windows bootstrap may exit successfully after handing off to the interactive OMP process.
            require(code is None or code == 0, f"native terminal launcher exited before its ready receipt (exit {code})")
            time.sleep(.05)
        raise TaskError("native terminal has not proved its exact session readiness")

    def opened(self, origin, data, *, failed=False):
        keys(data, "receipt project session branch by pid token " + ("reason" if failed else "source"), "native window readiness")
        pid = bounded_int(data.get("pid"), 1, 2**31 - 1, "native PID")
        capability = token(data.get("token"))
        with self.network.transaction(write=True):
            row = self.open_selection(data)
            name, fields = self.network.identity(origin)
            actor = self.network.actor(data.get("by"))
            require(self.may_open(row, actor) and row["target"] == self.network.project_id and
                    fields[0] == fields[1] == row["native"] and fields[4] == "main", "opened session identity or authorization changed")
            admission = self.db.execute("""SELECT seq FROM events WHERE subject=? AND actor=? AND kind='session_launch_opening'
                AND json_extract(data,'$.capability')=? AND json_extract(data,'$.deadline')>=?""",
                (row["id"], actor["id"], fingerprint(capability), time.time())).fetchone()
            require(admission is not None, "native terminal opening admission is unavailable")
            opening = admission["seq"]
            require(not self.db.execute("""SELECT 1 FROM events WHERE subject=? AND seq>?
                AND kind IN ('session_launch_opened','session_launch_open_failed') AND json_extract(data,'$.opening')=?""",
                (row["id"], opening, opening)).fetchone(), "native terminal opening admission was already used")
            if failed:
                reason = clean_label(data.get("reason"), 240) or "Native terminal readiness could not be checked."
                self.network.event("session_launch_open_failed", name, row["id"], {"reason": reason, "pid": pid, "opening": opening}, (actor["id"],))
                return {"state": "failed"}
            checkout = self.checkout(row["target"], row["checkout"])
            source = native_source(data.get("source"))
            self.exact_source(row, row["native"], source, self.native_authority() / "omp" / "agent", claimed=True)
            journal_stamp(source, {"session": row["native"]}, checkout, exact=True)
            event = self.network.event("session_launch_opened", name, row["id"],
                {"checkout": str(checkout), "session": row["native"], "branch": row["leaf"], "pid": pid, "opening": opening},
                (actor["id"],))
            return {"state": "opened", "event": event}

    def native_authority(self):
        authority = self.network.path.parent
        installed = Path(__file__).resolve().parents[3]
        state = json.loads((authority / "state.json").read_bytes())
        require(installed.parent == authority / "versions" and self.network.path == authority / "collaboration.sqlite" and
                state.get("active") == installed.name and "pending" not in state,
                "the verified native release changed before readiness")
        return authority

    def native(self, origin, action, data):
        if action in ("opened", "open_failed"):
            return self.opened(origin, data, failed=action == "open_failed")
        require(action in ("prepare", "claimed", "ready", "refuse"), "unknown native session launch action")
        allowed = "token reason" if action == "refuse" else "token source" if action in ("claimed", "ready") else "token"
        keys(data, allowed, "native session launch")
        capability = token(data.get("token"))
        with self.network.transaction(write=action != "prepare"):
            row = self.db.execute("SELECT * FROM session_launches WHERE token=?", (capability,)).fetchone() if self.available() else None
            require(row is not None and row["target"] == self.network.project_id and row["state"] == "dispatching" and
                    row["deadline"] >= time.time(), "native launch reservation unavailable")
            authority = self.native_authority()
            checkout = self.checkout(row["target"], row["checkout"])
            require(self.authorized(row), "session launch approval changed before native readiness")
            name, fields = self.network.identity(origin)
            session, root, _native, _parent, role, _depth = fields
            require(role == "main" and session == root and SESSION_ID.fullmatch(session), "native main session identity unavailable")
            if action == "refuse":
                require(data.get("reason") == "already_attached" and row["native"] is None, "unknown native launch refusal")
                self.db.execute("UPDATE session_launches SET state='pending',token=NULL,reason='already_attached' WHERE id=?", (row["id"],))
                return self.view(self.row(row["id"]))
            if row["requested"] is not None:
                require(row["requested"] == session and self.network.actor(name)["role"] == "main", "native resume opened a different session")
            else:
                require(not self.db.execute("SELECT 1 FROM actors WHERE id=?", (name,)).fetchone(), "native start opened an existing session")
            if action == "prepare":
                return {"state": "reserved", "operation": row["operation"], "session": row["requested"], "branch": row["branch"],
                        "journal": row["expected_journal"]}
            if action == "claimed":
                require(row["native"] is None, "native launch reservation already claimed")
                if row["requested"] is not None:
                    observed = journal_stamp({"journal": row["expected_journal"], "leaf": row["branch"]}, {"session": session},
                                             checkout, exact=True)
                    require(observed == json.loads(row["expected_stamp"]), "native journal changed during lease acquisition")
                self.db.execute("UPDATE session_launches SET native=? WHERE id=?", (session, row["id"]))
                if "source" in data:
                    source = native_source(data["source"])
                    journal = self.exact_source(row, session, source, authority / "omp" / "agent")
                    self.db.execute("UPDATE session_launches SET leaf=?,journal=?,context=? WHERE id=?",
                                    (source["leaf"], str(journal), json_text({"native": fields[2], "model": source["model"], "effort": source["effort"]}), row["id"]))
                return {"state": "claimed"}
            require(row["native"] == session, "native readiness is outside the claimed writing lease")
            source = native_source(data.get("source"))
            self.exact_source(row, session, source, authority / "omp" / "agent", claimed=True)
            journal_stamp(source, {"session": session}, checkout, exact=True)
            return self.commit_ready(row, name, fields, source, checkout)


def cost_limit(raw):
    try:
        value = Decimal(raw)
        require(value.is_finite() and Decimal("0.01") <= value <= 100 and value == value.quantize(Decimal("0.000001")),
                "max-cost must be $0.01..$100 with at most six decimal places")
        return format(value.normalize(), "f")
    except (InvalidOperation, TypeError, ValueError) as error:
        raise TaskError("max-cost must be $0.01..$100 with at most six decimal places") from error


def token(value):
    require(isinstance(value, str) and TOKEN.fullmatch(value), "receiver capability is unavailable")
    return value


def native_source(raw):
    keys(raw, "leaf goal journal model effort", "native receiver source")
    result = {field: raw.get(field) for field in ("leaf", "journal", "model", "effort", "goal")}
    for field in ("leaf", "model", "effort"):
        value = result[field]
        require(value is None or (clean_label(value, 160) == value and value), f"invalid native receiver {field}")
    if result["journal"] is not None:
        value = result["journal"]
        require(isinstance(value, str) and len(value) <= 4096 and Path(value).is_absolute(), "invalid native journal locator")
    if result["goal"] is not None:
        goal = result["goal"]
        keys(goal, "id digest state", "native goal")
        require(clean_label(goal.get("id")) == goal.get("id") and goal["id"] and
                re.fullmatch(r"[a-f0-9]{64}", goal.get("digest", "")) and
                clean_label(goal.get("state")) == goal.get("state") and goal["state"], "invalid native goal binding")
    return result


class Continuations:
    def __init__(self, network):
        self.network = network
        self.db = network.db

    def available(self):
        return self.db.execute("SELECT 1 FROM sqlite_schema WHERE name='receiver_policy' AND type='table'").fetchone() is not None

    def ensure(self):
        if not self.available():
            for statement in SCHEMA:
                self.db.execute(statement)

    def policy(self, actor):
        return self.db.execute("SELECT * FROM receiver_policy WHERE actor=?", (actor,)).fetchone() if self.available() else None

    def panel(self, actor):
        policy = self.policy(actor)
        last = self.db.execute("""SELECT request,revision,mode,step,binding,state,reason,created,reply
            FROM receiver_runs WHERE actor=? ORDER BY created DESC LIMIT 1""", (actor,)).fetchone() if policy else None
        last = dict(last) if last else None
        if last:
            last["binding"] = json.loads(last["binding"])["step"]
        source = json.loads(policy["source"]) if policy and policy["source"] else None
        return {"enabled": bool(policy and policy["enabled"]), "online": "unproven",
                "detached_source": bool(source and source["journal"] and not policy["runtime"]), "last": last}

    def reply_visible(self, actor, message):
        if not self.available():
            return True
        receipt = self.db.execute("SELECT revision FROM receiver_runs WHERE reply=?", (message["id"],)).fetchone()
        if receipt is None:
            return True
        request = self.network.request_row(actor, message["request"])
        return request["revision"] == receipt["revision"] and self.network.active(request)

    def floor(self, actor):
        return self.db.execute("SELECT coalesce(max(event),0) FROM deliveries WHERE actor=?", (actor,)).fetchone()[0]

    def offered(self, actor, request, *, online=False, detached=False):
        row = self.network.request_row(actor, request)
        require(row["recipient"] == actor["id"], "this session is not the current exact request recipient")
        require(row["state"] in (("offered",) if online else ("offered", "accepted", "partial", "in_progress")),
                "request is no longer actionable")
        require(self.network.active(row), "request evidence or authorization was withdrawn")
        if row["team"] is not None:
            self.network.get_team(row["team"], actor)
            self.network.get_team(row["team"], self.network.actor(row["sender"]))
        _, blocked = self.network.prerequisites(row)
        require(not blocked, blocked)
        if detached:
            sender = self.network.actor(row["sender"])
            require(self.network.allowed(actor["project"], sender["project"], "message", row["id"]),
                    "an exact detached reply requires a current message grant")
        return row

    def candidates(self, actor, policy):
        if not policy["enabled"]:
            return {"status": "disabled"}
        for entry in self.db.execute("""SELECT d.event FROM deliveries d JOIN events e ON e.seq=d.event
            JOIN requests r ON r.id=d.event WHERE d.actor=? AND d.event>? AND d.ack IS NULL AND e.kind='request'
            AND r.recipient=d.actor AND r.revision=1 AND r.state='offered' ORDER BY d.event DESC LIMIT 64""",
                                     (actor["id"], policy["floor"])):
            try:
                row = self.offered(actor, entry[0], online=True)
            except TaskError:
                continue
            return {"status": "ready", "request": row["id"]}
        return {"status": "no_new_actionable_request"}

    def step(self, actor, row, source):
        goal = source["goal"]
        goal = {"id": goal["id"], "digest": goal["digest"]} if goal else None
        task = checkpoint = None
        # A receiver can have at most one current claim. A bound request takes precedence.
        if row["task"] is not None or (Path(self.network.project) / STATE_DIR / "state.sqlite").is_file():
            with Store(Path(self.network.project), read_only=True) as store:
                if store.collaboration:
                    store.db.execute("BEGIN")
                    project = Project(store)
                    participant = store.db.execute("""SELECT id FROM ru_participants
                        WHERE session=? AND root=? AND native=? AND role=? AND depth=?""",
                        (actor["session"], actor["root"], actor["native"], actor["role"], actor["depth"])).fetchone()
                    if participant:
                        assignment = (project.assignment(row["task"]) if row["task"] else store.db.execute(
                            "SELECT * FROM ru_assignments WHERE owner=?", (participant[0],)).fetchone())
                        if assignment is not None:
                            name = assignment["task"]
                            revision = project.revision(name)
                            require(not row["task"] or revision == row["task_revision"], "bound task revision changed")
                            require(assignment["owner"] in (None, participant[0]), "task belongs to another Agent")
                            task = {"id": name, "revision": revision}
                            if project.evidence.checkpoint_tip(name) is not None:
                                tip = project.evidence.restore({"task": name}, participant[0], task_revision=revision)
                                require("status" not in tip, "receiver checkpoint is stale")
                                checkpoint = {"revision": tip["revision"], "digest": fingerprint(tip)}
                    require(row["task"] is None or task is not None, "bound receiver task cannot be verified")
        require(row["task"] is None or task is not None, "bound receiver task cannot be verified")
        binding = {"goal": goal, "task": task, "checkpoint": checkpoint}
        if goal is None and task is None:
            binding["request"] = [row["id"], row["revision"]]
        return binding

    def reserve(self, actor, policy, mode, request, source, *, max_cost=None, seconds=TURN_RESERVATION, journal=None):
        online = mode == "online"
        detached = mode == "detached"
        row = self.offered(actor, request, online=online, detached=detached)
        if online:
            require(policy["enabled"] and row["revision"] == 1 and row["id"] > policy["floor"] and self.db.execute(
                "SELECT 1 FROM deliveries WHERE actor=? AND event=? AND ack IS NULL", (actor["id"], row["id"])).fetchone(),
                "online request is disabled, already notified, or acknowledged")
        now = time.time()
        self.db.execute("""UPDATE receiver_runs SET state='declined',reason='receiver reservation expired before admission'
            WHERE actor=? AND state='reserved' AND deadline<=?""", (actor["id"], now))
        step = self.step(actor, row, source)
        digest = fingerprint([actor["id"], step])
        if online:
            # Coalesce already committed offers. Inbox delivery and acknowledgment remain independent.
            self.db.execute("UPDATE receiver_policy SET floor=? WHERE actor=?", (self.floor(actor["id"]), actor["id"]))
        if self.db.execute("SELECT 1 FROM receiver_runs WHERE actor=? AND step=? AND state IN ('reserved','admitted','completed','unconfirmed')",
                           (actor["id"], digest)).fetchone():
            return {"status": "duplicate_step", "reason": "this receiver step already has a scheduler", "step": digest}
        if self.db.execute("SELECT 1 FROM receiver_runs WHERE actor=? AND deadline>? AND state IN ('reserved','admitted')",
                           (actor["id"], now)).fetchone():
            return {"status": "busy", "reason": "another receiver continuation is in progress"}
        run = uuid4().hex
        binding = {"source": source, "step": step, "runtime": policy["runtime"], "native": actor["native"], "journal": journal}
        self.db.execute("""INSERT INTO receiver_runs(id,actor,request,revision,mode,step,binding,state,created,deadline,max_cost)
            VALUES(?,?,?,?,?,?,?,'reserved',?,?,?)""", (run, actor["id"], row["id"], row["revision"], mode, digest,
            json_text(binding), now, now + seconds, max_cost))
        return {"status": "reserved", "run": run, "request": row["id"], "revision": row["revision"], "step": digest}

    def run_row(self, run, *, mode=None, actor=None):
        require(self.available(), "no receiver continuation is authorized")
        row = self.db.execute("SELECT * FROM receiver_runs WHERE id=?", (token(run),)).fetchone()
        require(row is not None and (actor is None or row["actor"] == actor) and
                (mode is None or row["mode"] == mode), "receiver continuation is unavailable")
        peer = self.network.actor(row["actor"])
        require(peer["project"] == self.network.project_id, "receiver continuation belongs to another checkout")
        return row, peer

    def recheck(self, reservation, actor, *, source=None):
        detached = reservation["mode"] == "detached"
        binding = json.loads(reservation["binding"])
        policy = self.policy(actor["id"])
        require(reservation["deadline"] > time.time(), "receiver continuation authorization expired")
        require(policy and policy["runtime"] == binding["runtime"] and actor["native"] == binding["native"],
                "receiver attachment changed")
        require(reservation["mode"] != "online" or policy["enabled"], "online wake was disabled")
        if detached:
            require(not policy["runtime"] and policy["source"] and json.loads(policy["source"]) == binding["source"],
                    "exact detached receiver source changed")
            require(journal_stamp(binding["source"], actor, self.network.project) == binding["journal"],
                    "original receiver journal changed during detached work")
        else:
            require(source == binding["source"], "native receiver branch, goal or model changed")
        row = self.offered(actor, reservation["request"], online=reservation["mode"] == "online", detached=detached)
        if reservation["mode"] == "online":
            require(self.db.execute("SELECT 1 FROM deliveries WHERE actor=? AND event=? AND ack IS NULL",
                                    (actor["id"], row["id"])).fetchone(), "network request was already acknowledged")
        require(reservation["revision"] == row["revision"] and self.step(actor, row, binding["source"]) == binding["step"],
                "request revision, receiver task or checkpoint changed")
        return row

    def settle(self, row, state, reason=None, reply=None):
        self.db.execute("UPDATE receiver_runs SET state=?,reason=?,reply=? WHERE id=?", (state, reason, reply, row["id"]))
        return {"status": state, "request": row["request"], "revision": row["revision"], "step": row["step"],
                **({"reason": reason} if reason else {}), **({"reply": reply} if reply else {})}

    def native(self, actor, action, data):
        require(actor["role"] == "main", "online wake requires the local main receiver")
        name = actor["id"]
        fields = {"attach": "source", "detach": "source", "prepare_exit": "source", "status": "", "enable": "enabled source",
                  "candidate": "", "reserve": "mode request source", "confirm": "run source", "settle": "run reason"}
        require(action in fields, "unknown native continuation operation")
        keys(data, f"runtime {fields[action]}", "native continuation")
        runtime = fingerprint(token(data.get("runtime")))
        if action == "attach":
            self.ensure()
            self.db.execute("""INSERT INTO receiver_policy(actor,floor,runtime,source) VALUES(?,?,?,?)
                ON CONFLICT(actor) DO UPDATE SET floor=excluded.floor,runtime=excluded.runtime,source=excluded.source""",
                (name, self.floor(name), runtime, json_text(native_source(data.get("source")))))
            return self.panel(name)
        policy = self.policy(name)
        require(policy and policy["runtime"] == runtime, "receiver attachment changed")
        if action in ("detach", "enable", "prepare_exit"):
            source = native_source(data.get("source"))
            if action == "detach":
                self.db.execute("UPDATE receiver_policy SET source=?,runtime=NULL WHERE actor=?", (json_text(source), name))
            elif action == "prepare_exit":
                require(source["journal"] and source["leaf"], "the receiver must have a saved journal and branch")
                source["exitPrepared"] = True
                self.db.execute("UPDATE receiver_policy SET source=? WHERE actor=?", (json_text(source), name))
            else:
                enabled = data.get("enabled")
                require(type(enabled) is bool, "choose an explicit online wake preference")
                floor = self.floor(name) if enabled and not policy["enabled"] else policy["floor"]
                self.db.execute("UPDATE receiver_policy SET enabled=?,floor=?,source=? WHERE actor=?", (enabled, floor, json_text(source), name))
            return self.panel(name)
        if action == "status":
            return self.panel(name)
        if action == "candidate":
            return self.candidates(actor, policy)
        if action == "reserve":
            mode = data.get("mode")
            require(mode in ("manual", "online"), "invalid local continuation mode")
            return self.reserve(actor, policy, mode, data.get("request"), native_source(data.get("source")))
        row, _peer = self.run_row(data.get("run"), actor=name)
        require(row["mode"] in ("online", "manual"), "continuation belongs to the detached worker")
        if action == "confirm":
            require(row["state"] == "reserved", "receiver continuation was already used")
            self.recheck(row, actor, source=native_source(data.get("source")))
            return self.settle(row, "admitted")
        if row["state"] == "reserved":
            reason = clean_label(data.get("reason"), 240) or "native prompt did not reach the model boundary"
            return self.settle(row, "declined", reason)
        if row["state"] == "admitted":
            return self.settle(row, "completed")
        return {"status": row["state"]}

    def worker(self, action, data):
        keys(data, "run", "detached worker")
        row, actor = self.run_row(data.get("run"), mode="detached")
        require(action in ("prepare", "confirm") and row["state"] == "reserved", "detached authorization was already used")
        request = self.recheck(row, actor)
        if action == "confirm":
            return self.settle(row, "admitted")
        binding = json.loads(row["binding"])
        released = {"id": request["id"], "revision": request["revision"], **json.loads(request["document"]),
                    "evidence": json.loads(request["pins"])}
        return {"status": "ready", "deadline": row["deadline"], "max_cost": row["max_cost"],
                "source": {key: binding["source"][key] for key in ("model", "effort")} | {"session": actor["session"]},
                "request": released}

    def finish_worker(self, run, answer=None, reason=None):
        with self.network.transaction(write=True):
            row, actor = self.run_row(run, mode="detached")
            if row["state"] in ("completed", "declined", "unconfirmed"):
                return {"status": row["state"], "step": row["step"], "request": row["request"],
                        "revision": row["revision"], "reason": row["reason"], "reply": row["reply"]}
            if reason:
                return self.settle(row, "unconfirmed" if row["state"] == "admitted" else "declined", reason)
            require(row["state"] == "admitted", "detached worker did not reach the model boundary")
            try:
                request = self.recheck(row, actor)
            except TaskError as error:
                return self.settle(row, "unconfirmed", str(error))
            sender = self.network.actor(request["sender"])
            reply = self.network.write_message(actor["id"], [sender["id"]], "Bounded detached response. " + answer,
                                               topic="handoff", request=request["id"], team=request["team"],
                                               pins=json.loads(request["pins"]))
            return self.settle(row, "completed", reply=reply)


def launch_environment(network, *, cwd=None, window=None):
    root = network.path.parent
    base = Path(__file__).resolve().parents[3]
    launcher = base / "research_ultra.py"
    require(base.parent == root / "versions" and launcher.is_file() and
            (cwd is None or network.path == root / "collaboration.sqlite"),
            "native continuation requires the verified installed Research Ultra launcher and registry")
    module = importlib.util.spec_from_file_location("research_ultra", launcher)
    driver = importlib.util.module_from_spec(module)
    module.loader.exec_module(driver)
    try:
        state = driver.state_at(root, recover=False)
        active, _manifest = driver.verified_release(root, state["active"])
        require(active == base, "installed release changed before native continuation")
        if window is None:
            argv, env = driver.invocation(root, state, ["--no-tools"], control_center=False, project_tools=False, observatory=False, cwd=cwd)
        else:
            journal, model, effort = window
            require(model and effort, "saved native model or reasoning effort unavailable")
            argv, env = driver.invocation(root, state, ["--no-title", "--session", str(journal), "--model", model,
                                                        "--thinking", effort], cwd=cwd)
        if cwd is not None:
            executable = Path(argv[0]).resolve(strict=True)
            pin = os.environ.get("OMP_RU_NATIVE_OMP")
            require(pin is None or Path(pin).is_absolute() and Path(pin).resolve(strict=True) == executable,
                    "native executable differs from the verified session launcher")
            argv[0] = str(executable)
            for name in ("OMP_RU_SESSION_TOKEN", "OMP_RU_CONTINUATION_RUN", "OMP_RU_SESSION_WINDOW"):
                env.pop(name, None)
        return (argv if window is not None else argv[:-1]), env, driver.profile(root)
    except (driver.ReleaseError, subprocess.SubprocessError) as error:
        raise TaskError("installed launcher, exact OMP version or private profile could not be verified") from error


def private_journal(profile, path):
    root = profile / "sessions"
    require(path.is_absolute() and path.is_relative_to(root) and len(path.relative_to(root).parts) == 2 and
            path == path.resolve() and not path.is_junction(), "exact journal is outside the selected native profile or redirected")
    return path


def journal_stamp(source, peer, project, *, exact=False, require_exit=False):
    journal = Path(source["journal"])
    require(journal.is_absolute() and journal == journal.resolve() and journal.is_file() and journal.suffix == ".jsonl",
            "receiver journal is unavailable or redirected")
    with journal.open("rb") as stream:
        stat = os.fstat(stream.fileno())
        require(stat.st_nlink == 1, "receiver journal has multiple paths")
        head = stream.readline(8193)
        require(len(head) <= 8192 and head.endswith(b"\n"), "receiver journal header could not be verified")
        header = json.loads(head)
        if header.get("type") == "title":
            header_line = stream.readline(8193)
            require(len(header_line) <= 8192 and header_line.endswith(b"\n"), "receiver journal header could not be verified")
            header = json.loads(header_line)
            head += header_line
        stream.seek(max(0, stat.st_size - 65_536))
        tail = stream.read(65_537)
        stream.seek(max(0, stat.st_size - 65_536))
        require(len(tail) <= 65_536 and tail.endswith(b"\n") and stream.read(len(tail)) == tail,
                "receiver journal tail could not be verified")
        require(stat.st_mtime_ns == os.fstat(stream.fileno()).st_mtime_ns, "receiver journal changed during verification")
    cwd = Path(header.get("cwd", ""))
    actual = Path(os.path.normcase(str(cwd.resolve(strict=True)))) if cwd.is_absolute() else None
    target = Path(os.path.normcase(str(project)))
    require(header.get("type") == "session" and header.get("id") == peer["session"] and actual is not None and
            (actual == target if exact else actual.is_relative_to(target)), "receiver journal identity or checkout changed")
    if exact:
        require(header.get("version") == 3, "unsupported native journal version")
    lines = tail.splitlines()
    tip = json.loads(lines[-1])
    leaf = None if tip.get("type") == "session" else tip.get("activeLeafId", tip.get("id"))
    native_exit = (not exact and source.get("exitPrepared") is True and len(lines) > 1 and
                   tip.get("type") == "custom" and tip.get("customType") == "session_exit" and
                   isinstance(tip.get("id"), str) and tip["id"] not in ("", source["leaf"]) and
                   "activeLeafId" not in tip and tip.get("parentId") == source["leaf"])
    require(not require_exit or native_exit, "an exact native session_exit record is required to recover the receiver runtime")
    if native_exit:
        previous = json.loads(lines[-2])
        leaf = previous.get("activeLeafId", previous.get("id"))
    require(leaf == source["leaf"], "receiver journal is no longer at the saved branch tip")
    return [str(stat.st_size), str(stat.st_mtime_ns), sha256(head + tail).hexdigest()]


def lease_report(session, argv, env):
    try:
        probe = subprocess.run([argv[0], "session", "lease", "--json", "--", session], env=env,
                               stdin=subprocess.DEVNULL, capture_output=True, timeout=5, check=True)
        leases = json.loads(probe.stdout)
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        raise TaskError("native receiver ownership could not be verified") from error
    require(isinstance(leases, dict) and leases.keys() == {"held", "unknown"} and
            all(isinstance(value, list) and value in ([], [session]) for value in leases.values()),
            "native receiver ownership receipt is invalid")
    return leases


def require_unheld(peer, argv, env):
    leases = lease_report(peer["session"], argv, env)
    require(leases == {"held": [], "unknown": []}, "native receiver is held or its ownership could not be verified")


def verify_source(source, peer, project, profile, argv, env, *, require_exit=False):
    require(source.get("journal") and source.get("leaf") and source.get("model") and source.get("effort"),
            "the exact saved receiver journal, branch or model is unavailable")
    require(Path(source["journal"]).is_relative_to(profile / "sessions"), "receiver journal is outside the selected native profile")
    require_unheld(peer, argv, env)
    return journal_stamp(source, peer, project, require_exit=require_exit)


def bounded_worker(command, project, env, seconds, *, prefix=RESULT_PREFIX):
    deadline = time.monotonic() + seconds
    result = Queue(maxsize=1)
    prefix = prefix.encode("ascii")
    with subprocess.Popen(command, cwd=project, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL) as process:
        def receive():
            frames = []
            for line in process.stdout:
                if line.startswith(prefix) and len(frames) < 2:
                    frames.append(line[len(prefix):])
                    if len(frames) == 1:
                        result.put(frames)
            if not frames:
                result.put(frames)

        reader = Thread(target=receive, daemon=True)
        reader.start()
        try:
            frames = result.get(timeout=max(0, deadline - time.monotonic()))
            process.stdin.close()
            process.wait(timeout=max(0, deadline - time.monotonic()))
            reader.join(timeout=max(0, deadline - time.monotonic()))
            require(not reader.is_alive() and len(frames) == 1, "bounded receiver did not produce a verified result")
            frame = json.loads(frames[0])
            require(type(frame) is dict, "bounded receiver returned an invalid result")
            return process.returncode, frame
        except Empty as error:
            raise subprocess.TimeoutExpired(command, seconds) from error
        finally:
            if process.poll() is None:
                process.kill()
                process.wait()
            reader.join()


def resume(network, session, request, max_cost, max_time):
    max_cost = cost_limit(max_cost)
    max_time = bounded_int(max_time, 1, 600, "detached seconds")
    require(isinstance(session, str) and re.fullmatch(r"[\w-]{1,80}", session, re.ASCII), "choose an exact native receiver session ID")
    service = Continuations(network)
    with network.transaction():
        peer = network.db.execute("SELECT * FROM actors WHERE project=? AND session=? AND role='main'",
                                  (network.project_id, session)).fetchone()
        require(peer is not None, "exact main receiver is unavailable in this checkout")
        policy = service.policy(peer["id"])
        require(policy and policy["source"], "receiver must have recorded a detached source at a clean session exit")
        source = json.loads(policy["source"])
        require(not policy["runtime"] or source.get("exitPrepared") is True,
                "receiver must have recorded a detached source at a clean session exit")
        service.offered(peer, request, detached=True)
    argv, env, profile = launch_environment(network)
    stamp = verify_source(source, peer, network.project, profile, argv, env, require_exit=bool(policy["runtime"]))
    with network.transaction(write=True):
        current = service.policy(peer["id"])
        require(current is not None and dict(current) == dict(policy), "receiver attachment changed")
        if current["runtime"]:
            # A native shutdown hook can expire. The exact journal and released native lease prove the boundary.
            require_unheld(peer, argv, env)
            require(journal_stamp(source, peer, network.project, require_exit=True) == stamp,
                    "receiver journal changed before reservation")
            network.db.execute("UPDATE receiver_policy SET runtime=NULL WHERE actor=?", (peer["id"],))
            current = service.policy(peer["id"])
        reserved = service.reserve(peer, current, "detached", request, source, max_cost=max_cost, seconds=max_time, journal=stamp)
    if reserved["status"] != "reserved":
        return reserved
    run = reserved["run"]
    entry = Path(__file__).with_name("research_network_runtime.ts")
    checkout = str(Path(network.project).resolve(strict=True))
    env.update(OMP_RU_CONTINUATION_RUN=run, OMP_RU_PROJECT_ROOT=checkout, OMP_RU_TASK_PYTHON=sys.executable,
               OMP_RU_TASK_DRIVER=str(Path(__file__).with_name("tasks.py")), OMP_RU_NETWORK_DB=str(network.path))
    if network.knowledge:
        env["OMP_RU_KNOWLEDGE_DB"] = str(network.knowledge)
    # The parent keeps RPC stdin open for the worker's lifetime and sends no prompt.
    command = [*argv, "--mode=rpc", "--no-ui", "--no-session", "--no-extensions", "--no-title",
               "--no-skills", "--no-rules", "--no-context-files", "--no-lsp", "--no-judge", "--no-spotlight", "--offline",
               "--model", source["model"], "--thinking", source["effort"], "--max-cost", max_cost, "--max-time", str(max_time),
               "--trusted-extension", str(entry)]
    try:
        code, frame = bounded_worker(command, checkout, env, max_time)
        require(frame.get("run") == run, "bounded receiver result did not match its authorization")
        if frame.get("status") == "declined":
            reason = frame.get("reason")
            require(isinstance(reason, str) and 0 < len(reason) <= 240, "bounded receiver declined")
            return service.finish_worker(run, reason=reason)
        answer = frame.get("answer")
        require(code == 0 and frame.get("status") == "answered" and isinstance(answer, str) and
                0 < len(answer) <= 5600 and answer.strip() and all(c.isprintable() or c in "\n\r\t" for c in answer),
                "bounded receiver answer unavailable or over its reply limit")
        require_unheld(peer, argv, env)
        return service.finish_worker(run, answer=answer)
    except subprocess.TimeoutExpired:
        return service.finish_worker(run, reason="detached time limit elapsed")
    except (OSError, sqlite3.Error, TypeError, ValueError) as error:
        reason = str(error) if isinstance(error, TaskError) else "detached receiver outcome could not be verified"
        return service.finish_worker(run, reason=reason)
