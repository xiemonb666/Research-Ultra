"""Local Research Ultra contribution index. Authoritative records stay in their stores."""

import argparse
import json
import math
import os
import re
import sqlite3
import sys
from collections import Counter, defaultdict
from contextlib import ExitStack, closing, contextmanager
from datetime import date, datetime, timezone
from hashlib import sha256
from pathlib import Path

import harness_operations
from impact_contrast import Contrasts
from release_health import PHASES as HEALTH_PHASES, journal as health_journal
from scientific_discovery import Discovery
from task_protocol import (STATE_DIR, Store, artifact_inventory, bindings, fingerprint, gate_reason,
                           input_error, json_text, receipt_seal, require)

SCHEMA = 1
MAX_BATCH = 256
MAX_READ = 256
MAX_STDIN = 1024 * 1024
MAX_TIME = 253402300799  # Last whole second representable in the UTC date facet.
ID = re.compile(r"[a-zA-Z0-9_.:@/+\-]{1,384}\Z")
AUDIT_ID = re.compile(r"ledger:([1-9][0-9]{0,18})\Z")
NETWORK_ID = re.compile(r"network:([1-9][0-9]{0,18})\Z")
COMMITTED_SOURCES = ("ledger", "network", "harness")
MEASURES = ("input", "cache_read", "cache_write", "output", "latency_ms", "reference_cost")
REQUIRED = ("id", "at", "module", "operation", "phase", "session", "actor", "role", "depth", "source", "locator", "coverage")
OPTIONAL = ("model", "effort", "task", "usage")
EVENT_FIELDS = REQUIRED + OPTIONAL
EFFECTS = ("positive", "negative", "none", "unknown")
ROLES = ("primary", "enabling", "corrective", "collaborative", "infrastructure", "uncertain")
MODEL_PHASES = ("prepared", "headers", "http_failed", "metered", "retry")
FINISH = frozenset(("research_task_finish", "succeeded"))
ATTEMPT_START = ("admitted", "external_adopted")
RESOURCE = frozenset((*ATTEMPT_START, "spawned", "supervisor_started", "supervisor_stopped", "gpu_deferred",
                      "research_step_deferred", "blocked", "succeeded", "failed", "timeout", "interrupted", "uncertain",
                      "invalid_evidence", "launch_failed"))
TODO = frozenset(("registered", "approved", "approval_withdrawn", "native_todo_created", "research_task_defined",
                  "research_task_revised", "research_task_reopened", "research_task_assigned", "research_task_claimed",
                  "research_task_transfer", "research_task_release", "research_task_cancel", "research_task_finish",
                  "research_task_parked", "research_result_invalidated"))
DURABLE = {
    "collaboration_opened": "collaboration", "collaborator_joined": "agent", "research_network_bound": "collaboration",
    "message_committed": "communication", "messages_acknowledged": "communication", "mail_subscribe": "communication",
    "mail_unsubscribe": "communication", "knowledge_linked": "knowledge", "knowledge_bound": "knowledge",
    "evidence_published": "knowledge", "evidence_retired": "knowledge", "science_question_registered": "discovery",
    "science_experiment_registered": "discovery", "science_step_selected": "discovery", "harness_enrolled": "harness_outer",
    "harness_arm_staged": "harness_inner", "harness_transfer_staged": "harness_outer", "harness_step_selected": "harness_outer",
    "recovered_without_replay": "recovery", "context_checkpoint": "carry",
}
DDL = (
    """CREATE TABLE meta(scope TEXT NOT NULL, cursor INTEGER NOT NULL, synced_at REAL,
         network_key TEXT, network_project TEXT, network_cursor INTEGER NOT NULL DEFAULT 0)""",
    """CREATE TABLE events(id TEXT PRIMARY KEY, at REAL NOT NULL, module TEXT NOT NULL, operation TEXT NOT NULL,
         phase TEXT NOT NULL, session TEXT, actor TEXT, role TEXT, depth INTEGER, source TEXT NOT NULL,
         locator TEXT NOT NULL, coverage TEXT NOT NULL, model TEXT, effort TEXT, task TEXT, usage TEXT,
         release TEXT NOT NULL, metadata TEXT, digest TEXT NOT NULL) WITHOUT ROWID""",
    "CREATE INDEX event_time ON events(at DESC,id DESC)",
    "CREATE INDEX event_operation ON events(operation,at DESC,id DESC)",
    "CREATE INDEX event_module ON events(module,at DESC,id DESC)",
    "CREATE TABLE retired(id TEXT PRIMARY KEY, digest TEXT NOT NULL) WITHOUT ROWID",
    "CREATE TABLE outcomes(id TEXT PRIMARY KEY, effect TEXT NOT NULL) WITHOUT ROWID",
    """CREATE TABLE links(outcome TEXT NOT NULL REFERENCES outcomes(id), event TEXT NOT NULL REFERENCES events(id),
         role TEXT NOT NULL, downstream TEXT REFERENCES events(id), review TEXT REFERENCES events(id),
         PRIMARY KEY(outcome,event,role)) WITHOUT ROWID""",
    "CREATE INDEX links_event ON links(event)",
    "CREATE INDEX links_downstream ON links(downstream)",
    "CREATE INDEX links_review ON links(review)",
)


def code(value, limit=384):
    return isinstance(value, str) and len(value) <= limit and ID.fullmatch(value) is not None


def number(value, upper=math.inf):
    return type(value) in (int, float) and 0 <= value <= upper and math.isfinite(value)


def serial(value):
    return type(value) is int and 0 < value < 2**63


def object_json(text):
    value = json.loads(text) if text else None
    return value if isinstance(value, dict) else {}


def native_event(value):
    require(isinstance(value, dict) and set(REQUIRED) <= value.keys() <= set(EVENT_FIELDS), "invalid event fields")
    event = {key: value.get(key) for key in EVENT_FIELDS}
    require(number(event["at"], MAX_TIME), "invalid event timestamp")
    require(type(event["depth"]) is int and 0 <= event["depth"] < 2**31, "invalid agent depth")
    role = event["role"]
    require(isinstance(role, str) and 0 < len(role) <= 80 and role.isprintable(), "invalid agent role")
    for name in ("id", "module", "operation", "phase", "session", "actor", "source", "locator", "coverage"):
        require(code(event[name], 64 if name in ("module", "phase", "source", "coverage") else 384), f"invalid event {name}")
    for name in ("model", "effort", "task"):
        require(event[name] is None or code(event[name], 180), f"invalid event {name}")
    require(event["source"] not in COMMITTED_SOURCES and all(
            event[field].partition(":")[0] not in COMMITTED_SOURCES for field in ("id", "operation", "locator")),
            "ledger identities are reserved for committed observations")
    usage = event["usage"]
    if usage is not None:
        require(event["module"] == "model" and event["phase"] == "metered" and isinstance(usage, dict) and
                usage.keys() <= set(MEASURES), "usage belongs to metered model events")
        require(all(value is None or number(value) for value in usage.values()), "invalid model usage")
        event["usage"] = {name: usage.get(name) for name in MEASURES}
    return event


def read_input():
    data = sys.stdin.buffer.read(MAX_STDIN + 1)
    require(len(data) <= MAX_STDIN, "input exceeds 1 MiB")
    try:
        return json.loads(data)
    except (ValueError, RecursionError):
        raise ValueError("invalid input JSON") from None


@contextmanager
def write_transaction(db):
    db.execute("BEGIN IMMEDIATE")
    with db:
        yield


@contextmanager
def snapshot(project):
    if not (project / STATE_DIR / "state.sqlite").is_file():
        yield None
        return
    with Store(project, read_only=True) as store:
        store.db.execute("BEGIN")
        yield Authority(store)


@contextmanager
def network_source(project):
    configured = os.environ.get("OMP_RU_NETWORK_DB")
    with ExitStack() as stack:
        source = None
        if configured and Path(configured).is_file():
            try:
                from research_network import Network
                bank = stack.enter_context(Network(configured, project, os.environ.get("OMP_RU_KNOWLEDGE_DB"), read_only=True))
                stack.enter_context(bank.transaction())
                if bank.project_id is not None:
                    source = NetworkAuthority(bank)
            except (OSError, ValueError, sqlite3.Error):
                pass  # Optional authority. Its absence is exposed in coverage.
        yield source


@contextmanager
def observation_target(project, database, project_id):
    with network_source(project) as local:
        own = {str(project).casefold(), fingerprint(os.path.normcase(str(project)))}
        if local:
            own.update((local.project, local.project_label))
        else:
            own.add(project.name.casefold())
        if not project_id or project_id.casefold() in own:
            yield project, database, local, None
            return
        require(local is not None, "impact project unavailable or unauthorized")
        target_id = local.bank.project_key(project_id.casefold())
        require(local.bank.allowed(local.project, target_id, "impact"), "impact project unavailable or unauthorized")
        registered = local.db.execute("SELECT path FROM projects WHERE id=?", (target_id,)).fetchone()
        require(registered is not None, "impact project unavailable or unauthorized")
        target = Path(registered[0]).resolve(strict=True)
        scope = sha256(os.path.normcase(str(target)).encode("utf-8")).hexdigest()[:32]
        store = database.parent / f"impact-{scope}.sqlite"
        require(store.is_file() and store.resolve() == store, "impact project unavailable or unauthorized")
        yield target, store, None, project_id.lower()


def committed_event(location, at, module, operation, phase, session, actor, role, depth, task, source, metadata):
    return dict(id=location, at=at, module=module, operation=operation, phase=phase, session=session, actor=actor,
                role=role, depth=depth, source=source, locator=location, coverage="committed", model=None, effort=None,
                task=task, usage=None, metadata=metadata or None)


class NetworkAuthority:
    # A project owns its original activity and its exact deliveries. An addressed
    # event from a peer does not confer their actor's session metadata.
    SCOPE = """FROM events e LEFT JOIN actors a ON a.id=e.actor AND a.project=?
        WHERE (a.id IS NOT NULL OR EXISTS(
            SELECT 1 FROM actors recipient JOIN deliveries d ON d.actor=recipient.id
            WHERE recipient.project=? AND d.event=e.seq
        ) OR (e.kind='project_enrolled' AND json_extract(e.data,'$.project')=?) OR (
            e.kind='grant_changed' AND EXISTS(SELECT 1 FROM json_each(e.data,'$.projects') WHERE value=?)
        ))"""
    FIELDS = """e.seq,e.at,e.kind,e.subject,a.session,a.native,a.role,a.depth,
        CASE WHEN e.kind='request_bound' AND a.id IS NOT NULL THEN json_extract(e.data,'$.task') END AS task"""

    def __init__(self, bank):
        self.bank = bank
        self.db = bank.db
        self.project = bank.project_id
        self.project_label = bank.project_name(self.project)
        self.key = fingerprint([os.path.normcase(str(bank.path)), self.project])
        self.scope = (self.project,) * 4
        self.head = self.db.execute(f"SELECT coalesce(max(e.seq),0) {self.SCOPE}", self.scope).fetchone()[0]

    def project_events(self, cursor):
        for row in self.db.execute(f"SELECT {self.FIELDS} {self.SCOPE} AND e.seq>? ORDER BY e.seq", (*self.scope, cursor)):
            phase, seq, subject = row["kind"], row["seq"], row["subject"]
            if not code(phase, 64):
                continue
            location = f"network:{seq}"
            operation, metadata = location, {}
            if phase == "message":
                message = self.db.execute("SELECT reply_to FROM messages WHERE id=?", (seq,)).fetchone()
                if message is None:
                    continue
                metadata["message"] = seq
                if message["reply_to"] is not None:
                    metadata["reply_to"] = message["reply_to"]
            elif phase == "request" or phase.startswith("request_"):
                request = subject or seq
                operation = f"network:request:{request}"
                metadata["request"] = request
            elif phase.startswith("message_") and subject is not None:
                operation = f"network:{subject}"
                metadata["message"] = subject
            elif subject is not None:
                metadata["subject"] = subject
            module = "communication" if phase in ("message", "ack") or phase.startswith("message_") else "collaboration"
            yield committed_event(location, row["at"], module, operation, phase, row["session"], row["native"],
                                  row["role"], row["depth"], row["task"], "network", metadata)

    def audit(self, location):
        match = NETWORK_ID.fullmatch(location or "")
        if not match or not serial(sequence := int(match[1])):
            return None
        return self.db.execute(f"SELECT {self.FIELDS} {self.SCOPE} AND e.seq=?", (*self.scope, sequence)).fetchone()

    def related(self, source, downstream):
        if source is None or downstream is None or source["seq"] >= downstream["seq"]:
            return False
        first, second = source["kind"], downstream["kind"]
        if second == "ack":
            return downstream["subject"] == source["seq"]
        if first == second == "message":
            row = self.db.execute("SELECT 1 FROM messages WHERE id=? AND reply_to=?",
                                  (downstream["seq"], source["seq"])).fetchone()
            return row is not None
        return first == "request" and second.startswith("request_") and downstream["subject"] == source["seq"]


class Authority:
    def __init__(self, store):
        self.store = store
        self.db = store.db
        self.tables = {row[0] for row in self.db.execute("SELECT name FROM sqlite_schema WHERE type='table'")}
        self.head = self.db.execute("SELECT coalesce(max(seq),0) FROM events").fetchone()[0]
        self.discovery = Discovery(store)
        self._tasks = self._gates = self._excluded = None
        self._completion = {}
        self._operational = None

    @property
    def tasks(self):
        if self._tasks is None:
            self._tasks = self.store.tasks()
        return self._tasks

    @property
    def gates(self):
        if self._gates is None:
            self._gates = self.store.gates()
        return self._gates

    @property
    def excluded(self):
        if self._excluded is None:
            inventory = self.discovery.sealed_inventory()
            self._excluded = self.discovery.development_exclusions(self.tasks, inventory=inventory) if inventory[0] else set()
        return self._excluded

    @property
    def operational(self):
        if self._operational is None:
            try:
                saved = harness_operations.load(self.store, harness_operations.encoded_state(self.store))
                self._operational = ([trial for trial in saved["trials"] if trial["target"] not in self.excluded], saved["discarded"])
            except harness_operations.ERRORS:
                self._operational = ([], None)
        return self._operational

    def operational_events(self):
        for trial in self.operational[0]:
            location = f"harness:{trial['wave']}:{trial['block']}"
            metadata = {key: trial[key] for key in ("wave", "block", "oracle_count", "from_wave") if key in trial}
            yield committed_event(location, trial["at"], "harness_outer", location, trial["outcome"], None, None,
                                  None, None, trial["target"], "harness", metadata)

    def operational_link(self, first, second):
        trials = {f"harness:{trial['wave']}:{trial['block']}": trial for trial in self.operational[0]}
        source, target = trials.get(first), trials.get(second)
        return (source is not None and target is not None and source["outcome"] == "retained" and target["outcome"] == "reused"
                and target["from_wave"] == source["wave"] and target["from_task"] == source["target"])

    def one(self, table, sql, args):
        return self.db.execute(sql, args).fetchone() if table in self.tables else None

    def audit(self, locator):
        match = AUDIT_ID.fullmatch(locator or "")
        if not match or not serial(sequence := int(match[1])):
            return None
        return self.db.execute("SELECT * FROM events WHERE seq=?", (sequence,)).fetchone()

    def message(self, commit, detail):
        if not serial(detail.get("message")):
            return None
        return self.one("ru_messages", "SELECT id,reply_to FROM ru_messages WHERE id=? AND sender=? AND task IS ?",
                        (detail["message"], detail.get("actor"), commit["task"]))

    def acknowledged(self, detail):
        messages = detail.get("messages")
        if not isinstance(messages, list) or not code(detail.get("actor")):
            return []
        return [mid for mid in messages[:24] if serial(mid) and self.one(
            "ru_delivery", "SELECT 1 FROM ru_delivery WHERE message=? AND recipient=? AND ack IS NOT NULL", (mid, detail["actor"]))]

    def revision(self, commit):
        item = self.one("ru_todo_revisions", "SELECT revision,body FROM ru_todo_revisions WHERE task=? AND event<=? "
                        "ORDER BY revision DESC LIMIT 1", (commit["task"], commit["seq"]))
        return (item["revision"], object_json(item["body"])) if item else (1, {})

    def experiment(self, task):
        return self.one("ru_experiments", "SELECT * FROM ru_experiments WHERE task=?", (task,))

    def anchor(self, commit, names):
        marks = ",".join("?" for _ in names)
        row = self.db.execute(f"SELECT seq FROM events WHERE task IS ? AND seq<=? AND name IN ({marks}) ORDER BY seq DESC LIMIT 1",
                              (commit["task"], commit["seq"], *names)).fetchone()
        return row[0] if row else None

    def project(self, commit):
        seq, at, task, phase, raw = commit
        if task in self.excluded:
            return None
        details = object_json(raw)
        location = f"ledger:{seq}"
        module = DURABLE.get(phase)
        operation = location
        metadata = {}
        if phase in TODO:
            module = "todo"
            if phase != "native_todo_created":
                revision, _ = self.revision(commit)
                metadata["task_revision"] = revision
                operation = f"ledger:todo:{task}:{revision}"
        elif phase in RESOURCE or phase == "recovered_without_replay":
            module = module or "resources"
            names = ("supervisor_started",) if task is None else ATTEMPT_START
            prior = self.anchor(commit, names)
            if prior is not None:
                operation = f"ledger:run:{prior}"
        elif phase in ("gate_attested", "gate_revoked"):
            kind = details.get("kind")
            if kind in ("acceptance", "decision", "evidence", "authorization"):
                metadata["gate"] = kind
            experiment = self.experiment(task)
            if experiment is not None and kind in ("acceptance", "evidence"):
                module = "discovery"
            elif self.one("ru_harness_arms", "SELECT 1 FROM ru_harness_arms WHERE task=? LIMIT 1", (task,)):
                module = "harness_inner"
            else:
                module = "todo"
        if module is None:
            return None
        actor = details.get("actor")
        person = self.one("ru_participants", "SELECT session,native,role,depth FROM ru_participants WHERE id=?",
                          (actor,)) if code(actor) else None
        session, role, depth = None, None, None
        if person is not None:
            session, actor, role, depth = person
        elif not code(actor):
            actor = None
        if phase == "message_committed":
            message = self.message(commit, details)
            if message is None:
                return None
            metadata["message"] = message["id"]
            operation = f"ledger:message:{message['id']}"
            if message["reply_to"] is not None:
                metadata["reply_to"] = message["reply_to"]
            refs = self.one("ru_message_refs", "SELECT refs FROM ru_message_refs WHERE message=?", (message["id"],))
            science = object_json(refs[0]).get("science", {}) if refs else {}
            if isinstance(science, dict):
                if "experiment" in science:
                    node = self.one("ru_experiments", "SELECT task,question,digest FROM ru_experiments WHERE id=?",
                                    (science["experiment"],))
                    if node is None or node["task"] in self.excluded or node["digest"] != science.get("protocol"):
                        science = {}
                for field in ("question", "experiment", "hypothesis"):
                    if code(science.get(field), 72):
                        metadata[field] = science[field]
        if phase == "messages_acknowledged":
            if not (acknowledged := self.acknowledged(details)):
                return None
            metadata["messages"] = acknowledged
        if module in ("discovery", "harness_inner", "harness_outer", "knowledge"):
            for field in ("question", "experiment", "episode", "lane", "evidence", "item"):
                if code(details.get(field), 72):
                    metadata[field] = details[field]
            for field in ("version", "source_version"):
                if serial(details.get(field)):
                    metadata[field] = details[field]
        if module == "discovery" and (node := self.experiment(task)) is not None:
            metadata.update(experiment=node["id"], question=node["question"])
        if phase in RESOURCE and number(details.get("elapsed_s")):
            metadata["elapsed_s"] = details["elapsed_s"]
        if phase in ("harness_step_selected", "science_step_selected") and (prior := self.anchor(commit, ATTEMPT_START)):
            operation = f"ledger:run:{prior}"
        return committed_event(location, at, module, operation, phase, session, actor, role, depth, task, "ledger", metadata)

    def completion(self, commit):
        sequence = commit["seq"]
        if sequence not in self._completion:
            self._completion[sequence] = self._current_completion(commit)
        return self._completion[sequence]

    def _current_completion(self, commit):
        task = commit["task"]
        if commit["name"] not in FINISH or task is None or task in self.excluded:
            return None
        row = self.tasks.get(task)
        if not row or row["state"] != "succeeded" or commit["at"] < (row["stopped"] or 0):
            return None
        if self.anchor({"task": task, "seq": self.head}, (*FINISH, "research_task_revised", "research_task_reopened")) != commit["seq"]:
            return None
        result = row["result"]
        if commit["name"] == "research_task_finish":
            meta = object_json(commit["data"])
            if (meta.get("state") != "succeeded" or meta.get("actor") != result.get("actor") or
                    meta.get("fence") != result.get("fence", -1) + 1 or self.revision(commit)[0] != result.get("task_revision", 1)):
                return None
        bound, error = bindings(self.store, row, self.tasks, self.gates, verify=True, authorize=False)
        if error or bound != result["bindings"] or input_error(self.store.project, row["spec"]):
            return None
        if artifact_inventory(self.store.project, row["spec"]) != result["artifacts"] or receipt_seal(self.store.project, row["spec"]) != result["receipt"]:
            return None
        return row

    def related(self, source, downstream):
        if source is None or downstream is None or source["seq"] >= downstream["seq"]:
            return False
        if source["task"] in self.excluded or downstream["task"] in self.excluded:
            return False
        first, second, task = source["name"], downstream["name"], downstream["task"]
        left, right = object_json(source["data"]), object_json(downstream["data"])
        if first == "message_committed" and (message := self.message(source, left)) is not None:
            if second == "message_committed":
                reply = self.message(downstream, right)
                return reply is not None and reply["reply_to"] == message["id"]
            return second == "messages_acknowledged" and message["id"] in self.acknowledged(right)
        if first in ("knowledge_linked", "evidence_published"):
            ref = [left.get("evidence"), left.get("version")]
            if not code(ref[0]) or not serial(ref[1]) or not self.store.collaboration:
                return False
            from research_evidence import Evidence
            refs = []
            if second in ("research_task_defined", "research_task_revised", "research_task_reopened"):
                recorded = self.one("ru_todo_revisions", "SELECT body FROM ru_todo_revisions WHERE task=? AND event=?",
                                    (task, downstream["seq"]))
                refs = object_json(recorded[0]).get("evidence", []) if recorded else []
            elif second == "knowledge_bound":
                refs = right.get("evidence", [])
            elif self.completion(downstream) is not None:
                result = self.tasks[task]["result"]
                refs = result.get("evidence", Evidence(self.store).required(task) if "ru_task_evidence" in self.tables else [])
            if ref in refs:
                Evidence(self.store).check([ref], verify=True)
                return True
            return False
        if first == "science_question_registered" and second == "science_experiment_registered":
            node = self.experiment(task)
            return node is not None and node["question"] == left.get("question") and node["digest"] == right.get("protocol")
        if first == "harness_enrolled" and second == "harness_arm_staged":
            return (left.get("episode") == right.get("episode") and self.one("ru_harness_arms",
                    "SELECT 1 FROM ru_harness_arms WHERE episode=? AND task=? AND lane=?",
                    (left.get("episode"), task, right.get("lane"))) is not None)
        if first == "gate_attested" and second == "harness_step_selected":
            experience = right.get("experience")
            rejection = self.gates.get((source["task"], "evidence"))
            return (isinstance(experience, dict) and experience.get("review_revision") == source["seq"] and
                    experience.get("rejected_task") == source["task"] and left.get("kind") == "evidence" and
                    rejection is not None and rejection.get("revision") == source["seq"] and
                    source["task"] in self.tasks and gate_reason(self.store.project, self.tasks[source["task"]],
                    {"task": source["task"], "require": "evidence"}, self.gates, verify=True) is None)
        if second == "spawned" and first in ATTEMPT_START:
            return source["task"] == task and source["seq"] == self.anchor(downstream, ATTEMPT_START)
        if second not in FINISH or (target := self.completion(downstream)) is None:
            return False
        if first in FINISH and source["task"] != task:
            return (any(dep["task"] == source["task"] for dep in target["spec"]["deps"]) and
                    self.completion(source) is not None)
        if source["task"] != task:
            return False
        if first in ("research_task_claimed", "research_task_transfer") and second == "research_task_finish":
            owner = left.get("owner") if first == "research_task_transfer" else left.get("actor")
            return owner == target["result"].get("actor") and left.get("fence") == target["result"].get("fence")
        if first in ("harness_arm_staged", "harness_transfer_staged"):
            lane = "composition" if first == "harness_transfer_staged" else left.get("lane")
            return self.one("ru_harness_arms", "SELECT 1 FROM ru_harness_arms WHERE episode=? AND task=? AND lane=? AND spec=?",
                            (left.get("episode"), task, lane, target["digest"])) is not None
        if first == "science_experiment_registered":
            node = self.experiment(task)
            return (node is not None and node["digest"] == left.get("protocol") and
                    object_json(node["body"]).get("task_digest") == target["digest"])
        if first in (*ATTEMPT_START, "spawned", "harness_step_selected", "science_step_selected") and second == "succeeded":
            start = self.anchor(downstream, ATTEMPT_START)
            return start is not None and start <= source["seq"] and self.anchor(source, ATTEMPT_START) == start
        return False

    def review_status(self, downstream, review):
        if review is None or review["name"] != "gate_attested" or downstream["seq"] >= review["seq"]:
            return None
        task = downstream["task"]
        if task != review["task"] or (row := self.completion(downstream)) is None:
            return None
        detail = object_json(review["data"])
        kind = detail.get("kind")
        if kind not in ("acceptance", "evidence"):
            return None
        mark = self.gates.get((task, kind))
        if mark is None or mark.get("revision") != review["seq"] or mark.get("sha256") != detail.get("sha256"):
            return None
        reviewed_files = row["spec"]["inputs"] | row["result"]["artifacts"]
        if mark["path"] in reviewed_files or mark["sha256"] in reviewed_files.values():
            return None
        if gate_reason(self.store.project, row, {"task": task, "require": kind}, self.gates, verify=True):
            return None
        science = self.experiment(task)
        if science is None:
            return "accepted" if kind == "acceptance" else None
        state = self.discovery.verdict(science, object_json(science["body"]), self.tasks, self.gates)["state"]
        if kind == "acceptance" and state in ("accepted", "paired_reviewed"):
            return "accepted"
        if kind == "evidence" and state == "rejected":
            return "scientific_rejection"
        return None


class Impact:
    def __init__(self, db, project, release):
        self.db = db
        self.project = project
        self.release = release
        self.scope = fingerprint(os.path.normcase(str(project)))
        self.network = None
        self.shared_project = None
        self.private_tasks = ()
        self.provenance_grades = {}
        self.categories = db.execute("SELECT 1 FROM sqlite_schema WHERE name='outcome_categories' AND type='table'").fetchone() is not None
        version = db.execute("PRAGMA user_version").fetchone()[0]
        if version == 0:
            with write_transaction(db):
                if db.execute("PRAGMA user_version").fetchone()[0] == 0:
                    require(db.execute("SELECT 1 FROM sqlite_schema LIMIT 1").fetchone() is None, "not an impact database")
                    for statement in DDL:
                        db.execute(statement)
                    db.execute("INSERT INTO meta(scope,cursor) VALUES(?,0)", (self.scope,))
                    db.execute(f"PRAGMA user_version={SCHEMA}")
            db.execute("PRAGMA journal_mode=WAL")
        require(db.execute("PRAGMA user_version").fetchone()[0] == SCHEMA, "unsupported impact database version")
        scope, self.network_key, self.network_project = db.execute("SELECT scope,network_key,network_project FROM meta").fetchone()
        require(scope == self.scope, "impact database belongs to a different project")
        self.contrasts = Contrasts(db, project)

    def insert(self, event):
        values = [event[name] for name in EVENT_FIELDS]
        metadata = event.get("metadata")
        digest = fingerprint([values, metadata])
        current = self.db.execute("SELECT digest FROM events WHERE id=? UNION ALL SELECT digest FROM retired WHERE id=?",
                                  (event["id"], event["id"])).fetchone()
        if current is not None:
            require(current[0] == digest, "event ID already binds a different observation")
            return False
        values[-1] = json_text(values[-1]) if values[-1] is not None else None
        release = "unknown" if event["source"] in COMMITTED_SOURCES else self.release
        self.db.execute("INSERT INTO events VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                        (*values, release, json_text(metadata) if metadata is not None else None, digest))
        return True

    def ingest(self, batch):
        require(isinstance(batch, list) and len(batch) <= MAX_BATCH, "ingest expects a JSON array of up to 256 events")
        events = [native_event(item) for item in batch]
        with write_transaction(self.db):
            inserted = sum(self.insert(event) for event in events)
        return {"inserted": inserted, "duplicates": len(events) - inserted}

    def sync(self, authority):
        with write_transaction(self.db):
            cursor, key, project_id, net_cursor = self.db.execute(
                "SELECT cursor,network_key,network_project,network_cursor FROM meta").fetchone()
            inserted, head = 0, authority.head if authority is not None else None
            if authority is not None:
                require(cursor <= head, "project audit cursor is ahead of its authoritative ledger")
                for commit in authority.db.execute("SELECT * FROM events WHERE seq>? ORDER BY seq", (cursor,)):
                    if (event := authority.project(commit)) is not None:
                        inserted += self.insert(event)
                inserted += sum(self.insert(event) for event in authority.operational_events())
                cursor = head
            network_inserted = 0
            if self.network is not None:
                require(key in (None, self.network.key) and net_cursor <= self.network.head,
                        "network cursor belongs to another authoritative ledger")
                network_inserted = sum(self.insert(event) for event in self.network.project_events(net_cursor))
                key, project_id, net_cursor = self.network.key, self.network.project_label, self.network.head
            self.db.execute("UPDATE meta SET cursor=?,synced_at=?,network_key=?,network_project=?,network_cursor=?",
                            (cursor, datetime.now(timezone.utc).timestamp(), key, project_id, net_cursor))
        self.network_key, self.network_project = key, project_id
        return {"inserted": inserted + network_inserted, "cursor": cursor, "head": head,
                "state": "current" if head is not None else "missing", "network_inserted": network_inserted}

    @property
    def project_label(self):
        return self.shared_project or (self.network.project_label if self.network else self.network_project or self.project.name)

    def base(self, authority):
        cursor, stamp, net_cursor, key = self.db.execute(
            "SELECT cursor,synced_at,network_cursor,network_key FROM meta").fetchone()
        head = authority.head if authority is not None else None
        state = "missing" if head is None else "stale" if cursor < head else "diverged" if cursor > head else "current"
        network_head = self.network.head if self.network is not None else None
        network_state = ("missing" if network_head is None else "diverged" if key not in (None, self.network.key) or net_cursor > network_head
                         else "stale" if key is None or net_cursor < network_head else "current")
        if self.shared_project:
            return {"project": self.project_label, "release": self.release, "coverage": {"local_state": state, "audience": "shared_metadata"}}
        return {"project": self.project_label, "release": self.release, "coverage": {"cursor": cursor, "head": head,
                "synced_at": stamp, "local_state": state, "matched_contrast": "registered" if self.contrasts.available else "unobserved",
                "network_state": network_state,
                "network_cursor": net_cursor, "network_head": network_head,
                "harness_operational_discarded": authority.operational[1] if authority is not None else None}}

    def where(self, args, alias=""):
        filters, values = [], []
        normalized = self.project.name.casefold(), self.scope, str(self.project).casefold()
        normalized += (self.project_label.casefold(),)
        if self.network is not None:
            normalized += (self.network.project,)
        if self.shared_project:
            filters.append(f"{alias}source<>'network' AND {alias}module NOT IN ('communication','collaboration','collaboration_tool','mail_tool')")
            if self.private_tasks:
                filters.append(f"{alias}task IS NOT NULL AND {alias}task NOT IN (SELECT value FROM json_each(?))")
                values.append(json_text(self.private_tasks))
        if args.project_id is not None and args.project_id.casefold() not in normalized:
            filters.append("0")
        for field, key in (("module", "module"), ("session", "session"), ("actor", "agent"), ("task", "task"),
                           ("release", "version"), ("phase", "phase"), ("source", "source"),
                           ("question", "question"), ("experiment", "experiment"), ("hypothesis", "hypothesis")):
            value = getattr(args, key)
            if value is not None:
                column = f"json_extract({alias}metadata,'$.{field}')" if field in ("question", "experiment", "hypothesis") else alias + field
                filters.append(f"{column}=? COLLATE NOCASE")
                values.append(value)
        start, end = args.since, args.until
        if args.date is not None:
            lower = datetime.fromisoformat(args.date.isoformat()).replace(tzinfo=timezone.utc).timestamp()
            start, end = max(start, lower) if start is not None else lower, min(end, lower + 86400) if end is not None else lower + 86400
        for operator, value in ((">=", start), ("<", end)):
            if value is not None:
                filters.append(f"{alias}at{operator}?")
                values.append(value)
        return " AND ".join(filters) or "1", values

    def event(self, row, level=1):
        value = {field: row[field] for field in EVENT_FIELDS}
        value.update(object_json(row["metadata"]))
        value["usage"] = json.loads(value["usage"]) if value["usage"] is not None else None
        return {**value, "project": self.project_label, "release": row["release"], "level": level}

    def select_links(self, predicate, args=(), limit=""):
        if self.shared_project:
            predicate = (f"({predicate}) AND e.source<>'network' AND e.module NOT IN ('communication','collaboration','collaboration_tool','mail_tool') "
                         "AND (d.id IS NULL OR (d.source<>'network' AND d.module NOT IN ('communication','collaboration','collaboration_tool','mail_tool')))")
            if self.private_tasks:
                excluded = json_text(self.private_tasks)
                for column in ("e.task", "d.task", "r.task"):
                    predicate += f" AND ({column} IS NULL OR {column} NOT IN (SELECT value FROM json_each(?)))"
                checks = (excluded, excluded, excluded)
                args = (*args, *checks) if not limit else (*args[:-1], *checks, args[-1])
        category = "c.category" if self.categories else "NULL"
        categories = "LEFT JOIN outcome_categories c ON c.outcome=l.outcome" if self.categories else ""
        return self.db.execute(f"""SELECT l.*,o.effect,e.module,e.source,e.locator,e.at AS event_at,e.phase AS event_phase,
               d.locator AS downstream_locator,d.source AS downstream_source,d.at AS downstream_at,d.phase AS downstream_phase,
               r.locator AS review_locator,r.at AS review_at,{category} AS category FROM links l JOIN outcomes o ON o.id=l.outcome
               JOIN events e ON e.id=l.event LEFT JOIN events d ON d.id=l.downstream
               LEFT JOIN events r ON r.id=l.review AND r.source='ledger' {categories}
               WHERE {predicate} ORDER BY l.outcome,l.event,l.role {limit}""", args)

    def provenance_grade(self, link, authority):
        status = "unverified_downstream" if link["downstream"] is not None else "observed"
        current = 1, status
        cross_source = link["source"] == "network" and link["downstream_source"] == "ledger"
        if not cross_source and link["source"] != link["downstream_source"]:
            return current
        location, target = link["locator"], link["downstream_locator"]
        committed = 2, "committed" if link["review"] is None else "acceptance_unverified"
        try:
            if cross_source and authority is not None and self.network is not None and self.network_key == self.network.key:
                message, action = self.network.audit(location), authority.audit(target)
                if (message is None or message["kind"] != "message" or message["at"] != link["event_at"] or
                    action is None or action["name"] != "research_task_defined" or action["at"] != link["downstream_at"] or
                    message["at"] > action["at"] or action["task"] in authority.excluded):
                    return current
                record = object_json(action["data"])
                session = authority.one("ru_participants", "SELECT session FROM ru_participants WHERE id=?", (record.get("actor"),))
                if session is None or self.network.bank.message_action_source(session[0], message["seq"]) != record.get("network_source"):
                    return current
                current = committed
                review = authority.audit(link["review_locator"])
                if review is not None and review["at"] == link["review_at"]:
                    finish = authority.anchor({"task": action["task"], "seq": review["seq"]}, tuple(FINISH))
                    finished = authority.audit(f"ledger:{finish}") if finish else None
                    if finished is not None and authority.revision(finished)[0] == 1:
                        if status := authority.review_status(finished, review):
                            current = 3, status
            elif authority is not None and link["source"] == "ledger":
                source, downstream = authority.audit(location), authority.audit(target)
                if (source is not None and source["at"] == link["event_at"] and source["name"] == link["event_phase"] and
                        downstream is not None and downstream["at"] == link["downstream_at"] and
                        downstream["name"] == link["downstream_phase"] and authority.related(source, downstream)):
                    current = committed
                    review = authority.audit(link["review_locator"])
                    if review is not None and review["at"] == link["review_at"]:
                        if status := authority.review_status(downstream, review):
                            current = 3, status
            elif link["source"] == "network" and self.network is not None and self.network_key == self.network.key:
                source, downstream = self.network.audit(location), self.network.audit(target)
                if (source is not None and source["at"] == link["event_at"] and source["kind"] == link["event_phase"] and
                        downstream is not None and downstream["at"] == link["downstream_at"] and
                        downstream["kind"] == link["downstream_phase"] and self.network.related(source, downstream)):
                    current = committed
            elif authority is not None and link["source"] == "harness" and authority.operational_link(location, target):
                current = committed
        except (OSError, ValueError, KeyError, TypeError, sqlite3.Error):
            # Evidence or an optional authority may have gone away after the original commit.
            pass
        return current

    def grade(self, link, authority):
        key = link["event"], link["downstream"], link["review"]
        if key not in self.provenance_grades:
            self.provenance_grades[key] = self.provenance_grade(link, authority)
        level, status = self.provenance_grades[key]
        if status == "scientific_rejection" and link["effect"] not in ("negative", "unknown"):
            level = 2
        declared_effect = link["effect"]
        effect = declared_effect if level >= 3 else "unknown"
        contrast = self.contrasts.current(link) if status == "accepted" and not self.shared_project else None
        if contrast is not None:
            level, status = 4, "matched_comparison"
            effect = contrast["effect"]
        return {"id": link["outcome"], "event": link["event"], "module": link["module"], "role": link["role"],
                "source": link["source"], "locator": link["locator"], "downstream": link["downstream"],
                "review": link["review"], "level": level, "status": status,
                "effect": effect, "declared_effect": declared_effect,
                "category": link["category"], "contrast": contrast}

    def attribute(self, request, authority):
        require(isinstance(request, dict) and {"id", "effect", "links"} <= request.keys() <= {"id", "effect", "links", "category"},
                "attribute expects id, effect, links and an optional category code")
        outcome, effect, links = request["id"], request["effect"], request["links"]
        require(code(outcome) and effect in EFFECTS and isinstance(links, list) and 0 < len(links) <= 32, "invalid outcome")
        with write_transaction(self.db):
            self.db.execute("INSERT INTO outcomes VALUES(?,?) ON CONFLICT DO NOTHING", (outcome, effect))
            require(self.db.execute("SELECT effect FROM outcomes WHERE id=?", (outcome,)).fetchone()[0] == effect,
                    "outcome ID already binds a different effect")
            if "category" in request:
                category = request["category"]
                require(isinstance(category, str) and re.fullmatch(r"[a-z][a-z0-9_]{0,63}", category), "invalid contribution category code")
                if not self.categories:
                    self.db.execute("""CREATE TABLE IF NOT EXISTS outcome_categories(
                        outcome TEXT PRIMARY KEY REFERENCES outcomes(id),category TEXT NOT NULL) WITHOUT ROWID""")
                    self.categories = True
                self.db.execute("INSERT INTO outcome_categories VALUES(?,?) ON CONFLICT DO NOTHING", (outcome, category))
                require(self.db.execute("SELECT category FROM outcome_categories WHERE outcome=?", (outcome,)).fetchone()[0] == category,
                        "outcome ID already binds a different category")
            for link in links:
                require(isinstance(link, dict) and {"event", "role"} <= link.keys() <= {"event", "role", "downstream", "review"},
                        "invalid outcome link fields")
                event, role, downstream, review = (link.get(key) for key in ("event", "role", "downstream", "review"))
                require(code(event) and role in ROLES and (downstream is not None or review is None), "invalid outcome link")
                for identity in (event, downstream, review):
                    if identity is not None:
                        require(code(identity) and self.db.execute("SELECT 1 FROM events WHERE id=?", (identity,)).fetchone(),
                                "provenance must name an indexed event")
                old = self.db.execute("SELECT downstream,review FROM links WHERE outcome=? AND event=? AND role=?",
                                      (outcome, event, role)).fetchone()
                require(old is None or all(before is None or after in (None, before) for before, after in
                                          zip(old, (downstream, review), strict=True)),
                        "outcome link already binds different provenance")
                self.db.execute("""INSERT INTO links VALUES(?,?,?,?,?) ON CONFLICT(outcome,event,role) DO UPDATE SET
                    downstream=coalesce(links.downstream,excluded.downstream),review=coalesce(links.review,excluded.review)""",
                    (outcome, event, role, downstream, review))
            require(self.db.execute("SELECT count(*) FROM links WHERE outcome=?", (outcome,)).fetchone()[0] <= 32,
                    "outcome exceeds 32 links")
        return {"id": outcome, "effect": effect,
                "links": [self.grade(item, authority) for item in self.select_links("l.outcome=?", (outcome,))]}

    def accept_contrast(self, raw, authority):
        require(isinstance(raw, dict), "provide a signed comparison receipt")
        row = self.contrasts.row(raw.get("id"))
        link = next(self.select_links("l.outcome=? AND l.event=? AND l.role=?", (row["outcome"], row["event"], row["role"])), None)
        grade = self.grade(link, authority) if link is not None else None
        return self.contrasts.accept(raw, grade)

    def levels(self, predicate, args, authority):
        levels = {}
        for link in self.select_links(predicate, args):
            graded = self.grade(link, authority)
            identity = graded["event"]
            levels[identity] = max(levels.get(identity, 1), graded["level"])
        return levels

    def query(self, args, authority):
        where, values = self.where(args, "e.")
        if args.level in (2, 3, 4):
            where += " AND EXISTS(SELECT 1 FROM links WHERE event=e.id AND downstream IS NOT NULL)"
        rows = []
        for row in self.db.execute(f"SELECT e.* FROM events e WHERE {where} ORDER BY at DESC,id DESC", values):
            level = self.levels("l.event=?", (row["id"],), authority).get(row["id"], 1)
            if args.level in (None, level):
                rows.append(self.event(row, level))
                if len(rows) > args.limit:
                    break
        return {**self.base(authority), "events": rows[:args.limit], "truncated": len(rows) > args.limit}

    def chain(self, args, authority):
        where, values = self.where(args, "e.")
        anchor = self.db.execute("SELECT operation FROM events WHERE id=?", (args.id,)).fetchone()
        operation = anchor["operation"] if anchor else args.id
        rows = self.db.execute(f"SELECT e.* FROM events e WHERE {where} AND operation=? ORDER BY at,id LIMIT ?",
                               (*values, operation, MAX_READ + 1)).fetchall()
        root_ids = [row["id"] for row in rows[:MAX_READ]]
        if anchor and args.id not in root_ids:
            root_ids.append(args.id)
        marks = ",".join("?" for _ in root_ids) or "NULL"
        links = [self.grade(link, authority) for link in self.select_links(
            f"l.outcome=? OR l.event IN ({marks}) OR l.downstream IN ({marks}) OR l.review IN ({marks})",
            (args.id, *root_ids, *root_ids, *root_ids, MAX_READ + 1), "LIMIT ?")]
        linked_ids = {key for link in links[:MAX_READ] for key in (link["event"], link["downstream"], link["review"]) if key is not None}
        if anchor:
            linked_ids.add(args.id)
        linked_ids.difference_update(row["id"] for row in rows)
        if linked_ids:
            placeholders = ",".join("?" for _ in linked_ids)
            rows.extend(self.db.execute(f"SELECT e.* FROM events e WHERE {where} AND e.id IN ({placeholders}) ORDER BY at,id",
                                        (*values, *sorted(linked_ids))))
        events = []
        for row in sorted(rows, key=lambda item: (item["at"], item["id"])):
            level = self.levels("l.event=?", (row["id"],), authority).get(row["id"], 1)
            if args.level in (None, level):
                events.append(self.event(row, level))
        visible = {item["id"] for item in events}
        matching = [item for item in links if item["event"] in visible and args.level in (None, item["level"])]
        return {**self.base(authority), "chain": {"id": args.id, "events": events[:args.limit], "outcomes": matching[:args.limit],
                "truncated": len(events) > args.limit or len(matching) > args.limit or len(links) > MAX_READ or len(rows) > MAX_READ}}

    def report(self, args, authority):
        where, values = self.where(args, "e.")
        outcome_by_module = defaultdict(dict)
        unique_outcomes, levels = {}, {}
        items = [self.grade(link, authority) for link in self.select_links(where, values)]
        for item in items:
            identity = item["event"]
            levels[identity] = max(levels.get(identity, 1), item["level"])
        for item in items:
            if args.level is None or args.level == item["level"] == levels[item["event"]]:
                effect = item["effect"]
                if effect == "unknown" and item["declared_effect"] != "unknown":
                    effect = "unverified"
                record_outcome(outcome_by_module[item["module"]], item["id"], item["level"], effect)
                record_outcome(unique_outcomes, item["id"], item["level"], effect)
        if args.level is not None:
            self.db.execute("CREATE TEMP TABLE IF NOT EXISTS selected_grade(id TEXT PRIMARY KEY, level INTEGER) WITHOUT ROWID")
            self.db.execute("DELETE FROM selected_grade")
            self.db.executemany("INSERT INTO selected_grade VALUES(?,?)", levels.items())
            where += " AND coalesce((SELECT level FROM selected_grade WHERE id=e.id),1)=?"
            values.append(args.level)
        summary = self.db.execute(f"""SELECT count(*) AS events,count(DISTINCT session) AS sessions,
            sum(session IS NULL) AS unknown_session_events,min(at) AS first_at,max(at) AS last_at
            FROM events e WHERE {where}""", values).fetchone()
        overall = {**dict(summary), "unknown_session_events": summary["unknown_session_events"] or 0}
        counts = {row["coverage"]: row["total"] for row in self.db.execute(
            f"SELECT coverage,count(*) total FROM events e WHERE {where} GROUP BY coverage", values)}
        lost = sum(int(row[0][5:]) for row in self.db.execute(f"""SELECT locator FROM events e WHERE {where}
            AND module='observatory' AND phase='degraded' AND locator GLOB 'lost:[0-9]*'
            AND substr(locator,6) NOT GLOB '*[^0-9]*'""", values))
        modules = []
        phases = defaultdict(dict)
        for name, phase, count in self.db.execute(f"SELECT module,phase,count(*) FROM events e WHERE {where} GROUP BY module,phase", values):
            phases[name][phase] = count
        model = {phase: phases["model"].get(phase, 0) for phase in MODEL_PHASES}
        metered = model["metered"]
        measurements = {}
        if metered:
            columns = ",".join(f"count(json_extract(usage,'$.{key}')),sum(CAST(json_extract(usage,'$.{key}') AS REAL))"
                               for key in MEASURES)
            measured = self.db.execute(f"SELECT {columns} FROM events e WHERE {where} AND module='model' AND phase='metered'",
                                       values).fetchone()
            measurements = {key: (measured[index * 2], measured[index * 2 + 1]) for index, key in enumerate(MEASURES)}
        usage = {}
        for key in MEASURES:
            known, total = measurements.get(key, (0, None))
            usage[key] = {"known": known, "unreported": metered - known, "total": total if total is not None and math.isfinite(total) else None}
        for name, count, operations, sessions in self.db.execute(f"""SELECT module,count(*),count(DISTINCT CASE
                WHEN module<>'communication' OR phase IN ('message','message_committed') THEN operation END),
                count(DISTINCT session) FROM events e WHERE {where} GROUP BY module ORDER BY module""", values):
            module = {"module": name, "events": count, "logical_operations": operations if name != "model" else None,
                      "sessions": sessions, "phases": phases[name], "outcomes": effect_counts(outcome_by_module[name])}
            if name == "model":
                module.update(usage={key: measure["total"] for key, measure in usage.items()}, usage_coverage=usage)
            modules.append(module)
        base = self.base(authority)
        base["coverage"].update(overall, observations=counts, model=model, model_usage=usage,
                                known_lost_events=lost,
                                observation_state="observed" if overall["events"] else "unobserved")
        return {**base, "modules": modules, "outcomes": effect_counts(unique_outcomes)}

    def archive(self, args, authority, stream):
        report = self.report(args, authority)
        write_json(stream, {"type": "coverage", "schema": SCHEMA, **{key: report[key] for key in ("project", "release", "coverage")}})
        where, values = self.where(args, "e.")
        for row in self.db.execute(f"SELECT e.* FROM events e WHERE {where} ORDER BY at,id", values):
            items = [self.grade(link, authority) for link in self.select_links("l.event=?", (row["id"],))]
            level = max((item["level"] for item in items), default=1)
            if args.level in (None, level):
                write_json(stream, {"type": "event", **self.event(row, level)})
                for item in items:
                    if args.level in (None, item["level"]):
                        write_json(stream, {"type": "attribution", **item})

    def prune(self, args, authority):
        with write_transaction(self.db):
            rows = self.db.execute("""SELECT e.* FROM events e WHERE e.at<?
                AND NOT EXISTS(SELECT 1 FROM links WHERE event=e.id)
                AND NOT EXISTS(SELECT 1 FROM links WHERE downstream=e.id)
                AND NOT EXISTS(SELECT 1 FROM links WHERE review=e.id)
                ORDER BY at,id LIMIT ?""", (args.before, args.limit)).fetchall()
            with new_archive(args.archive) as stream:
                write_json(stream, {"type": "coverage", "schema": SCHEMA, "pruned_before": args.before,
                                    "events": len(rows), "first_at": rows[0]["at"] if rows else None,
                                    "last_at": rows[-1]["at"] if rows else None, **self.base(authority)})
                for row in rows:
                    write_json(stream, {"type": "event", **self.event(row)})
            self.db.executemany("INSERT INTO retired VALUES(?,?)", ((row["id"], row["digest"]) for row in rows))
            self.db.executemany("DELETE FROM events WHERE id=?", ((row["id"],) for row in rows))
        return {"archived": len(rows), "pruned": len(rows)}

    def check(self, authority):
        base = self.base(authority)
        integrity = (self.db.execute("PRAGMA quick_check").fetchone()[0] == "ok" and
                     self.db.execute("PRAGMA foreign_key_check").fetchone() is None)
        return {**base, "ok": integrity and all(base["coverage"][source] != "diverged" for source in ("local_state", "network_state")),
                "integrity": integrity}


def record_outcome(outcomes, outcome, level, effect):
    previous = outcomes.get(outcome)
    if previous is None or level > previous[0]:
        outcomes[outcome] = (level, effect)
    elif level == previous[0] and effect != previous[1]:
        outcomes[outcome] = (level, "unknown")


def effect_counts(outcomes):
    counts = Counter(effect for _, effect in outcomes.values())
    return {effect: counts[effect] for effect in (*EFFECTS, "unverified")}


def write_json(stream, value):
    stream.write(json_text(value) + "\n")


@contextmanager
def new_archive(path):
    require(path.is_absolute() and path.resolve() == path, "archive path must be absolute and unredirected")
    stream = path.open("x", encoding="utf-8", newline="\n")
    try:
        with stream:
            yield stream
            stream.flush()
            os.fsync(stream.fileno())
    except BaseException:
        path.unlink(missing_ok=True)
        raise


def timestamp(raw):
    value = float(raw)
    if not number(value, MAX_TIME):
        raise argparse.ArgumentTypeError("expected an epoch timestamp in seconds")
    return value


def limit(raw):
    value = int(raw)
    if not 1 <= value <= MAX_READ:
        raise argparse.ArgumentTypeError("limit must be in 1..256")
    return value


def level(raw):
    if raw.upper() not in ("1", "2", "3", "4", "E1", "E2", "E3", "E4"):
        raise argparse.ArgumentTypeError("expected E1, E2, E3 or E4")
    return int(raw[-1])


def date_facet(raw):
    value = date.fromisoformat(raw)
    if value.isoformat() != raw:
        raise argparse.ArgumentTypeError("expected a UTC date in YYYY-MM-DD")
    return value


def arguments(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", required=True, type=Path)
    parser.add_argument("--project", required=True, type=Path)
    parser.add_argument("--release", required=True)
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("ingest", help="index up to 256 native events from stdin").add_argument("--sync", action="store_true")
    sub.add_parser("sync", help="index newly committed local events")
    health = sub.add_parser("health", help="read workstation release incidents without opening the project impact index")
    health.add_argument("--component")
    health.add_argument("--phase", choices=HEALTH_PHASES)
    health.add_argument("--version")
    health.add_argument("--limit", type=limit, default=64)
    sub.add_parser("attribute", help="index an outcome and its explicit provenance links from stdin")
    sub.add_parser("check")
    sub.add_parser("contrast-plan", help="freeze a paired intervention and independent evaluator from stdin")
    sub.add_parser("contrast-accept", help="verify the signed comparison and both receipt arms from stdin")
    sub.add_parser("contrast-revoke", help="withdraw a registered comparison by ID").add_argument("id")
    for name in ("report", "query", "chain", "export"):
        command = sub.add_parser(name)
        command.add_argument("--project-id")
        command.add_argument("--agent", "--actor", dest="agent")
        command.add_argument("--version", "--release", dest="version")
        for field in ("session", "module", "task", "phase", "source", "question", "experiment", "hypothesis"):
            command.add_argument("--" + field)
        command.add_argument("--level", type=level)
        command.add_argument("--date", type=date_facet)
        command.add_argument("--since", type=timestamp)
        command.add_argument("--until", type=timestamp)
        if name in ("query", "chain"):
            command.add_argument("--limit", type=limit, default=100)
        if name == "chain":
            command.add_argument("id")
        if name == "export":
            command.add_argument("--output", type=Path)
    prune = sub.add_parser("prune", help="archive before removing old unreferenced events")
    prune.add_argument("--before", required=True, type=timestamp)
    prune.add_argument("--archive", required=True, type=Path)
    prune.add_argument("--limit", type=limit, default=MAX_READ)
    return parser.parse_args(argv)


def run(args):
    require(args.project.is_absolute() and args.db.is_absolute(), "project and database paths must be absolute")
    require(code(args.release, 180), "invalid release ID")
    if args.cmd == "health":
        path = os.environ.get("OMP_RU_HEALTH_LOG")
        return health_journal(Path(path) if path else None, component=args.component,
                              phase=args.phase, version=args.version, limit=args.limit)
    project = args.project.resolve(strict=True)
    require(project.is_dir() and args.db.resolve() == args.db, "invalid project or redirected impact database")
    if args.cmd in ("report", "query", "chain", "export"):
        with observation_target(project, args.db, args.project_id) as (target, database, network, shared_project):
            location = database.as_uri() + "?mode=ro" if database.is_file() else ":memory:"
            with closing(sqlite3.connect(location, uri=True, timeout=0.8, isolation_level=None)) as db, snapshot(target) as authority:
                db.row_factory = sqlite3.Row
                impact = Impact(db, target, args.release)
                impact.network, impact.shared_project = network, shared_project
                if shared_project and authority is not None:
                    impact.private_tasks = tuple(sorted(authority.excluded))
                db.execute("BEGIN")
                if args.cmd != "export":
                    if args.cmd == "chain":
                        require(code(args.id), "invalid provenance ID")
                    return getattr(impact, args.cmd)(args, authority)
                if args.output is None:
                    impact.archive(args, authority, sys.stdout)
                    return None
                with new_archive(args.output) as stream:
                    impact.archive(args, authority, stream)
                return {"exported": True}
    require(not args.db.is_relative_to(project / STATE_DIR), "impact database must be separate from the task ledger")
    args.db.parent.mkdir(parents=True, exist_ok=True)
    with closing(sqlite3.connect(args.db, timeout=0.8, isolation_level=None)) as db:
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys=ON")
        impact = Impact(db, project, args.release)
        if args.cmd == "ingest":
            recorded = impact.ingest(read_input())
            if args.sync:
                try:
                    with snapshot(project) as authority, network_source(project) as network:
                        impact.network = network
                        recorded["sync"] = impact.sync(authority)
                except (OSError, ValueError, sqlite3.Error):
                    recorded["sync"] = {"state": "deferred"}
            return recorded
        with snapshot(project) as authority, network_source(project) as network:
            impact.network = network
            if args.cmd in ("sync", "check"):
                return getattr(impact, args.cmd)(authority)
            if args.cmd == "attribute":
                return impact.attribute(read_input(), authority)
            if args.cmd == "contrast-plan":
                plan = read_input()
                with write_transaction(db):
                    return impact.contrasts.plan(plan)
            if args.cmd == "contrast-accept":
                return impact.accept_contrast(read_input(), authority)
            if args.cmd == "contrast-revoke":
                with write_transaction(db):
                    return impact.contrasts.revoke(args.id)
            if args.cmd == "prune":
                return impact.prune(args, authority)


def main():
    args = arguments()
    try:
        result = run(args)
        if result is not None:
            write_json(sys.stdout, result)
        return 0
    except (OSError, ValueError, OverflowError, sqlite3.Error) as error:
        print(json_text({"error": str(error)}), file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
