"""Revisioned research goals, linked Todo work and independently reviewed results."""

import json
import re
import sqlite3
from collections import defaultdict
from contextlib import nullcontext
from fractions import Fraction
from hashlib import sha256
from pathlib import PurePosixPath

from harness_operations import read_snapshot
from research_evidence import Evidence, label
from research_mail import Mail, message_refs
from research_project import Project
from scientific_discovery import LEGACY_MODE, Discovery
from task_protocol import (
    COLLAB_KIND, COLLAB_SCOPE, DIGEST, TaskError, bindings, bounded_int, fingerprint, ident,
    gate_reason, input_error, json_text, keys, relative, require,
)

MAX_REVISION = 2**31 - 1
MAX_COUNT = 2**53 - 1
MAX_METRIC = 16 * 1024
TARGET = re.compile(r"[0-9]{1,24}(?:[./][0-9]{1,24})?\Z")
MAX_REVIEW = 64 * 1024
FIELDS = "title criterion target protocol owner nextAction"
MATERIAL_FIELDS = frozenset(("criterion", "target", "protocol"))
GOAL_HELD = "goal change is on hold pending operator review"
# Zero closes a proposal without applying it. Goal revisions are strictly positive.
DISMISSED = 0
OPERATIONS = {
    "goal_create": FIELDS,
    "goal_patch": "expected changes proposal sources reason hold dismiss",
    "goal_focus": "expected",
    "goal_link": "expected task taskRevision assign",
    "goal_complete": "expected task taskRevision",
    "goal_candidate": "candidate title owner nextAction baseline expected",
    "goal_note": "text candidate sources fromNetwork",
    "goal_score": "experiment",
    "goal_reveal": "experiment revision candidate",
}
PASSING = frozenset(("accepted", "paired_reviewed"))
RUNNING = frozenset(("running", "claimed", "external"))
NEEDS_APPROVAL = "awaiting task approval"
FUNNEL = ("registered", "queued", "running", "succeeded", "awaitingReview", "accepted", "scored", "blocked", "failed")
SOURCE_ERRORS = (OSError, ValueError, KeyError, TypeError, RuntimeError, sqlite3.Error)
SCHEMA = (
    """CREATE TABLE ru_goal_revisions(
        id TEXT NOT NULL, revision INTEGER NOT NULL, epoch INTEGER NOT NULL, body TEXT NOT NULL,
        PRIMARY KEY(id,revision)) WITHOUT ROWID""",
    """CREATE TABLE ru_goal_candidates(
        goal TEXT NOT NULL, revision INTEGER NOT NULL, id TEXT NOT NULL, body TEXT NOT NULL,
        PRIMARY KEY(goal,id), FOREIGN KEY(goal,revision) REFERENCES ru_goal_revisions(id,revision)) WITHOUT ROWID""",
    """CREATE TABLE ru_goal_entries(
        id TEXT UNIQUE NOT NULL, goal TEXT NOT NULL, revision INTEGER NOT NULL, kind TEXT NOT NULL,
        body TEXT NOT NULL, applied INTEGER, FOREIGN KEY(goal,revision) REFERENCES ru_goal_revisions(id,revision))""",
    "CREATE INDEX ru_goal_entry_revision ON ru_goal_entries(goal,revision)",
    """CREATE TABLE ru_goal_scores(
        goal TEXT NOT NULL, revision INTEGER NOT NULL, experiment TEXT NOT NULL,
        acceptance INTEGER NOT NULL, proof TEXT NOT NULL,
        PRIMARY KEY(goal,experiment,acceptance),
        FOREIGN KEY(goal,revision) REFERENCES ru_goal_revisions(id,revision)) WITHOUT ROWID""",
    """CREATE TABLE ru_goal_reveals(
        goal TEXT NOT NULL, revision INTEGER NOT NULL, epoch INTEGER NOT NULL, development TEXT NOT NULL,
        holdout TEXT UNIQUE NOT NULL, disclosure TEXT NOT NULL, proof TEXT NOT NULL,
        PRIMARY KEY(goal,development),
        FOREIGN KEY(goal,revision) REFERENCES ru_goal_revisions(id,revision)) WITHOUT ROWID""",
    """CREATE TABLE ru_goal_requests(
        actor TEXT NOT NULL, key TEXT NOT NULL, digest TEXT NOT NULL, result TEXT NOT NULL,
        PRIMARY KEY(actor,key)) WITHOUT ROWID""",
)
WORKFLOW_SCHEMA = (
    """CREATE TABLE ru_goal_tasks(
        goal TEXT NOT NULL, revision INTEGER NOT NULL, task TEXT NOT NULL REFERENCES tasks(id),
        task_revision INTEGER NOT NULL, event INTEGER NOT NULL REFERENCES events(seq),
        PRIMARY KEY(goal,revision,task,task_revision),
        FOREIGN KEY(goal,revision) REFERENCES ru_goal_revisions(id,revision)) WITHOUT ROWID""",
    """CREATE TABLE ru_goal_focus(
        actor TEXT PRIMARY KEY REFERENCES ru_participants(id), goal TEXT NOT NULL, revision INTEGER NOT NULL,
        FOREIGN KEY(goal,revision) REFERENCES ru_goal_revisions(id,revision)) WITHOUT ROWID""",
    """CREATE TABLE ru_goal_completions(
        goal TEXT NOT NULL, revision INTEGER NOT NULL, task TEXT NOT NULL, task_revision INTEGER NOT NULL,
        review INTEGER NOT NULL REFERENCES events(seq), proof TEXT NOT NULL,
        PRIMARY KEY(goal,revision,review),
        FOREIGN KEY(goal,revision,task,task_revision) REFERENCES ru_goal_tasks(goal,revision,task,task_revision)) WITHOUT ROWID""",
)
HOLD_FENCES = (
    """CREATE VIEW IF NOT EXISTS ru_goal_pending_holds AS
        SELECT p.id,p.goal,p.revision FROM ru_goal_entries p
        WHERE p.kind='proposal' AND p.applied IS NULL AND json_extract(p.body,'$.hold')=1
          AND p.revision=(SELECT max(r.revision) FROM ru_goal_revisions r WHERE r.id=p.goal)""",
    # Fence new reservations even when an older driver omits the Python preflight.
    f"""CREATE TRIGGER IF NOT EXISTS ru_goal_dispatch_hold BEFORE UPDATE OF state ON tasks
        WHEN old.state='queued' AND new.state IN ('running','external','claimed')
        BEGIN
            SELECT RAISE(ABORT,'{GOAL_HELD}') WHERE EXISTS (
                SELECT 1 FROM ru_goal_tasks l JOIN ru_goal_pending_holds h
                  ON h.goal=l.goal AND h.revision=l.revision WHERE l.task=new.id
                  AND l.task_revision=coalesce((SELECT json_extract(e.data,'$.revision') FROM events e
                    WHERE e.task=new.id AND e.name IN ('research_task_revised','research_task_reopened')
                    ORDER BY e.seq DESC LIMIT 1),1)
            ) OR EXISTS (
                SELECT 1 FROM ru_experiments e JOIN ru_goal_pending_holds h
                  ON h.goal=json_extract(e.body,'$.goal.id') AND h.revision=json_extract(e.body,'$.goal.revision')
                  WHERE e.task=new.id
            );
            SELECT RAISE(ABORT,'goal revision is no longer current') WHERE EXISTS (
                SELECT 1 FROM ru_experiments e WHERE e.task=new.id AND json_type(e.body,'$.goal')='object'
                  AND json_extract(e.body,'$.goal.revision') IS NOT (SELECT max(r.revision)
                    FROM ru_goal_revisions r WHERE r.id=json_extract(e.body,'$.goal.id'))
            );
        END""",
    f"""CREATE TRIGGER IF NOT EXISTS ru_goal_hold_completion BEFORE INSERT ON ru_goal_completions
        WHEN EXISTS (SELECT 1 FROM ru_goal_pending_holds h WHERE h.goal=new.goal AND h.revision=new.revision)
        BEGIN SELECT RAISE(ABORT,'{GOAL_HELD}'); END""",
    f"""CREATE TRIGGER IF NOT EXISTS ru_goal_hold_reveal BEFORE INSERT ON ru_goal_reveals
        WHEN EXISTS (SELECT 1 FROM ru_goal_pending_holds h WHERE h.goal=new.goal)
        BEGIN SELECT RAISE(ABORT,'{GOAL_HELD}'); END""",
    f"""CREATE TRIGGER IF NOT EXISTS ru_goal_held_revision BEFORE INSERT ON ru_goal_revisions
        WHEN EXISTS (SELECT 1 FROM ru_goal_pending_holds h WHERE h.goal=new.id)
        BEGIN SELECT RAISE(ABORT,'{GOAL_HELD}'); END""",
)


def digest(value, name):
    require(isinstance(value, str) and DIGEST.fullmatch(value), f"{name} must be a SHA-256 digest")
    return value


def revision(value):
    return bounded_int(value, 1, MAX_REVISION, "goal revision")


def goal_scope(raw):
    keys(raw, "id revision", "goal scope")
    return {"id": ident(raw.get("id")), "revision": revision(raw.get("revision"))}


def target(value):
    require(isinstance(value, str) and TARGET.fullmatch(value), "target must be an exact decimal or rational in [0,1]")
    try:
        number = Fraction(value)
    except ZeroDivisionError:
        raise TaskError("target denominator must be positive") from None
    require(0 <= number <= 1, "target must be in [0,1]")
    return str(number)


def protocol(raw):
    keys(raw, "metric cohort artifact total", "goal evaluation protocol")
    require(raw.get("metric") == "accuracy", "the goal protocol requires accuracy")
    artifact = relative(raw.get("artifact", "metrics.json"))
    require("/" not in artifact and artifact.endswith(".json"), "use a JSON artifact basename")
    result = {"metric": "accuracy", "cohort": digest(raw.get("cohort"), "development cohort"), "artifact": artifact}
    if "total" in raw:
        result["total"] = bounded_int(raw["total"], 1, MAX_COUNT, "cohort total")
    return result


def goal_fields(raw):
    keys(raw, FIELDS, "goal changes")
    result = {}
    validators = {"title": lambda value: label(value, 120, "goal title"),
                  "criterion": lambda value: label(value, 1200, "completion criterion"),
                  "target": target, "protocol": protocol}
    for name, check in validators.items():
        if name in raw:
            result[name] = check(raw[name])
    for name, limit in (("owner", 80), ("nextAction", 320)):
        if name in raw:
            result[name] = None if raw[name] is None else label(raw[name], limit, name)
    return result


def goal_definition(body):
    require("title" in body, "declare a goal title")
    accuracy = body.keys() & {"target", "protocol"}
    require(("criterion" in body and not accuracy) or
            ("criterion" not in body and accuracy == {"target", "protocol"}),
            "declare either a written criterion or an exact accuracy target and protocol")


def goal_criterion(body):
    if "criterion" in body:
        return body["criterion"]
    return f"Accuracy ≥ {body['target']} under the frozen evaluation protocol."


def unique_object(pairs, *, source="score artifact"):
    result = dict(pairs)
    require(len(result) == len(pairs), f"{source} has duplicate JSON fields")
    return result


class GoalSnapshot:
    def __init__(self, store):
        self.store = store
        self.db = store.db
        self.discovery = Discovery(store)
        self.mail = Mail(store)
        self.evidence = Evidence(store)
        self.rows, self.gates = self.mail.tasks(), store.gates()
        self.scope = store.setting(COLLAB_SCOPE)
        self.sources = {}
        self.todo = self.mail.has("ru_todo_revisions")
        self._protect()
        self._work_metadata = None

    def work_metadata(self):
        if self._work_metadata is None:
            self._work_metadata = Project(self.store).task_metadata() if self.mail.has("ru_assignments") else {}
        return self._work_metadata

    def task_revision(self, name):
        if self.todo:
            return self.db.execute("SELECT coalesce(max(revision),1) FROM ru_todo_revisions WHERE task=?", (name,)).fetchone()[0]
        return 1

    def _protect(self):
        names, paths, digests = self.mail.seals()
        if not names:
            return
        digests.discard(None)
        self.mail.excluded = self.discovery.development_exclusions(self.rows, inventory=(names, paths, digests), gates=self.gates)
        # Goal notes can cite file evidence directly. Apply the task closure to these sources too.
        for name in self.mail.excluded - names:
            row = self.rows[name]
            spec, result = row["spec"], row["result"] or {}
            paths.update(path.casefold() for path in spec["artifacts"])
            digests.update(result.get("artifacts", {}).values())
            if spec["receipt"]:
                paths.add(spec["receipt"].casefold())
        for (name, _), mark in self.gates.items():
            if name in self.mail.excluded and name not in names:
                paths.add(mark["path"].casefold())
                digests.add(mark["sha256"])
        retired = self.db.execute("""SELECT json_extract(e.data,'$.sha256') FROM events e JOIN json_each(?) a ON a.value=e.task
                                      WHERE e.name='gate_attested' AND json_type(e.data,'$.sha256')='text'""",
                                  (json_text(sorted(self.mail.excluded - names)),))
        digests.update(row[0] for row in retired)

    def public_sources(self, refs):
        if not refs:
            return True
        key = tuple(tuple(ref) for ref in refs)
        if key not in self.sources:
            public = False
            try:
                if self.mail.has("ru_evidence") and self.mail.public_refs({"evidence": refs}):
                    # Verify current releases before displaying the references. The full closure was
                    # filtered before any evidence source is opened.
                    self.evidence.check(refs, verify=True)
                    public = True
            except SOURCE_ERRORS:
                pass
            self.sources[key] = public
        return self.sources[key]

    def node(self, experiment, *, public):
        node = (self.db.execute("SELECT * FROM ru_experiments WHERE id=?", (experiment,)).fetchone()
                if self.discovery.ready() else None)
        require(node is not None and (not public or self.mail.public_task(node["task"])), "goal experiment is unavailable")
        return node, json.loads(node["body"])

    def exact_binding(self, node, body, frozen, candidate):
        goal = json.loads(frozen["body"])
        require(body.get("goal") == {"id": frozen["id"], "revision": frozen["revision"],
                                    "candidate": candidate, "cohort": goal["protocol"]["cohort"]},
                "experiment does not bind the frozen goal revision, candidate and cohort")
        require(node["digest"] == fingerprint([self.scope, node["question"], node["id"], node["task"], node["parent"], body]),
                "experiment protocol digest changed")
        return goal["protocol"]

    def verdict(self, node, body):
        return self.discovery.verdict(node, body, self.rows, self.gates, authorize=False)

    def measure(self, node, body, evaluation, verdict, *, holdout=None):
        from research_graph_evidence import read_bytes

        row = self.rows[node["task"]]
        result = row["result"]
        acceptance = self.gates.get((row["id"], "acceptance"))
        require(row["state"] == "succeeded" and verdict["state"] in PASSING and acceptance is not None,
                "experiment needs a current passing scientific acceptance")
        require(acceptance["science_protocol"] == node["digest"] and acceptance["completion"] == fingerprint(result),
                "scientific acceptance does not bind the exact execution")
        gate = acceptance.get("revision")
        origin = self.db.execute("SELECT data FROM events WHERE seq=? AND task=? AND name='gate_attested'",
                                 (gate, row["id"])).fetchone()
        require(origin is not None and json.loads(origin[0]) == {"kind": "acceptance", "sha256": acceptance["sha256"]},
                "committed acceptance revision is unavailable")
        task_revision = self.task_revision(row["id"])
        require(result.get("task_revision", 1) == task_revision, "accepted execution is from an earlier task revision")
        paths = [path for path in row["spec"]["artifacts"] if PurePosixPath(path).name == evaluation["artifact"]]
        require(len(paths) == 1, "task must declare exactly one artifact with the frozen score basename")
        path = paths[0]
        checksum = digest(result["artifacts"].get(path), "completed score artifact")
        raw = read_bytes(self.store.project, path, MAX_METRIC)
        require(sha256(raw).hexdigest() == checksum, "score artifact bytes changed")
        data = json.loads(raw, object_pairs_hook=unique_object)
        keys(data, "metric cohort correct total", "accuracy artifact")
        cohort = evaluation["cohort"] if holdout is None else holdout
        require(data.get("metric") == evaluation["metric"] and data.get("cohort") == cohort,
                "score artifact does not use the frozen evaluation metric and cohort")
        total = bounded_int(data.get("total"), 1, MAX_COUNT, "total")
        correct = bounded_int(data.get("correct"), 0, total, "correct")
        require(holdout is not None or evaluation.get("total", total) == total, "score total differs from the frozen cohort total")
        score = {"experiment": node["id"], "task": row["id"], "candidate": body["goal"]["candidate"],
                 "revision": body["goal"]["revision"], "cohort": cohort, "correct": correct, "total": total,
                 "accuracy": str(Fraction(correct, total)), "protocol": node["digest"],
                 "acceptance": fingerprint([acceptance["completion"], acceptance["path"], acceptance["sha256"]]),
                 "artifact": path, "sha256": checksum}
        if "mode" in body:
            score["mode"] = body["mode"]
        return {"gate": gate, "taskRevision": task_revision, "completion": acceptance["completion"],
                "verdict": fingerprint(verdict), "review": {"path": acceptance["path"], "sha256": acceptance["sha256"]},
                "score": score}

    def queued_blocker(self, task):
        if task["spec"]["kind"] != COLLAB_KIND and not task["approved"]:
            return NEEDS_APPROVAL
        _, error = bindings(self.store, task, self.rows, self.gates, verify=True, authorize=False)
        return (error or self.discovery.admission(task, verify_governance=True)[1]
                or input_error(self.store.project, task["spec"]) or task["reason"])

    def reviewed_deliverable(self, frozen, criterion, name, number):
        from research_graph_evidence import read_bytes

        row = self.rows.get(name)
        require(row is not None and self.mail.public_task(name), "goal task is unavailable")
        result = row["result"] or {}
        require(row["state"] == "succeeded" and result.get("task_revision", 1) == number == self.task_revision(name),
                "goal requires the current successful task revision")
        if self.discovery.ready():
            binding = self.db.execute("SELECT json_extract(body,'$.goal') FROM ru_experiments WHERE task=?", (name,)).fetchone()
            if binding and binding[0] is not None:
                frozen_binding = json.loads(binding[0])
                require("candidate" in frozen_binding or frozen_binding == {"id": frozen["id"], "revision": frozen["revision"]},
                        "experiment does not bind the current qualitative goal revision")
        mark = self.gates.get((name, "acceptance"))
        require(mark is not None, "goal requires a current independent task acceptance")
        current, error = bindings(self.store, row, self.rows, self.gates, verify=True, authorize=False)
        require(not error and current == result["bindings"], "goal task dependency evidence changed")
        dep = {"task": name, "require": "acceptance"}
        require(gate_reason(self.store.project, row, dep, self.gates, verify=True) is None,
                "goal requires a current independent task acceptance")
        kind = "acceptance"
        if mark.get("science_protocol"):
            # The scientific acceptance keeps its frozen schema. A separate operator decision can
            # review the same exact result against a qualitative goal without replacing that acceptance.
            kind = "decision"
            require(gate_reason(self.store.project, row, {**dep, "require": kind}, self.gates) is None,
                    "scientific work also needs a current operator decision for the goal criterion")
        review = self.gates[name, kind]
        gate = review.get("revision")
        event = self.db.execute("SELECT data FROM events WHERE seq=? AND task=? AND name='gate_attested'", (gate, name)).fetchone()
        require(event is not None and json.loads(event[0]) == {"kind": kind, "sha256": review["sha256"]},
                "committed goal review is unavailable")
        raw = read_bytes(self.store.project, review["path"], MAX_REVIEW)
        require(sha256(raw).hexdigest() == review["sha256"], "goal review changed during reading")
        report = json.loads(raw, object_pairs_hook=lambda pairs: unique_object(pairs, source="goal review"))
        keys(report, "goal revision task taskRevision criterion passed witness reason", "goal criterion review")
        require(report.get("goal") == frozen["id"] and revision(report.get("revision")) == frozen["revision"] and
                report.get("task") == name and revision(report.get("taskRevision")) == number and report.get("criterion") == criterion,
                "independent review must bind the exact goal, criterion and task revision")
        require(report.get("passed") is True, "independent review did not pass the written criterion")
        reason = label(report.get("reason"), 1200, "goal review reason")
        witness = report.get("witness")
        keys(witness, "kind path", "goal review witness")
        if witness.get("kind") == "deliverable":
            require("path" not in witness, "a Todo deliverable witness has no path")
            delivered = self.db.execute("SELECT result FROM ru_assignments WHERE task=?", (name,)).fetchone()
            checksum = result.get("deliverable_sha256")
            require(checksum and delivered and delivered[0] is not None and fingerprint(delivered[0]) == checksum,
                    "reviewed Todo deliverable is unavailable")
        else:
            require(witness.get("kind") == "artifact", "select a Todo deliverable or declared artifact as review witness")
            path = relative(witness.get("path"))
            checksum = digest(result["artifacts"].get(path), "reviewed artifact")
        return {"goal": frozen["id"], "revision": frozen["revision"], "task": name, "taskRevision": number,
                "taskSpec": row["digest"], "criterion": fingerprint(criterion), "execution": mark["completion"],
                "witness": {**witness, "sha256": checksum}, "reason": reason,
                "acceptance": mark["revision"], "review": {"authority": "operator", "kind": kind, "event": gate,
                    "path": review["path"], "sha256": review["sha256"]}}


class Goals:
    def __init__(self, store):
        self.store = store
        self.db = store.db

    def _ready(self):
        return self.db.execute("SELECT 1 FROM sqlite_schema WHERE name='ru_goal_revisions' AND type='table'").fetchone() is not None

    def _workflow(self):
        return self.db.execute("SELECT 1 FROM sqlite_schema WHERE name='ru_goal_tasks' AND type='table'").fetchone() is not None

    def current_focus(self, actor):
        if not self._workflow():
            return None
        row = self.db.execute("""SELECT f.goal AS id,f.revision FROM ru_goal_focus f WHERE f.actor=?
            AND f.revision=(SELECT max(revision) FROM ru_goal_revisions WHERE id=f.goal)""", (actor,)).fetchone()
        return dict(row) if row else None

    def _revision(self, name, number=None):
        if number is None:
            return self.db.execute("SELECT * FROM ru_goal_revisions WHERE id=? ORDER BY revision DESC LIMIT 1", (name,)).fetchone()
        return self.db.execute("SELECT * FROM ru_goal_revisions WHERE id=? AND revision=?", (name, number)).fetchone()

    def _candidate(self, name, candidate, number):
        row = self.db.execute("SELECT body FROM ru_goal_candidates WHERE goal=? AND id=? AND revision<=?",
                              (name, candidate, number)).fetchone()
        require(row is not None, "unknown candidate at that goal revision")
        return json.loads(row[0])

    def _finalized(self, name, cohort):
        return self.db.execute("SELECT 1 FROM ru_goal_reveals WHERE goal=? AND development=?", (name, cohort)).fetchone() is not None

    def pending_hold(self, name, number):
        row = self.db.execute("""SELECT id FROM ru_goal_entries WHERE goal=? AND revision=? AND kind='proposal'
            AND applied IS NULL AND json_extract(body,'$.hold')=1 ORDER BY rowid LIMIT 1""", (name, number)).fetchone()
        return {"proposal": row[0], "reason": GOAL_HELD} if row else None

    def execution_blocker(self, binding):
        name, number = binding["id"], binding["revision"]
        active = self._revision(name) if self._ready() else None
        if active is None or active["revision"] != number:
            return "goal revision is no longer current"
        if self.pending_hold(name, number):
            return GOAL_HELD
        return None

    def task_hold(self, task):
        if not self._workflow():
            return None
        linked = self.db.execute("""SELECT l.task_revision FROM ru_goal_tasks l JOIN ru_goal_entries e
            ON e.goal=l.goal AND e.revision=l.revision WHERE l.task=? AND e.kind='proposal' AND e.applied IS NULL
            AND json_extract(e.body,'$.hold')=1
            AND l.revision=(SELECT max(r.revision) FROM ru_goal_revisions r WHERE r.id=l.goal)""", (task,)).fetchall()
        if linked:
            current = Project(self.store).revision(task)
            if any(link[0] == current for link in linked):
                return GOAL_HELD
        return None

    def bind_experiment(self, raw):
        keys(raw, "id revision candidate", "experiment goal binding")
        name, number = ident(raw.get("id")), revision(raw.get("revision"))
        active = self._revision(name) if self._ready() else None
        require(active is not None and active["revision"] == number, "experiment must bind the active goal revision")
        body = json.loads(active["body"])
        if "protocol" not in body:
            require("candidate" not in raw, "qualitative goal bindings do not use candidates")
            return {"id": name, "revision": number}
        candidate = ident(raw.get("candidate"))
        self._candidate(name, candidate, number)
        cohort = body["protocol"]["cohort"]
        require(not self._finalized(name, cohort), "goal cohort is finalized; choose a new development cohort")
        return {"id": name, "revision": number, "candidate": candidate, "cohort": cohort}

    def change(self, actor, operator, operation, data):
        require(self.db.in_transaction and not self.store.read_only, "goal changes require the task ledger write transaction")
        require(isinstance(actor, str) and actor and type(operator) is bool and operator == (actor == "operator"),
                "goal changes require the authenticated project actor")
        require(isinstance(operation, str) and operation in OPERATIONS, "unknown goal operation")
        require(operator or operation != "goal_reveal", "this goal operation requires the operator")
        role = None
        if not operator:
            require(self.store.collaboration, "join the project first")
            participant = self.db.execute("SELECT role FROM ru_participants WHERE id=?", (actor,)).fetchone()
            require(participant is not None, "join the project first")
            role = participant[0]
        keys(data, f"id key {OPERATIONS[operation]}", operation)
        name, request = ident(data.get("id")), ident(data.get("key"))
        signature = fingerprint([operation, data])
        ready = self._ready()
        if ready:
            prior = self.db.execute("SELECT digest,result FROM ru_goal_requests WHERE actor=? AND key=?", (actor, request)).fetchone()
            if prior is not None:
                require(prior["digest"] == signature, "goal request key was already used for a different request")
                cached = json.loads(prior["result"])
                if operation == "goal_score":
                    GoalSnapshot(self.store).node(ident(data.get("experiment")), public=True)
                elif operation == "goal_link":
                    snapshot = GoalSnapshot(self.store)
                    require(snapshot.mail.public_task(cached["task"]), "goal task is unavailable")
                elif operation == "goal_complete":
                    active = self._revision(name)
                    current = self._completion_proof(active, data)
                    require(fingerprint(current) == cached["completion"]["proof"], "goal completion proof is no longer current")
                return cached
        active = self._revision(name) if ready else None
        task = None
        if operation == "goal_create":
            require(active is None, "goal ID is already registered")
            body = {"owner": actor, "nextAction": None, **goal_fields({field: data[field] for field in FIELDS.split() if field in data})}
            goal_definition(body)
            require(operator or body["nextAction"], "declare the goal's next action")
            if not ready:
                for statement in SCHEMA:
                    self.db.execute(statement)
            self.db.execute("INSERT INTO ru_goal_revisions VALUES(?,1,1,?)", (name, json_text(body)))
            result = {"id": name, "revision": 1}
        else:
            require(active is not None, "unknown research goal")
            result = {"id": name, "revision": active["revision"]}
            if operation == "goal_patch":
                result.update(self._patch(active, actor, operator, role == "main", request, data))
            elif operation == "goal_focus":
                require(not operator, "focus a goal from the authenticated project Agent")
                self._expected(active, data)
                self._setup_workflow()
                self.db.execute("INSERT INTO ru_goal_focus VALUES(?,?,?) ON CONFLICT(actor) DO UPDATE "
                                "SET goal=excluded.goal,revision=excluded.revision", (actor, name, active["revision"]))
            elif operation == "goal_link":
                result.update(self._link(active, actor, operator or role == "main", data))
            elif operation == "goal_complete":
                proof = self._completion_proof(active, data)
                task = proof["task"]
                self.db.execute("INSERT INTO ru_goal_completions VALUES(?,?,?,?,?,?) ON CONFLICT DO NOTHING",
                                (name, active["revision"], task, proof["taskRevision"], proof["review"]["event"], json_text(proof)))
                result["completion"] = self._proof_receipt(proof)
            elif operation == "goal_candidate":
                require("protocol" in json.loads(active["body"]), "candidates belong to accuracy goals; link Todo work to this goal")
                result.update(self._add_candidate(active, actor, data))
            elif operation == "goal_note":
                result.update(self._note(active, actor, request, data))
            else:
                require("protocol" in json.loads(active["body"]), "scoring and sealed reveal require an accuracy goal")
                scored, task = self._score(active, data, reveal=operation == "goal_reveal")
                result.update(scored)
        self.db.execute("INSERT INTO ru_goal_requests VALUES(?,?,?,?)", (actor, request, signature, json_text(result)))
        audit = {"goal": name, "actor": actor, "revision": result["revision"]}
        if operation == "goal_complete":
            audit["completion"] = result["completion"]
        if operation == "goal_patch" and "proposal" in result:
            audit.update({field: result[field] for field in ("proposal", "status", "hold", "reason") if field in result})
        if operation != "goal_link":
            self.store.event(task, operation, audit)
        return result

    @staticmethod
    def _expected(active, data):
        require(active is not None and revision(data.get("expected")) == active["revision"], "goal revision changed")

    def _setup_workflow(self):
        if not self._workflow():
            for statement in WORKFLOW_SCHEMA:
                self.db.execute(statement)

    def _setup_hold_fences(self):
        self._setup_workflow()
        Discovery(self.store).setup()
        for statement in HOLD_FENCES:
            self.db.execute(statement)

    def _link(self, active, actor, lead, data):
        self._expected(active, data)
        name, number = active["id"], active["revision"]
        task, task_revision = ident(data.get("task")), revision(data.get("taskRevision"))
        snapshot = GoalSnapshot(self.store)
        row = snapshot.rows.get(task)
        require(row is not None and row["state"] != "group" and snapshot.mail.public_task(task), "goal task is unavailable")
        metadata = snapshot.work_metadata().get(task, {})
        require(lead or any(metadata.get(field) == actor for field in ("creator", "owner", "assignee")),
                "only the task creator, owner, assignee or project lead may link this work")
        require(snapshot.task_revision(task) == task_revision, "task revision changed")
        self._setup_workflow()
        link = (name, number, task, task_revision)
        require(not self.db.execute("SELECT 1 FROM ru_goal_tasks WHERE goal=? AND revision=? AND task=? AND task_revision=?", link).fetchone(),
                "task revision is already linked to this goal revision")
        result = {"task": task, "taskRevision": task_revision}
        if "assign" in data:
            assign = data["assign"]
            keys(assign, "fence to", "goal task assignment")
            require(metadata, "only existing Todo work can be assigned to a collaborator")
            result["assignment"] = Project(self.store).assign(actor, lead, {**assign, "task": task, "expected": task_revision})
        event = self.store.event(task, "goal_link", {"goal": name, "revision": number, "taskRevision": task_revision, "actor": actor})
        self.db.execute("INSERT INTO ru_goal_tasks VALUES(?,?,?,?,?)", (*link, event))
        return result

    def _completion_proof(self, active, data):
        self._expected(active, data)
        require(not self.pending_hold(active["id"], active["revision"]), GOAL_HELD)
        criterion = json.loads(active["body"]).get("criterion")
        require(criterion is not None, "accuracy goals complete through the released sealed evaluation")
        task, task_revision = ident(data.get("task")), revision(data.get("taskRevision"))
        require(self._workflow() and self.db.execute("SELECT 1 FROM ru_goal_tasks WHERE goal=? AND revision=? AND task=? AND task_revision=?",
                (active["id"], active["revision"], task, task_revision)).fetchone(),
                "link the exact task revision to the current goal first")
        try:
            return GoalSnapshot(self.store).reviewed_deliverable(active, criterion, task, task_revision)
        except TaskError:
            raise
        except SOURCE_ERRORS as error:
            raise TaskError("current independent goal review is unavailable") from error

    @staticmethod
    def _proof_receipt(proof):
        return {"task": proof["task"], "taskRevision": proof["taskRevision"], "witness": proof["witness"],
                "review": proof["review"], "proof": fingerprint(proof)}

    def _sources(self, data):
        refs = message_refs({"evidence": data.get("sources", [])}).get("evidence", [])
        require(not refs or GoalSnapshot(self.store).public_sources(refs), "goal sources are unavailable")
        return refs

    def _patch(self, active, actor, operator, main, request, data):
        name, number = active["id"], active["revision"]
        self._expected(active, data)
        body = json.loads(active["body"])
        reason = label(data["reason"], 320, "goal edit reason") if "reason" in data else None
        hold, dismiss = data.get("hold", False), data.get("dismiss", False)
        require(type(hold) is bool and type(dismiss) is bool, "goal hold and dismiss must be Boolean")
        pending = self.pending_hold(name, number)
        proposal = None
        if "proposal" in data:
            require(operator and "changes" not in data and "sources" not in data and "hold" not in data,
                    "only the operator may apply or dismiss an exact goal proposal")
            proposal = digest(data["proposal"], "goal proposal ID")
            row = self.db.execute("SELECT revision,body,applied FROM ru_goal_entries WHERE id=? AND goal=? AND kind='proposal'",
                                  (proposal, name)).fetchone()
            require(row is not None and row["revision"] == number and row["applied"] is None, "goal proposal is unavailable or stale")
            if dismiss:
                self.db.execute("UPDATE ru_goal_entries SET applied=? WHERE id=?", (DISMISSED, proposal))
                return {"proposal": proposal, "status": "dismissed", **({"reason": reason} if reason is not None else {})}
            item = json.loads(row["body"])
            self._sources(item)
            changes = item["changes"]
        else:
            require("dismiss" not in data, "dismiss requires an exact goal proposal")
            changes = goal_fields(data.get("changes"))
            goal_definition({**body, **changes})
            require(changes, "provide at least one goal change")
            sources = self._sources(data)
            if hold:
                require(operator or main, "only the operator or project main may place a user-directed goal hold")
                require(not pending, "resolve the pending goal hold before placing another")
                require(any(field in MATERIAL_FIELDS and value != body.get(field) for field, value in changes.items()),
                        "a goal hold requires a material criterion or evaluation change")
            if hold or not operator:
                entry = fingerprint(["goal proposal", actor, request])
                proposal_body = {"actor": actor, "changes": changes, "sources": sources, "reason": reason}
                if hold:
                    self._setup_hold_fences()
                    proposal_body["hold"] = True
                self.db.execute("INSERT INTO ru_goal_entries VALUES(?,?,?,'proposal',?,NULL)", (entry, name, number, json_text(proposal_body)))
                return {"proposal": entry, "status": "pending", **({"hold": True} if hold else {})}
        updated = {**body, **changes}
        require(not pending or pending["proposal"] == proposal, GOAL_HELD)
        if proposal is not None:
            goal_definition(updated)
        require(updated != body, "goal fields are unchanged")
        before, after = body.get("protocol"), updated.get("protocol")
        if after is not None and (before != after or body["target"] != updated["target"]):
            require(not self._finalized(name, after["cohort"]), "goal cohort is finalized; choose a new development cohort")
        new = bounded_int(number + 1, 1, MAX_REVISION, "next goal revision")
        epoch = new if before != after else active["epoch"]
        if proposal is not None:
            self.db.execute("UPDATE ru_goal_entries SET applied=? WHERE id=?", (new, proposal))
        self.db.execute("INSERT INTO ru_goal_revisions VALUES(?,?,?,?)", (name, new, epoch, json_text(updated)))
        return {"revision": new, **({"proposal": proposal, "status": "applied"} if proposal else {}),
                **({"reason": reason} if reason is not None else {})}

    def _add_candidate(self, active, actor, data):
        name, number = active["id"], active["revision"]
        if "expected" in data:
            require(revision(data["expected"]) == number, "goal revision changed")
        candidate = ident(data.get("candidate"))
        baseline = data.get("baseline", False)
        require(type(baseline) is bool, "baseline must be Boolean")
        require(not self.db.execute("SELECT 1 FROM ru_goal_candidates WHERE goal=? AND id=?", (name, candidate)).fetchone(),
                "candidate is already registered")
        if baseline:
            require(not self.db.execute("SELECT 1 FROM ru_goal_candidates WHERE goal=? AND json_extract(body,'$.baseline')=1",
                                        (name,)).fetchone(), "goal already has a baseline candidate")
        metadata = goal_fields({key: data[key] for key in ("owner", "nextAction") if key in data})
        body = {"title": label(data.get("title", candidate), 120, "candidate title"), "owner": actor, "nextAction": None,
                "baseline": baseline, **metadata}
        self.db.execute("INSERT INTO ru_goal_candidates VALUES(?,?,?,?)", (name, number, candidate, json_text(body)))
        return {"candidate": candidate}

    def _note(self, active, actor, request, data):
        name, number = active["id"], active["revision"]
        text = data.get("text")
        require(isinstance(text, str) and 0 < len(text) <= 2000 and text.strip() and
                all(c.isprintable() or c in "\r\n\t" for c in text), "invalid goal note text")
        candidate = ident(data["candidate"]) if "candidate" in data else None
        if candidate is not None:
            self._candidate(name, candidate, number)
        body = {"actor": actor, "candidate": candidate, "text": text, "sources": self._sources(data)}
        if "fromNetwork" in data:
            body["networkSource"] = self._network_source(actor, data["fromNetwork"])
        entry = fingerprint(["goal note", actor, request])
        self.db.execute("INSERT INTO ru_goal_entries VALUES(?,?,?,'note',?,NULL)", (entry, name, number, json_text(body)))
        return {"note": entry}

    def _network_source(self, actor, message):
        from research_network import Network

        session = self.db.execute("SELECT session FROM ru_participants WHERE id=?", (actor,)).fetchone()
        require(self.store.network_path is not None and session is not None, "use the receiving project Agent to cite network mail")
        with Network(self.store.network_path, self.store.project, self.store.knowledge_path, read_only=True) as network, network.transaction():
            return network.message_action_source(session[0], message)

    def _score(self, active, data, *, reveal):
        name = active["id"]
        experiment = ident(data.get("experiment"))
        snapshot = GoalSnapshot(self.store)
        node, body = snapshot.node(experiment, public=not reveal)
        binding = body.get("goal", {})
        require(binding.get("id") == name, "experiment is not registered for this goal")
        number, candidate = revision(binding.get("revision")), ident(binding.get("candidate"))
        if reveal:
            require(revision(data.get("revision")) == number and ident(data.get("candidate")) == candidate,
                    "reveal must identify the exact frozen goal revision and candidate")
        frozen = self._revision(name, number)
        require(frozen is not None, "frozen goal revision is unavailable")
        self._candidate(name, candidate, number)
        evaluation = snapshot.exact_binding(node, body, frozen, candidate)
        custodian = body.get("custodian")
        cohort = evaluation["cohort"]
        holdout = None
        if reveal:
            require(not self.pending_hold(name, active["revision"]), GOAL_HELD)
            current_goal, frozen_goal = json.loads(active["body"]), json.loads(frozen["body"])
            if current_goal["protocol"]["cohort"] == cohort:
                require(active["epoch"] == frozen["epoch"] and current_goal["target"] == frozen_goal["target"],
                        "sealed release requires the current goal evaluation for this cohort")
            require(custodian is not None, "reveal requires a signed sealed evaluation")
            holdout = digest(custodian["casesSha256"], "sealed cohort")
            require(holdout != cohort, "holdout must use a separate cohort from development")
            require(not self._finalized(name, cohort) and not self.db.execute(
                "SELECT 1 FROM ru_goal_reveals WHERE holdout=?", (holdout,)).fetchone(), "goal cohort is already finalized")
        try:
            verdict = snapshot.verdict(node, body)
            if reveal:
                require(verdict.get("authority") == "signed_custodian", "reveal requires a current signed custodian acceptance")
            proof = snapshot.measure(node, body, evaluation, verdict, holdout=holdout)
        except TaskError:
            raise
        except SOURCE_ERRORS as error:
            raise TaskError("current score artifact or acceptance is unavailable") from error
        score = proof["score"]
        if reveal:
            disclosure = {key: score[key] for key in ("experiment", "candidate", "revision", "cohort", "correct", "total", "accuracy")}
            disclosure.update(metric=evaluation["metric"], target=frozen_goal["target"], proof=fingerprint(proof))
            self.db.execute("INSERT INTO ru_goal_reveals VALUES(?,?,?,?,?,?,?)",
                            (name, number, frozen["epoch"], cohort, holdout, json_text(disclosure), json_text(proof)))
            return {"revision": number, "reveal": disclosure}, None
        total = evaluation.get("total")
        if total is None:
            total = self._observed_total(frozen, snapshot, score)
        require(total == score["total"], "score total differs from this development cohort")
        self.db.execute("INSERT INTO ru_goal_scores VALUES(?,?,?,?,?) ON CONFLICT DO NOTHING",
                        (name, number, experiment, proof["gate"], json_text(proof)))
        return {"revision": number, "candidate": candidate, "experiment": experiment, "scored": True}, node["task"]

    def view(self, data, *, compact=False, actor=None):
        keys(data, "id after revision detail share", "goal view")
        share = data.get("share", False)
        require(type(share) is bool, "goal share must be Boolean")
        if share:
            keys(data, "id revision share", "shareable goal")
            name, number = ident(data.get("id")), revision(data.get("revision"))
            with nullcontext() if self.db.in_transaction else read_snapshot(self.store):
                active = self._revision(name) if self._ready() else None
                require(active is not None and active["revision"] == number, "share requires the current goal revision")
                body = json.loads(active["body"])
                return {"id": name, "revision": number, "title": body["title"], "criterion": goal_criterion(body)}
        detail = data.get("detail", not compact)
        require(type(detail) is bool, "goal detail must be Boolean")
        name = ident(data["id"]) if "id" in data else None
        number = revision(data["revision"]) if "revision" in data else None
        require(name is not None or number is None, "select a goal when requesting a revision")
        after = digest(data["after"], "goal view cursor") if "after" in data else None
        with nullcontext() if self.db.in_transaction else read_snapshot(self.store):
            focus = self.current_focus(actor) if actor is not None else None
            selection = {"focus": focus} if actor is not None else {}
            goals = []
            if self._ready():
                selections = (self.db.execute("SELECT id,max(revision) FROM ru_goal_revisions GROUP BY id ORDER BY id").fetchall()
                              if name is None else self.db.execute("SELECT id,max(revision) FROM ru_goal_revisions "
                                                                  "WHERE id=? GROUP BY id", (name,)).fetchall())
                if selections:
                    snapshot = GoalSnapshot(self.store)
                    for goal, active in selections:
                        frozen = self._revision(goal, number or active)
                        if frozen is not None:
                            goals.append(self._project(frozen, active, snapshot, detail=detail))
            # Scope the cursor to the public projection; protected tasks and unpublished work never participate.
            cursor = fingerprint(["research-goals/v2", str(self.store.project), name, number, detail, focus, goals])
            if after == cursor:
                return {"goals": [], "cursor": cursor, "unchanged": True, **selection}
            return {"goals": goals, "cursor": cursor, **selection}

    @staticmethod
    def _brief(result, candidates):
        review = [item for item in candidates if item["funnel"]["awaitingReview"]]
        training = [item for item in candidates if item["pendingTrain"]]
        running = [item for item in candidates if item["funnel"]["running"]]
        result["counts"] = {"candidates": len(candidates), "training": len(training), "running": len(running), "review": len(review)}
        next_items = {item["id"]: item for item in [*review, *training, *running]}
        result["nextCandidates"] = [{"id": item["id"], "owner": item["owner"], "nextAction": item["nextAction"],
                                     "pendingTrain": item["pendingTrain"], "blockers": item["blockers"][:1]}
                                    for item in list(next_items.values())[:3]]
        return result

    def _linked_work(self, frozen, active, body, snapshot, *, hold):
        if not self._workflow():
            return [], None, False
        # Include old links for audit, but evaluate proof only against exact current revisions.
        name, number = frozen["id"], frozen["revision"]
        links, completion = [], None
        criterion = body.get("criterion")
        recorded = {}
        if criterion and number == active and not hold:
            recorded = {row["review"]: row for row in self.db.execute(
                "SELECT review,task,proof FROM ru_goal_completions WHERE goal=? AND revision=?", (name, number))}
        for link in self.db.execute("""SELECT revision,task,task_revision FROM ru_goal_tasks
            WHERE goal=? AND revision<=? ORDER BY revision DESC,event DESC""", (name, number)):
            task = link["task"]
            if not snapshot.mail.public_task(task):
                continue
            row = snapshot.rows[task]
            metadata = snapshot.work_metadata().get(task, {})
            latest = metadata.get("revision", 1)
            status = row["state"]
            if link["revision"] != active or link["task_revision"] != latest:
                status = "stale"
            elif hold and status in ("queued", "succeeded"):
                status = "held"
            elif criterion and status == "succeeded":
                status = "awaiting_review"
                try:
                    proof = snapshot.reviewed_deliverable(frozen, criterion, task, latest)
                except SOURCE_ERRORS:
                    pass
                else:
                    review = proof["review"]["event"]
                    status = "ready"
                    if review in recorded and recorded[review]["proof"] == json_text(proof):
                        status = "complete"
                        if completion is None or review > completion["review"]["event"]:
                            completion = self._proof_receipt(proof)
            links.append({"task": task, "title": row["spec"]["title"], "goalRevision": link["revision"],
                          "taskRevision": link["task_revision"], "currentTaskRevision": latest,
                          "state": row["state"], "status": status,
                          "owner": metadata.get("owner"), "assignee": metadata.get("assignee")})
        # Audit rows for protected work must not affect the public status or cursor.
        invalid = completion is None and any(snapshot.mail.public_task(row["task"]) for row in recorded.values())
        return links, completion, invalid

    def _project(self, frozen, active, snapshot, *, detail):
        name, number, epoch = frozen["id"], frozen["revision"], frozen["epoch"]
        body = json.loads(frozen["body"])
        candidates = {}
        for row in self.db.execute("SELECT id,body FROM ru_goal_candidates WHERE goal=? AND revision<=? ORDER BY id", (name, number)):
            candidates[row["id"]] = {"id": row["id"], **json.loads(row["body"]), "funnel": dict.fromkeys(FUNNEL, 0), "blockers": []}
            if detail:
                candidates[row["id"]]["experiments"] = []
        scores = self._development(frozen, snapshot, candidates, detail=detail) if candidates and snapshot.discovery.ready() else []
        by_candidate = defaultdict(list) if detail else None
        baseline, best, breakthroughs = None, None, []
        for _, score in scores:
            if by_candidate is not None:
                by_candidate[score["candidate"]].append(score)
            if baseline is None and candidates[score["candidate"]]["baseline"]:
                baseline = score
            if best is None or accuracy(score) > accuracy(best):
                if detail and best is not None:
                    breakthroughs.append({"score": score, "previous": best["experiment"], "improvement": str(accuracy(score) - accuracy(best))})
                best = score
        for candidate in candidates.values():
            funnel = candidate["funnel"]
            pending = None
            if not funnel["running"] and not funnel["succeeded"]:
                action = ("Run the registered training experiment" if funnel["queued"] else "Register a training experiment")
                pending = {"owner": candidate["owner"] or body["owner"], "nextAction": candidate["nextAction"] or action}
            candidate["pendingTrain"] = pending
            if by_candidate is not None:
                measured = by_candidate[candidate["id"]]
                candidate.update(best=max(measured, key=accuracy, default=None), latest=measured[-1] if measured else None)
        quantitative = "protocol" in body
        hold = self.pending_hold(name, number) if number == active else None
        links, completion, invalid = self._linked_work(frozen, active, body, snapshot, hold=hold)
        reveals = [json.loads(row[0]) for row in self.db.execute("SELECT disclosure FROM ru_goal_reveals WHERE goal=? AND epoch=?"
                   " AND revision<=? ORDER BY revision", (name, epoch, number))] if quantitative else []
        status = "open"
        if number != active:
            status = "superseded"
        elif hold:
            status = "held"
        elif completion or any(score["target"] == body["target"] and accuracy(score) >= Fraction(body["target"]) for score in reveals):
            status = "complete"
        elif any(link["status"] == "ready" for link in links):
            status = "ready"
        elif invalid:
            status = "proof_invalid"
        elif any(link["status"] == "awaiting_review" for link in links):
            status = "awaiting_review"
        result = {"id": name, "revision": number, **body, "kind": "accuracy" if quantitative else "deliverable",
                  "criterion": goal_criterion(body), "status": status, "links": links if detail else links[:8],
                  "completion": completion, "baseline": baseline,
                  "development": {"best": best, "latest": scores[-1][1] if scores else None,
                                  "distance": str(max(Fraction(0), Fraction(body["target"]) - accuracy(best))) if best else None,
                                  "deltaFromBaseline": str(accuracy(best) - accuracy(baseline)) if best and baseline else None}}
        if hold:
            result["hold"] = hold
        if not detail:
            return self._brief(result, candidates.values())
        notes, proposals = [], []
        for row in self.db.execute("SELECT * FROM ru_goal_entries WHERE goal=? AND revision<=? ORDER BY rowid", (name, number)):
            item = json.loads(row["body"])
            if not snapshot.public_sources(item["sources"]):
                if hold and row["id"] == hold["proposal"]:
                    proposals.append({"id": row["id"], "expected": row["revision"], "actor": item["actor"], "changes": {},
                                      "reason": "Goal proposal sources are unavailable", "hold": True, "status": "pending"})
                continue
            if row["kind"] == "note":
                if source := item.get("networkSource"):
                    try:
                        if self._network_source(item["actor"], source["message"]) != source:
                            continue
                    except SOURCE_ERRORS:
                        continue
                notes.append({"id": row["id"], "revision": row["revision"], **item})
            else:
                applied = row["applied"]
                status = ("dismissed" if applied == DISMISSED else "applied" if applied is not None else
                          "pending" if row["revision"] == active else "stale")
                proposals.append({"id": row["id"], "expected": row["revision"], **item, "status": status,
                                  **({"appliedRevision": applied} if status == "applied" else {})})
        return {**result, "activeRevision": active,
                "candidates": list(candidates.values()), "notes": notes, "proposals": proposals,
                "breakthroughs": breakthroughs, "reveals": reveals}

    def _experiments(self, frozen, snapshot):
        name, number, epoch = frozen["id"], frozen["revision"], frozen["epoch"]
        revisions = {row["revision"]: row for row in self.db.execute(
            "SELECT * FROM ru_goal_revisions WHERE id=? AND epoch=? AND revision<=?", (name, epoch, number))}
        nodes = self.db.execute("""SELECT e.* FROM ru_experiments e JOIN tasks t ON e.task=t.id
            WHERE json_extract(e.body,'$.goal.id')=? ORDER BY json_extract(e.body,'$.goal.revision'),t.stopped,e.id""", (name,))
        for node in nodes:
            if not snapshot.mail.public_task(node["task"]):
                continue
            body = json.loads(node["body"])
            if (bound := revisions.get(body["goal"]["revision"])) is not None:
                yield node, body, bound

    def _observed_total(self, frozen, snapshot, requested):
        # The first current accepted development result fixes the comparable sample size for this view.
        # Older goal revisions take precedence, so a later revision cannot change their comparison.
        for node, body, bound in self._experiments(frozen, snapshot):
            if node["id"] == requested["experiment"]:
                break
            if snapshot.rows[node["task"]]["state"] != "succeeded":
                continue
            try:
                candidate = body["goal"]["candidate"]
                self._candidate(bound["id"], candidate, bound["revision"])
                evaluation = snapshot.exact_binding(node, body, bound, candidate)
                verdict = snapshot.verdict(node, body)
                if verdict["state"] in PASSING:
                    return snapshot.measure(node, body, evaluation, verdict)["score"]["total"]
            except SOURCE_ERRORS:
                continue
        return requested["total"]

    def _development(self, frozen, snapshot, candidates, *, detail):
        scores = []
        comparable_total = None
        for node, body, bound in self._experiments(frozen, snapshot):
            candidate = candidates.get(body["goal"].get("candidate"))
            if candidate is None:
                continue
            try:
                evaluation = snapshot.exact_binding(node, body, bound, candidate["id"])
            except SOURCE_ERRORS:
                continue
            task = snapshot.rows[node["task"]]
            funnel = candidate["funnel"]
            funnel["registered"] += 1
            state, blocker = task["state"], None
            status, score = "blocked", None
            try:
                if state == "queued":
                    funnel["queued"] += 1
                    # Compact reads return only the first blocker per candidate.
                    if detail or not candidate["blockers"]:
                        blocker = snapshot.queued_blocker(task)
                    status = "awaiting_approval" if blocker == NEEDS_APPROVAL else "blocked" if blocker else "queued"
                elif state in RUNNING:
                    funnel["running"] += 1
                    status = "running"
                elif state == "succeeded":
                    funnel["succeeded"] += 1
                    verdict = snapshot.verdict(node, body)
                    if verdict["state"] in PASSING:
                        funnel["accepted"] += 1
                        measured = snapshot.measure(node, body, evaluation, verdict)["score"]
                        if comparable_total is not None and comparable_total != measured["total"]:
                            blocker = "score total differs from this development cohort"
                        else:
                            status, score = "scored", measured
                            comparable_total = score["total"]
                            scores.append((task["stopped"] or 0, score))
                            funnel["scored"] += 1
                    else:
                        if verdict["state"] == "awaiting_scientific_review":
                            status = "awaiting_scientific_review"
                            funnel["awaitingReview"] += 1
                        blocker = verdict.get("reason") or verdict.get("failure") or verdict["state"].replace("_", " ")
                else:
                    status = "failed"
                    funnel["failed"] += 1
                    blocker = task["reason"] or f"task is {state}"
            except TaskError as error:
                blocker = str(error)
            except SOURCE_ERRORS:
                blocker = "current experiment evidence or accuracy artifact is unavailable"
            if blocker:
                funnel["blocked"] += 1
                if detail or not candidate["blockers"]:
                    candidate["blockers"].append({"experiment": node["id"], "task": task["id"], "reason": blocker})
            if detail:
                run = {"id": node["id"], "task": task["id"], "mode": body.get("mode", LEGACY_MODE),
                       "revision": bound["revision"], "status": status, "blocker": blocker}
                if score is not None:
                    run["score"] = score
                candidate["experiments"].append(run)
        scores.sort(key=lambda item: (item[0], item[1]["experiment"]))
        return scores


def read_goal(store, origin, data):
    with nullcontext() if store.db.in_transaction else read_snapshot(store):
        project = Project(store)
        require(project.ready, "join the project first")
        actor, _ = project.participant(origin, join=False)
        return Goals(store).view(data, compact=True, actor=actor)


def accuracy(score):
    return Fraction(score["correct"], score["total"])
