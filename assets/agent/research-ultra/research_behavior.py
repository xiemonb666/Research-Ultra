"""Evidence-backed, advisory research behavior on the authoritative project ledger."""

import json
import os
import sqlite3
from collections import Counter, defaultdict
from contextlib import nullcontext
from fractions import Fraction
from pathlib import Path
from unicodedata import normalize

from harness_operations import read_snapshot
from research_assets import Assets
from research_goals import Goals, GoalSnapshot
from research_knowledge import Knowledge, revision_id
from research_network import Network
from research_principles import LEVELS, SCOPES, Context, Principles, policy
from research_project import TEAM_ROLES, Project, validate_origin
from task_protocol import (
    COLLAB_KIND, DIGEST, bindings, bounded_int, checkout_digest, clean_label, fingerprint, ident,
    input_error, json_text, keys, local_process, require, wall,
)
from task_schedule import (
    GPU_BENCHMARK, GPU_EXTERNAL, GPU_LOAD, GPU_OWNED, GPU_RESERVED, GPU_STALE, GPU_TELEMETRY, GPU_UNKNOWN,
)

MODES = ("radical-exploration", "rapid-validation", "mechanism-discovery", "integration", "scientific-confirmation")
SETTINGS = ("auto", "override", "pause")
STARTUP_ROLES = TEAM_ROLES | {"research-mechanism", "research-experiment", "research-methods"}
RESPONSES = {"accept": "accepted", "reject": "rejected", "dismiss": "dismissed"}
SCOPE = "session question focus"
READ_FIELDS = f"{SCOPE} brief context"
MAX_REVISION = 2**31 - 1
COOLDOWN = 6 * 3600
OFFER_LIFETIME = 24 * 3600
PLANNING_AGE = 3 * 86400
LIVE = ("suggested", "accepted")
RUNNING = ("running", "claimed", "external", "uncertain")
GPU_BLOCKERS = frozenset((GPU_BENCHMARK, GPU_EXTERNAL, GPU_LOAD, GPU_OWNED, GPU_RESERVED, GPU_STALE,
                          GPU_TELEMETRY, GPU_UNKNOWN, "GPU request exceeds authorized pool"))
EVENTS = ("registered", "approved", "blocked", "succeeded", "research_task_defined", "research_task_finish",
          "research_task_parked", "research_task_claimed", "research_task_reopened", "research_task_revised",
          "science_experiment_registered")
SOURCE_ERRORS = (OSError, ValueError, KeyError, TypeError, RuntimeError, sqlite3.Error)
SCHEMA = (
    """CREATE TABLE IF NOT EXISTS ru_behavior_settings(
        session TEXT NOT NULL,question TEXT NOT NULL,focus TEXT NOT NULL,revision INTEGER NOT NULL,
        body TEXT NOT NULL, event INTEGER NOT NULL REFERENCES events(seq),
        PRIMARY KEY(session,question,focus)) WITHOUT ROWID""",
    """CREATE TABLE IF NOT EXISTS ru_behavior_offers(
        id TEXT PRIMARY KEY,session TEXT NOT NULL,question TEXT NOT NULL,focus TEXT NOT NULL,
        equivalent TEXT NOT NULL,state TEXT NOT NULL,created REAL NOT NULL,expires REAL NOT NULL,
        cooldown REAL NOT NULL,body TEXT NOT NULL,event INTEGER NOT NULL REFERENCES events(seq)) WITHOUT ROWID""",
    "CREATE INDEX IF NOT EXISTS ru_behavior_scope ON ru_behavior_offers(session,question,focus,event DESC)",
    """CREATE TABLE IF NOT EXISTS ru_behavior_audit(
        event INTEGER PRIMARY KEY REFERENCES events(seq),session TEXT NOT NULL,question TEXT NOT NULL,
        focus TEXT NOT NULL,body TEXT NOT NULL)""",
    "CREATE INDEX IF NOT EXISTS ru_behavior_history ON ru_behavior_audit(session,question,focus,event DESC)",
)
WHERE_SCOPE = "session=? AND question=? AND focus=?"


def text_key(text):
    return " ".join(normalize("NFKC", text).casefold().split())


def scope_key(scope):
    return tuple(scope[key] or "" for key in ("session", "question", "focus"))


def read_flags(data):
    for flag in ("brief", "context"):
        require(type(data.get(flag, False)) is bool, f"{flag} must be Boolean")
    return bool(data.get("brief") or data.get("context"))


def event_ref(event):
    # A global sequence has gaps attributable to protected work. Commit to the visible event itself.
    return {"event": event["name"], "at": event["at"],
            "digest": fingerprint([event["task"], event["name"], event["at"], json.loads(event["data"])])}


def detector(kind, state, reason, evidence=()):
    return {"kind": kind, "state": state, "reason": reason, "evidence": list(evidence)}


def offer(kind, mode, title, finding, action, evidence, subject):
    return {"type": kind, "mode": mode, "title": title, "reason": finding, "action": action,
            "evidence": evidence, "equivalent": fingerprint([kind, subject])}


class ResearchSnapshot:
    """A branch projection of committed development work, never of blind reports or holdout results."""

    def __init__(self, behavior, scope, *, projection=None):
        self.behavior, self.store, self.db = behavior, behavior.store, behavior.db
        self.scope, self.now = scope, behavior.now
        self.projection = projection if projection is not None else GoalSnapshot(self.store)
        self.rows, self.gates = self.projection.rows, self.projection.gates
        self.discovery, self.mail = self.projection.discovery, self.projection.mail
        self.nodes = {}
        if self.discovery.ready():
            for node in self.db.execute("SELECT * FROM ru_experiments ORDER BY id"):
                if not self.mail.public_task(node["task"]):
                    continue
                body = json.loads(node["body"])
                if body["task_digest"] == self.rows[node["task"]]["digest"]:
                    self.nodes[node["task"]] = (node, body)
        self.events = self._events()
        self.actors = {row["id"]: row["root"] for row in self.db.execute("SELECT id,root FROM ru_participants")} if self.mail.has("ru_participants") else {}
        self.sessions = {row["session"]: row["root"] for row in self.db.execute("SELECT session,root FROM ru_participants")} if self.actors else {}
        self.metadata = Project(self.store).task_metadata() if self.actors else {}
        self.work = self._select_work()
        self.questions = self._project_questions()
        self.network_tasks = {row[0] for row in self.db.execute("SELECT task FROM ru_network_tasks")} if self.store.network_tasks else set()
        self.shared_tasks = {row[0] for row in self.db.execute("SELECT task FROM ru_skb_tasks")} if self.store.shared_tasks else set()
        self.capacity = (self.store.setting("capacity") or {}).get("limits", {})
        self.candidates, self.goals = self._candidates()
        self.reviews = self._reviews()
        self.network = behavior.network_view(scope, self.questions)

    def _events(self):
        available = [name for name in self.rows if self.mail.public_task(name)]
        kinds = ",".join("?" for _ in EVENTS)
        sql = f"""SELECT e.* FROM events e JOIN (
            SELECT task,name,max(seq) AS seq FROM events WHERE name IN ({kinds})
                AND task IN (SELECT value FROM json_each(?)) GROUP BY task,name
            ) selected ON e.seq=selected.seq"""
        return {(row["task"], row["name"]): row for row in self.db.execute(sql, (*EVENTS, json_text(available)))}

    def _select_work(self):
        root, question, focus = scope_key(self.scope)
        linked = set()
        if focus and self.mail.has("ru_goal_tasks"):
            linked = {row["task"] for row in self.db.execute("""SELECT task,task_revision FROM ru_goal_tasks WHERE goal=?
                AND revision=(SELECT max(revision) FROM ru_goal_revisions WHERE id=?)""", (focus, focus))
                if row["task_revision"] == self.metadata.get(row["task"], {}).get("revision", 1)}
        work = {}
        for name, task in self.rows.items():
            if task["state"] == "group" or not self.mail.public_task(name):
                continue
            event = self.events.get((name, "research_task_defined")) or self.events.get((name, "registered"))
            if event is None:
                continue
            node, body = self.nodes.get(name, (None, None))
            if question and (node is None or node["question"] != question):
                continue
            meta = self.metadata.get(name, {})
            roots = {self.actors[a] for key in ("creator", "owner", "assignee") if (a := meta.get(key)) in self.actors}
            if registration := self.events.get((name, "science_experiment_registered")):
                origin = json.loads(registration["data"])
                if origin.get("root") and self.sessions.get(origin.get("session")) == origin["root"]:
                    roots.add(origin["root"])
            registration_session = (body or {}).get("rpg", {}).get("session")
            if registration_session:
                roots.add(self.sessions.get(registration_session, registration_session))
            if root and (roots and root not in roots or not roots and not (question or focus)):
                continue
            if not root and not (node or meta):
                # Standalone operational tasks enter a research view through a declared focus or lineage.
                if name not in linked and (not focus or name != focus and task["spec"]["parent"] != focus):
                    continue
            work[name] = task
        if not focus:
            return work
        focused_questions = {node["question"] for name in work if name in self.nodes for node, _ in (self.nodes[name],)
                             if focus in (name, node["id"], node["question"])}
        roots = {name for name, task in work.items() if name in linked or name == focus or task["spec"]["parent"] == focus or
                 (name in self.nodes and (self.nodes[name][0]["question"] in focused_questions or
                    focus in (self.nodes[name][1].get("goal", {}).get("id"), self.nodes[name][1].get("goal", {}).get("candidate"))))}
        # Include declared prerequisites and siblings for interventions on the focused work.
        parents = {work[name]["spec"]["parent"] for name in roots} - {None}
        related = roots | parents
        related.update(dep["task"] for name in roots for dep in work[name]["spec"]["deps"])
        return {name: task for name, task in work.items() if name in related or task["spec"]["parent"] in parents}

    def _project_questions(self):
        names = {self.nodes[name][0]["question"] for name in self.work if name in self.nodes}
        if not names:
            return {}
        result = {}
        for row in self.db.execute("SELECT id,body FROM ru_questions WHERE id IN (SELECT value FROM json_each(?)) ORDER BY id",
                                   (json_text(sorted(names)),)):
            body = json.loads(row["body"])
            result[row["id"]] = {"id": row["id"], "version": fingerprint(body), "body": body}
        return result

    def _candidates(self):
        candidates, goals = {}, {}
        if self.mail.has("ru_goal_revisions"):
            if focus := self.scope["focus"]:
                goal = self.db.execute("SELECT revision,epoch,body FROM ru_goal_revisions WHERE id=? ORDER BY revision DESC LIMIT 1",
                                       (focus,)).fetchone()
                if goal is not None:
                    goals[focus] = {"id": focus, "version": goal["revision"], "epoch": goal["epoch"], "body": json.loads(goal["body"])}
            visible_bindings = {(binding["id"], binding["candidate"]) for name in self.work if name in self.nodes
                                if (binding := self.nodes[name][1].get("goal")) and "candidate" in binding}
            if visible_bindings:
                for row in self.db.execute("""SELECT c.goal,c.id,c.revision,c.body FROM ru_goal_candidates c
                    WHERE c.goal IN (SELECT value FROM json_each(?)) ORDER BY c.goal,c.id""",
                                           (json_text(sorted({goal for goal, _ in visible_bindings})),)):
                    key = row["goal"], row["id"]
                    if key not in visible_bindings:
                        continue
                    body = json.loads(row["body"])
                    candidates[key] = {"id": row["id"], "goal": row["goal"], "version": row["revision"],
                                       "baseline": body["baseline"], "digest": fingerprint(body)}
                    if row["goal"] not in goals:
                        goal = self.db.execute("SELECT revision,epoch,body FROM ru_goal_revisions WHERE id=? ORDER BY revision DESC LIMIT 1",
                                               (row["goal"],)).fetchone()
                        goals[row["goal"]] = {"id": row["goal"], "version": goal["revision"], "epoch": goal["epoch"],
                                              "body": json.loads(goal["body"])}
        return candidates, goals

    def _reviews(self):
        result = {}
        for name in self.work:
            if name not in self.nodes or self.work[name]["state"] != "succeeded" or not self.local_lineage(name):
                continue
            node, body = self.nodes[name]
            mark = self.gates.get((name, "acceptance")) or self.gates.get((name, "evidence"))
            if mark is None or mark.get("science_protocol") != node["digest"]:
                continue
            event = self.db.execute("SELECT * FROM events WHERE seq=? AND task=? AND name='gate_attested'",
                                    (mark.get("revision"), name)).fetchone()
            if event is None or json.loads(event["data"]) not in ({"kind": "acceptance", "sha256": mark["sha256"]},
                                                                  {"kind": "evidence", "sha256": mark["sha256"]}):
                continue
            verdict = self.discovery.verdict(node, body, self.rows, self.gates, authorize=False)
            if verdict["state"] in ("accepted", "paired_reviewed", "rejected"):
                result[name] = {"verdict": verdict, "mark": mark, "event": event, "proof": self.reference(name, event)}
        return result

    def local_lineage(self, name):
        pending, seen = [name], set()
        while pending:
            current = pending.pop()
            if current in seen:
                continue
            if current in self.network_tasks or current in self.shared_tasks or not self.mail.public_task(current):
                return False
            seen.add(current)
            pending.extend(dep["task"] for dep in self.rows[current]["spec"]["deps"])
        return True

    def reference(self, name, event):
        task = self.work[name]
        ref = {"kind": "task", "task": name, "taskDigest": task["digest"],
               "revision": self.metadata.get(name, {}).get("revision", 1), **event_ref(event)}
        if name in self.nodes:
            node, body = self.nodes[name]
            ref.update(experiment=node["id"], protocol=node["digest"], question=node["question"])
            if (goal := body.get("goal")) and (candidate := self.candidates.get((goal["id"], goal.get("candidate")))):
                ref["candidate"] = candidate
        return ref

    def declaration(self, name):
        return max((event for kind in ("science_experiment_registered", "research_task_revised", "research_task_reopened",
                                       "research_task_defined", "registered") if (event := self.events.get((name, kind)))),
                   key=lambda event: event["seq"])

    def queued(self, name):
        task = self.work[name]
        spec = task["spec"]
        if task["state"] != "queued":
            event = self.events.get((name, "research_task_finish")) or self.events.get((name, "succeeded"))
            if task["state"] in RUNNING:
                event = self.events.get((name, "research_task_claimed"))
            return task["state"], event or self.declaration(name)
        park = self.events.get((name, "research_task_parked"))
        newer_state = max((event["seq"] for kind in ("research_task_claimed", "research_task_revised", "research_task_reopened")
                           if (event := self.events.get((name, kind)))), default=0)
        if park is not None and park["seq"] > newer_state:
            return "parked", park
        if spec["kind"] != COLLAB_KIND and not task["approved"]:
            return "approval-required", self.declaration(name)
        if not self.local_lineage(name):
            return "dependency-unverified", self.declaration(name)
        approved = self.events.get((name, "approved"))
        if spec["kind"] != COLLAB_KIND and (approved is None or json.loads(approved["data"]).get("spec") != task["digest"]):
            return "approval-unverified", self.declaration(name)
        _, blocked = bindings(self.store, task, self.rows, self.gates, authorize=False)
        if blocked:
            return "dependency-blocked", self.declaration(name)
        if name in self.nodes and self.discovery.admission(task)[1]:
            return "resource-unverified", self.declaration(name)
        block = self.events.get((name, "blocked"))
        if (spec["gpu"] and block is not None and block["seq"] > approved["seq"] and
                task["reason"] in GPU_BLOCKERS and json.loads(block["data"]).get("reason") == task["reason"]):
            return "gpu-blocked", block
        if task["reason"]:
            return "blocked", self.declaration(name)
        if spec["kind"] == COLLAB_KIND:
            return "claimable", self.declaration(name)
        if local_process(spec) and all(units <= self.capacity.get(key, 0) for key, units in spec["resources"].items()):
            upper = self.nodes[name][1]["upper"] if name in self.nodes else None
            if upper is None or upper["quota"] == upper["gpu_seconds"] == 0:
                return "cpu-eligible", approved
        return "queued", approved

    def checked_cpu(self, name):
        task = self.work[name]
        try:
            _, blocker = bindings(self.store, task, self.rows, self.gates, verify=True, authorize=False)
            if blocker or input_error(self.store.project, task["spec"]):
                return False
            return name not in self.nodes or self.discovery.admission(task, verify_governance=True)[1] is None
        except SOURCE_ERRORS:
            return False

    def same_lineage(self, left, right):
        if left == right:
            return True
        first, second = self.nodes.get(left), self.nodes.get(right)
        if first and second and first[0]["question"] == second[0]["question"]:
            return True
        parents = (self.work[left]["spec"]["parent"], self.work[right]["spec"]["parent"])
        return parents[0] == right or parents[1] == left or parents[0] is not None and parents[0] == parents[1]

    def scientific_key(self, name, *, exact):
        if name not in self.nodes:
            return None
        _, body = self.nodes[name]
        design = [body.get(field) for field in ("mode", "controls", "outcomes", "predictions", "pairedSign", "confirmation", "evidence")]
        return fingerprint([*design, text_key(body["intervention"])] if exact else design)

    def replica(self, name):
        node = self.nodes.get(name)
        if node and (node[1].get("mode") == "confirmation" or node[0]["alpha"]):
            return True
        revision = self.behavior.project.revision_row(name) if name in self.metadata else None
        return bool(revision and json.loads(revision["body"]).get("replication"))

    def discriminator(self, name):
        node = self.nodes.get(name)
        return bool(node and len({tuple(sorted(values)) for values in node[1]["predictions"].values()}) > 1)

    def outcome_changed(self, name):
        review = self.reviews[name]["verdict"]
        if review["state"] == "rejected":
            return review["failure"] in ("mechanism", "design", "optimization", "capacity", "evaluation")
        if not self.discriminator(name) or self.nodes[name][1].get("mode") == "exploration":
            return False
        return len({review["outcome"] in values for values in self.nodes[name][1]["predictions"].values()}) > 1

    def selected_probe(self, names):
        eligible = set(names)
        # Use declared local seconds for advice. Actual dispatch checks the caller's authorization again.
        seconds = sum(self.nodes[name][1]["upper"]["seconds"] or 0 for name in names)
        visited = set()
        focused = self.goals.get(self.scope["focus"])
        for name in names:
            node, body = self.nodes[name]
            mode = body.get("mode", "investigation")
            if mode == "exploration":
                continue
            binding = body.get("goal")
            scope = (binding["id"], binding["revision"]) if binding else None
            if focused and scope != (focused["id"], focused["version"]):
                continue
            question = node["question"]
            key = question, mode, scope
            if key in visited:
                continue
            visited.add(key)
            data = {"question": question, "mode": mode,
                    "remaining": {"seconds": seconds, "quota": 0, "gpu_seconds": 0}}
            if scope:
                data["goal"] = {"id": scope[0], "revision": scope[1]}
            try:
                selection = self.discovery.status(data, choose=True)
                task = selection.get("task")
                if selection["state"] == "selected" and task in eligible and self.checked_cpu(task):
                    return task
            except SOURCE_ERRORS:
                continue
        return None

    def breakthrough(self):
        if not self.goals:
            return None
        scores = defaultdict(list)
        for name, review in self.reviews.items():
            node, body = self.nodes[name]
            binding = body.get("goal")
            if not binding or "candidate" not in binding or review["verdict"]["state"] not in ("accepted", "paired_reviewed"):
                continue
            goal = self.goals.get(binding["id"])
            if goal is None or (binding["id"], binding["candidate"]) not in self.candidates:
                continue
            frozen = self.db.execute("SELECT * FROM ru_goal_revisions WHERE id=? AND revision=? AND epoch=?",
                                     (goal["id"], binding["revision"], goal["epoch"])).fetchone()
            if frozen is None:
                continue
            try:
                evaluation = self.projection.exact_binding(node, body, frozen, binding["candidate"])
                score = self.projection.measure(node, body, evaluation, review["verdict"])["score"]
                finished = self.work[name]["stopped"] or 0
                scores[goal["id"]].append((binding["revision"], finished, name, Fraction(score["correct"], score["total"]), score["total"]))
            except SOURCE_ERRORS:
                continue
        for goal, observed in scores.items():
            target = Fraction(self.goals[goal]["body"]["target"])
            earlier, comparable_total = None, None
            for _, _, name, score, total in sorted(observed):
                if comparable_total is None:
                    comparable_total = total
                if total != comparable_total:
                    continue
                if earlier is not None and earlier[1] < target <= score and not self.replica(name):
                    return earlier[0], name
                if earlier is None or score > earlier[1]:
                    earlier = name, score
        return None

    def visible(self, evidence):
        peers = {fingerprint(ref) for relation in self.network["relations"] for ref in relation["evidence"]}
        return all((ref.get("task") in self.work if ref["kind"] == "task" else fingerprint(ref) in peers) for ref in evidence)

    def analyze(self, *, detailed):
        states = {name: self.queued(name) for name in self.work}
        meaningful = [name for name in self.reviews if self.outcome_changed(name)]
        meaningful.sort(key=lambda name: self.reviews[name]["event"]["at"], reverse=True)
        outcomes = []
        if detailed:
            outcomes = [{"task": name, "state": self.reviews[name]["verdict"]["state"],
                         "finding": self.reviews[name]["verdict"].get("failure") or self.reviews[name]["verdict"].get("outcome"),
                         "evidence": self.reviews[name]["proof"]} for name in meaningful[:12]]
        detectors, offers = [], []

        def signal(kind, mode, title, reason, action, refs, subject):
            detectors.append(detector(kind, "observed", reason, refs))
            offers.append(offer(kind, mode, title, reason, action, refs, subject))

        def ref(name):
            return self.reference(name, states[name][1])

        ready = [name for name, (state, _) in states.items() if state == "cpu-eligible"]
        gpu = [name for name, (state, _) in states.items() if state == "gpu-blocked"]
        if breakthrough := self.breakthrough():
            earlier, later = breakthrough
            signal("confirm-breakthrough", "scientific-confirmation", "Plan independent confirmation",
                   "Current, reviewed development results cross the frozen goal target in the same cohort.",
                   "Preregister fair baselines, critical ablations, fresh seeds and independent corroboration.",
                   [self.reviews[name]["proof"] for name in (earlier, later)], self.nodes[later][1]["goal"]["id"])
        elif any(self.reviews[name]["verdict"].get("statistics", {}).get("first_crossing") is not None and
                 self.nodes[name][1].get("mode") != "confirmation" for name in meaningful):
            name = next(name for name in meaningful if self.reviews[name]["verdict"].get("statistics", {}).get("first_crossing") is not None
                        and self.nodes[name][1].get("mode") != "confirmation")
            signal("confirm-breakthrough", "scientific-confirmation", "Plan independent confirmation",
                   "A reviewed discriminating result crossed its preregistered paired evidence boundary.",
                   "Plan independent confirmation with fresh units, controls and a frozen analysis.",
                   [self.reviews[name]["proof"]], self.nodes[name][0]["question"])

        for waiting in gpu:
            alternative = self.selected_probe([name for name in ready if name in self.nodes and self.same_lineage(waiting, name)])
            if alternative is not None:
                signal("gpu-alternative", "rapid-validation", "Advance a related CPU test",
                       "The scheduler records a GPU admission blocker and a related CPU test has current approval and checked inputs.",
                       f"Consider approved CPU task {alternative} under the existing admission checks while the GPU task waits.",
                       [ref(waiting), ref(alternative)], waiting)
                break
        else:
            detectors.append(detector("gpu-alternative", "unknown" if gpu else "clear",
                                      "A relevant CPU alternative is unverified." if gpu else "No current GPU blocker is evidenced.",
                                      [ref(name) for name in gpu[:2]]))

        for name, (state, _) in states.items():
            if state != "dependency-blocked" or name not in self.nodes or self.replica(name):
                continue
            _, body = self.nodes[name]
            goal = body.get("goal")
            candidate = self.candidates.get((goal["id"], goal.get("candidate"))) if goal else None
            if not candidate or candidate["baseline"] or self.work[name]["spec"]["gpu"] is None:
                continue
            frozen = next((dep["task"] for dep in self.work[name]["spec"]["deps"] if dep["require"] == "acceptance" and
                           dep["task"] in self.work and dep["task"] in self.nodes and
                           self.nodes[dep["task"]][1].get("mode") == "exploration" and not self.discriminator(dep["task"]) and
                           dep["task"] not in self.reviews), None)
            if frozen:
                signal("review-frozen-gate", "rapid-validation", "Review the candidate's frozen prerequisite",
                       "A registered learning candidate waits on acceptance of a probe whose predictions cannot distinguish the registered rivals.",
                       "Ask whether a bounded end-to-end comparison would answer the scientific question. Use a new approved protocol for any change.",
                       [ref(name), ref(frozen)], name)
                break

        for name in ready:
            if name not in self.nodes or self.replica(name):
                continue
            current = self.work[name]["spec"]
            match = next((prior for prior, review in self.reviews.items() if prior != name and
                          review["verdict"]["state"] in ("accepted", "paired_reviewed") and self.same_lineage(name, prior) and
                          self.scientific_key(name, exact=True) == self.scientific_key(prior, exact=True) and
                          command_identity(current) == command_identity(self.work[prior]["spec"])), None)
            if match:
                signal("avoid-repeat", "rapid-validation", "Reassess an equivalent repeat",
                       "An approved test repeats the frozen scientific design, executable and inputs of a currently reviewed result.",
                       "Reuse the existing review if the scope still fits. Record fresh units or a distinct discriminator when a repeat is needed.",
                       [self.reviews[match]["proof"], ref(name)], [match, self.scientific_key(name, exact=True)])
                break

        groups = defaultdict(list)
        for name in self.work:
            if name in self.nodes:
                groups[("question", self.nodes[name][0]["question"])].append(name)
            elif self.work[name]["spec"]["parent"]:
                groups[("parent", self.work[name]["spec"]["parent"])].append(name)
        for lineage, names in groups.items():
            if any(name in meaningful or self.work[name]["state"] in RUNNING for name in names):
                continue
            designs = defaultdict(list)
            for name in names:
                if (name in self.reviews and not self.replica(name) and
                        self.reviews[name]["verdict"]["state"] in ("accepted", "paired_reviewed")):
                    designs[self.scientific_key(name, exact=False)].append(name)
            repeats = next((records for records in designs.values() if len(records) >= 3 and len({
                self.scientific_key(name, exact=True) for name in records}) >= 2), None)
            if repeats:
                signal("conservatism", "radical-exploration", "Compare a structural alternative",
                       "Three reviewed experiments in the same lineage vary the intervention while retaining the same discrimination design.",
                       "Preregister a competing mechanism or architecture with a distinct prediction and a proportionate first test.",
                       [self.reviews[name]["proof"] for name in repeats[-3:]], lineage)
                break
        else:
            detectors.append(detector("conservatism", "unknown", "No verified sequence supports an inference about research conservatism."))

        for lineage, names in groups.items():
            eligible = [name for name in names if states[name][0] in ("cpu-eligible", "claimable")]
            busy = any(self.work[name]["state"] in RUNNING or self.work[name]["stopped"] is not None or name in meaningful
                       for name in names)
            externally_blocked = any(states[name][0] in ("parked", "gpu-blocked", "dependency-blocked", "dependency-unverified",
                                                         "resource-unverified", "blocked") for name in names)
            if len(eligible) < 3 or busy or externally_blocked:
                continue
            oldest = sorted(eligible, key=lambda name: states[name][1]["at"])[:3]
            if self.now - states[oldest[-1]][1]["at"] < PLANNING_AGE:
                continue
            signal("stagnation", "rapid-validation", "Select one eligible discriminating step",
                   "Three declared steps in one lineage have stayed eligible for three days without a recorded execution or discriminating outcome.",
                   "Choose one bounded declared step whose outcome could change the next research decision.",
                   [ref(name) for name in oldest], lineage)
            break
        else:
            detectors.append(detector("stagnation", "clear" if meaningful else "unknown",
                                      "Current review records a material outcome." if meaningful else "Execution, prerequisites or elapsed eligible time do not establish stagnation.",
                                      [self.reviews[name]["proof"] for name in meaningful[:2]]))

        negative = next((name for name in meaningful if self.reviews[name]["verdict"]["state"] == "rejected"), None)
        if negative:
            signal("learn-from-negative", "mechanism-discovery", "Follow the reviewed negative result",
                   "An independent scientific review classified a material limitation of the declared mechanism or design.",
                   "Derive a competing explanation and a new prediction from the failed condition.",
                   [self.reviews[negative]["proof"]], self.nodes[negative][0]["question"])
        accepted = [name for name in meaningful if self.reviews[name]["verdict"]["state"] in ("accepted", "paired_reviewed")]
        for first in accepted:
            second = next((name for name in accepted if first != name and self.same_lineage(first, name) and
                           self.scientific_key(first, exact=False) != self.scientific_key(name, exact=False) and
                           not self.replica(first) and not self.replica(name)), None)
            if second:
                signal("test-integration", "integration", "Test whether two reviewed mechanisms compose",
                       "Distinct scientific designs in the same question have independently reviewed discriminating outcomes.",
                       "Compare each mechanism and their combination under matched controls to test compatibility.",
                       [self.reviews[name]["proof"] for name in (first, second)], self.nodes[first][0]["question"])
                break

        overlap = next((relation for relation in self.network["relations"] if relation["state"] == "potential-overlap"), None)
        if overlap:
            signal("differentiate-overlap", "radical-exploration", "Check for distinct mechanisms or deliberate replication",
                   "An authorized published research question overlaps. Independent replication and joint work need an explicit scope.",
                   "Compare the released mechanisms and choose a distinct prediction, complementary task, or disclosed replication.",
                   overlap["evidence"], overlap["project"])
        if not offers:
            target = self.selected_probe([name for name in ready if name in self.nodes and not self.replica(name)])
            if target:
                signal("validate-candidate", "rapid-validation", "Review an approved discriminating test",
                       "A bounded CPU experiment has checked inputs and distinguishes registered rival predictions.",
                       f"Consider approved task {target} under the existing admission checks and preserve the resulting evidence.",
                       [ref(target)], target)
        if not detailed:
            return detectors, offers, None, None
        work = [{"id": name, "state": states[name][0], "evidence": ref(name)} for name in list(states)[:24]]
        candidates = []
        for name in self.work:
            if name not in self.nodes:
                continue
            node, body = self.nodes[name]
            review = self.reviews.get(name)
            candidates.append({"id": node["id"], "task": name, "question": node["question"], "protocol": node["digest"],
                               "mode": body.get("mode", "investigation"), "state": states[name][0],
                               "review": review["verdict"]["state"] if review else None,
                               **({"goal": body["goal"]} if "goal" in body else {})})
            if len(candidates) == 24:
                break
        progress = {"counts": dict(Counter(state for state, _ in states.values())), "work": work, "outcomes": outcomes}
        return detectors, offers, progress, candidates


def command_identity(spec):
    # Output paths are unique by construction, even when two tasks run an otherwise identical comparison.
    outputs = set(spec["artifacts"]) | {spec["receipt"], spec["checkpoint"]}
    argv = []
    for argument in (spec["argv"] or [])[1:]:
        flag, equals, value = argument.partition("=")
        value = value if equals else flag
        if value in outputs:
            argv.append((flag if equals else "", "output"))
        elif value in spec["inputs"]:
            argv.append((flag if equals else "", "input", spec["inputs"][value]))
        else:
            argv.append(argument)
    return fingerprint([spec["exe_sha256"], argv, spec["cwd"], sorted(spec["inputs"].values()), spec["gpu"], spec["resources"]])


class Behavior:
    def __init__(self, store):
        self.store, self.db = store, store.db
        self.project = Project(store)
        self.identity = self.project.scope or checkout_digest(store.project)
        self.now = wall()
        self.goal_focus = None

    def _network_path(self):
        path = os.environ.get("OMP_RU_ASSETS_NETWORK")
        return self.store.network_path or (Path(path) if path else None)

    def _scope(self, data, origin):
        root = data.get("session")
        if root is not None:
            require(isinstance(root, str) and root and root == clean_label(root), "invalid branch root session")
        question = ident(data["question"]) if data.get("question") is not None else None
        focus = ident(data["focus"]) if data.get("focus") is not None else None
        self.scope_projection = None
        self.goal_focus = None
        self.caller = None
        if origin is not None:
            _, canonical, *_ = validate_origin(origin)
            require(canonical and root in (None, canonical), "behavior scope is outside the native branch")
            require(self.project.ready, "join the project first")
            self.caller = self.project.participant(origin, join=False)[0]
            root = canonical
        if root is not None:
            require(self._root_origin(root) is not None or origin is None and self._registered_root(root),
                    "behavior requires a registered project branch root")
        if self.caller is not None and "question" not in data and "focus" not in data:
            question, focus = self._current_context(root, (self.caller,))
        return {"project": self.identity, "session": root, "question": question, "focus": focus}

    def _current_context(self, root, actors):
        has_science = self.project.has_table("ru_experiments")
        for actor in actors:
            if selected := Goals(self.store).current_focus(actor):
                self.goal_focus = selected
                return None, selected["id"]
            claimed = self.db.execute("""SELECT a.task FROM ru_assignments a JOIN tasks t ON t.id=a.task
                WHERE a.owner=? AND t.state='claimed'""", (actor,)).fetchone()
            if claimed is None:
                continue
            if self.scope_projection is None:
                self.scope_projection = GoalSnapshot(self.store)
            name = claimed["task"]
            if self.scope_projection.mail.public_task(name):
                node = self.db.execute("SELECT question FROM ru_experiments WHERE task=?", (name,)).fetchone() if has_science else None
                return (node["question"] if node else None), name
        if not has_science:
            return None, None
        # A question enters the development context once a current public experiment supports it.
        latest = self.db.execute("""SELECT r.task,r.name,json_extract(r.data,'$.question') AS question FROM events r
            JOIN ru_participants p ON p.session=json_extract(r.data,'$.session') AND p.root=?
            WHERE r.name IN ('science_question_registered','science_experiment_registered')
            AND json_extract(r.data,'$.root')=? ORDER BY r.seq DESC""", (root, root))
        for event in latest:
            if self.scope_projection is None:
                self.scope_projection = GoalSnapshot(self.store)
            public = self.scope_projection.mail.public_task
            if event["name"] == "science_experiment_registered":
                if event["task"] and public(event["task"]):
                    return event["question"], None
            elif any(public(row[0]) for row in self.db.execute("SELECT task FROM ru_experiments WHERE question=?", (event["question"],))):
                return event["question"], None
        return None, None

    def _root_origin(self, root):
        if root is None or not self.project.ready:
            return None
        row = self.db.execute("SELECT session,root,native,role,depth FROM ru_participants WHERE session=? AND root=? AND depth=0 AND role='main'",
                              (root, root)).fetchone()
        return dict(row) if row else None

    def _registered_root(self, root, *, native=None):
        path = self._network_path()
        if path is None:
            return False
        try:
            with Network(path, self.store.project, read_only=True) as network, network.transaction():
                network.enrolled()
                row = network.db.execute("""SELECT native,parent FROM actors WHERE project=? AND session=? AND root=?
                    AND role='main' AND depth=0 AND status<>'closed'""", (network.project_id, root, root)).fetchone()
                return row is not None and (native is None or tuple(row) == (native, None))
        except SOURCE_ERRORS:
            return False

    def _state(self, scope):
        empty = {"revision": 0, "setting": "auto", "mode": None, "reason": None}
        if not self.project.has_table("ru_behavior_settings"):
            return empty
        session, question, focus = scope_key(scope)
        order = dict.fromkeys(((session, question, focus), (session, "", focus), (session, question, ""), (session, "", ""),
                               ("", question, focus), ("", "", focus), ("", question, ""), ("", "", "")))
        for index, key in enumerate(order):
            row = self.db.execute(f"SELECT revision,body FROM ru_behavior_settings WHERE {WHERE_SCOPE}", key).fetchone()
            if row:
                return {"revision": row["revision"] if index == 0 else 0, "configuredRevision": row["revision"],
                        "sourceScope": dict(zip(("session", "question", "focus"), (value or None for value in key))),
                        **json.loads(row["body"])}
        return empty

    def _policy(self, scope, origin=None, *, child=None):
        path, registry = (os.environ.get(key) for key in ("OMP_RU_ASSETS_DB", "OMP_RU_ASSETS_NETWORK"))
        enrolled = self.store.setting("rpg_catalog")
        base = {"mode": None, "source": "default", "rule": None, "stage": None, "reason": None, "recheckAt": None}
        if not (path or registry or enrolled):
            return base
        try:
            require(path and registry, "RPG authority unavailable")
            root = scope["session"]
            origin = origin or self._root_origin(root)
            with Assets(path, registry, self.store.project, origin=origin, operator=origin is None, read_only=True) as assets, assets.transaction():
                require(enrolled in (None, assets.anchor), "RPG authority changed")
                service = Principles(assets)
                if child is not None:
                    for member in (origin, child):
                        row = assets.network.db.execute("""SELECT root,native,parent,role,depth FROM actors
                            WHERE project=? AND session=?""", (assets.project, member["session"])).fetchone()
                        require(row is None or all(row[key] == member.get(key) for key in row.keys()),
                                "network session identity changed")
                    # Assets uses the authenticated root. Applicability uses the child's native identity.
                    actor = fingerprint([assets.project, child["session"]])[:32]
                    service.own = Context(assets.project, child["session"], root, actor, child["role"], None)
                context = {"task_kind": "experiment"}
                if root and origin is None:
                    context["session"] = root
                applicable = service.effective(context)
                base["recheckAt"] = applicable["recheck_at"]
                selected, stages = [], []
                for card in applicable["principles"]:
                    row = service.row(card["id"], card["version"])
                    if not row["released"] or row["state"] != "active":
                        continue
                    if row["scope"] == "stage":
                        stages.append(row)
                    effect = policy(row).get("effect")
                    if effect and effect["key"] == "rbg-mode":
                        selected.append((row, effect["value"]))
                order = lambda row: (LEVELS.index(row["level"]), -SCOPES.index(row["scope"]), -row["priority"], row["id"])
                if stages:
                    stage = min(stages, key=order)
                    base["stage"] = {"id": stage["id"], "version": stage["version"], "scope": "stage"}
                if applicable["blocked"] or len({value for _, value in selected}) > 1:
                    return base | {"source": "unavailable", "reason": "Applicable RPG principles require operator resolution."}
                if selected:
                    row, mode = min(selected, key=lambda item: order(item[0]))
                    rule = {key: row[key] for key in ("id", "version", "scope", "level")}
                    if mode not in MODES:
                        return base | {"source": "unavailable", "rule": rule, "reason": "The approved RPG behavior mode is unsupported."}
                    base.update(mode=mode, source="rpg", rule=rule, reason="Current applicable RPG behavior policy.")
                return base
        except SOURCE_ERRORS:
            return base | {"source": "unavailable", "reason": "The configured RPG authority could not be verified."}

    def network_view(self, scope, questions):
        unknown = {"state": "unknown", "relations": []}
        path = self._network_path()
        if path is None or scope["session"] is None:
            return unknown
        try:
            with Network(path, self.store.project, read_only=True) as network, network.transaction():
                network.enrolled()
                local = network.db.execute("SELECT id,profile FROM actors WHERE project=? AND session=? AND root=? AND status<>'closed'",
                                           (network.project_id, scope["session"], scope["session"])).fetchone()
                if local is None:
                    return unknown
                profile = json.loads(local["profile"])
                published = {text_key(profile["question"])} if profile.get("availability") and profile.get("question") else set()
                selected = {text_key(question["body"]["question"]) for question in questions.values()}
                if scope["question"] or scope["focus"]:
                    published &= selected
                tags = set(profile.get("tags", [])) if published else set()
                if not published:
                    return unknown
                relations = []
                for row in network.db.execute("""SELECT p.id FROM projects p JOIN grants g ON
                    (g.a=? AND g.b=p.id OR g.b=? AND g.a=p.id) WHERE EXISTS
                    (SELECT 1 FROM json_each(g.scopes) WHERE value='discover') ORDER BY p.id""",
                                              (network.project_id, network.project_id)):
                    for peer in network.db.execute("""SELECT id,project,profile FROM actors WHERE project=? AND status<>'closed'
                        AND json_extract(profile,'$.availability')=1 AND json_type(profile,'$.question')='text' ORDER BY id LIMIT 32""", (row["id"],)):
                        remote = json.loads(peer["profile"])
                        question = text_key(remote["question"])
                        shared = sorted(tags.intersection(remote.get("tags", [])))
                        if question not in published and not shared:
                            continue
                        name = network.project_name(peer["project"])
                        ref = {"kind": "network-profile", "project": name, "actor": peer["id"], "digest": fingerprint(remote)}
                        relation = self._relation(network, local["id"], peer, question, published)
                        if relation:
                            state, authority = relation
                            evidence = [ref, authority]
                            reason = "A current, granted joint record explicitly scopes this relationship."
                        elif question in published:
                            state, evidence = "potential-overlap", [ref]
                            reason = "The released question matches. The underlying mechanism and independence are unverified."
                        else:
                            state, evidence = "unknown", [ref]
                            reason = "Released tags overlap. Tags alone do not establish scientific overlap."
                        relations.append({"project": name, "state": state, "reason": reason, "evidence": evidence})
                        if len(relations) == 16:
                            return {"state": "observed", "relations": relations, "capped": True}
                return {"state": "observed" if relations else "unknown", "relations": relations}
        except SOURCE_ERRORS:
            return unknown

    def _relation(self, network, actor, peer, question, published):
        if question not in published:
            return None
        project = network.project_name(peer["project"])
        if network.allowed(network.project_id, peer["project"], "delegation"):
            requests = network.db.execute("""SELECT id,revision,scope,pins,json_extract(document,'$.question') AS question
                FROM requests WHERE state IN ('accepted','in_progress','delivered')
                AND (sender=? AND recipient=? OR recipient=? AND sender=?) ORDER BY id DESC LIMIT 16""",
                                          (actor, peer["id"], actor, peer["id"]))
            for row in requests:
                if (not network.allowed(network.project_id, peer["project"], "delegation", row["id"]) or
                        text_key(row["question"]) != question):
                    continue
                pins = json.loads(row["pins"])
                if pins and (not network.allowed(network.project_id, peer["project"], "knowledge", row["id"]) or
                             not self._visible_pins(pins)):
                    continue
                relation = {"replication": "independent-replication", "complementary": "complementary-work"}.get(row["scope"], "collaboration")
                return relation, {"kind": "network-request", "project": project, "id": row["id"],
                                  "revision": row["revision"], "pins": [[pin["id"], pin["version"]] for pin in pins]}
        for row in network.db.execute("""SELECT id,title FROM teams WHERE EXISTS
            (SELECT 1 FROM json_each(members) WHERE value=?) AND EXISTS
            (SELECT 1 FROM json_each(members) WHERE value=?) ORDER BY id DESC LIMIT 16""", (actor, peer["id"])):
            if text_key(row["title"]) == question and network.allowed(network.project_id, peer["project"], "team", row["id"]):
                return "collaboration", {"kind": "network-team", "project": project, "id": row["id"]}
        return None

    def _visible_pins(self, pins):
        # Admission to the Network verified the documents for both parties. Recheck their exact current released identity
        # and local audience in the shared bank, without opening any peer source ledger.
        knowledge = Knowledge(self.store)
        try:
            with knowledge.bank() as db:
                audience = knowledge.owner(db, self.store)
                collection = db.execute("SELECT id FROM collection").fetchone()[0]
                for pin in pins:
                    if pin["collection"] != collection or pin["digest"] != revision_id(collection, pin["id"], pin["version"]):
                        return False
                    if not db.execute("""SELECT 1 FROM revisions r JOIN audience a ON a.item=r.id AND a.version=r.version
                        WHERE r.id=? AND r.version=? AND r.current=1 AND a.project=? AND r.kind=?""",
                                      (pin["id"], pin["version"], audience, pin["kind"])).fetchone():
                        return False
                return True
        except SOURCE_ERRORS:
            return False

    def _effective(self, scope, state, base, snapshot, candidate, origin):
        recommended = candidate["mode"] if candidate and candidate["state"] in LIVE else None
        effective = base | {"recommended": None}
        if state["setting"] == "pause":
            effective.update(mode=None, source="paused", reason=state["reason"], recommended=None)
        elif base["source"] != "unavailable":
            hard = base["rule"] is not None and base["rule"]["level"] == "HARD"
            if state["setting"] == "override" and not hard:
                effective.update(mode=state["mode"], source="operator-override", reason=state["reason"])
            elif recommended and not hard and state["setting"] == "auto" and state.get("configuredRevision"):
                effective.update(mode=recommended, source="evidence", reason=candidate["reason"], recommended=recommended)
            elif not effective["mode"]:
                if state["mode"]:
                    effective.update(mode=state["mode"], source="operator-strategy", reason=state["reason"])
                elif snapshot and snapshot.goals:
                    goal = next(iter(snapshot.goals.values()))
                    effective.update(mode="rapid-validation", source="goal", reason="A revisioned goal is bound to this research scope.",
                                     goal={key: goal[key] for key in ("id", "version")})
                elif snapshot and snapshot.questions:
                    question = next(iter(snapshot.questions.values()))
                    effective.update(mode="mechanism-discovery", source="discovery", reason="A frozen question and its experimental lineage are in scope.",
                                     question={key: question[key] for key in ("id", "version")})
                elif state.get("configuredRevision"):
                    effective.update(mode="mechanism-discovery", reason="The operator enabled automatic research behavior for this scope.")
            if snapshot and snapshot.goals and "goal" not in effective:
                goal = next(iter(snapshot.goals.values()))
                effective["goal"] = {key: goal[key] for key in ("id", "version")}
            if snapshot and snapshot.questions and "question" not in effective:
                question = next(iter(snapshot.questions.values()))
                effective["question"] = {key: question[key] for key in ("id", "version")}
            if snapshot and origin is not None:
                actor = self.caller
                for name, task in snapshot.work.items():
                    meta = snapshot.metadata.get(name, {})
                    if task["state"] == "claimed" and meta.get("owner") == actor:
                        effective["task"] = {"id": name, "version": meta["revision"]}
                        break
        if candidate and candidate["state"] in LIVE and candidate.get("expires") is not None:
            deadline = candidate["expires"]
            if effective["recheckAt"] is None or deadline < effective["recheckAt"]:
                effective["recheckAt"] = deadline
        effective["version"] = fingerprint(["research-behavior/v1", scope, state.get("sourceScope"), state.get("configuredRevision", 0),
                                            {key: value for key, value in effective.items() if key != "recheckAt"}])
        return effective

    def _offers(self, scope):
        if not self.project.has_table("ru_behavior_offers"):
            return []
        return list(self.db.execute(f"SELECT * FROM ru_behavior_offers WHERE {WHERE_SCOPE} ORDER BY event DESC", scope_key(scope)))

    def _planned(self, scope, state, snapshot, raw, rows):
        by_id = {row["id"]: row for row in rows}
        recent = {}
        for row in rows:
            if row["state"] != "deduplicated" and row["cooldown"] > self.now and snapshot.visible(json.loads(row["body"])["evidence"]):
                recent.setdefault(row["equivalent"], row)
        planned = []
        for item in raw:
            identity = fingerprint(["behavior-offer/v1", scope, state.get("sourceScope"), state.get("configuredRevision", 0), item])
            row = by_id.get(identity)
            duplicate = recent.get(item["equivalent"])
            if row is not None and row["state"] == "deduplicated" and duplicate is None:
                identity = fingerprint([identity, "retry-after-cooldown"])
                row = by_id.get(identity)
            state_name = row["state"] if row else "deduplicated" if duplicate else "suggested"
            if row is not None and state_name in LIVE and row["expires"] <= self.now:
                state_name = "expired"
            body = {**item, "id": identity, "state": state_name}
            body.pop("equivalent")
            if row is not None:
                body.update(json.loads(row["body"]) | {"state": state_name, "expires": row["expires"], "cooldownUntil": row["cooldown"]})
            planned.append((item["equivalent"], row, body))
        return planned

    def _history(self, scope, snapshot):
        if not self.project.has_table("ru_behavior_audit"):
            return []
        history = []
        for row in self.db.execute(f"SELECT body FROM ru_behavior_audit WHERE {WHERE_SCOPE} ORDER BY event DESC", scope_key(scope)):
            body = json.loads(row[0])
            if body.get("evidence") and (snapshot is None or not snapshot.visible(body["evidence"])):
                continue
            if body.get("rebuttalEvidence") and not snapshot.projection.public_sources(body["rebuttalEvidence"]):
                body.pop("rebuttalEvidence")
                body["reason"] = "The response rationale cites evidence which is unavailable."
            history.append(body)
            if len(history) == 24:
                break
        return history

    def _evaluate(self, scope, state, *, detailed=False, origin=None, base=None, prepared=None):
        if prepared is None:
            if base is None:
                base = self._policy(scope, origin) if detailed or state["setting"] != "pause" else {
                    "mode": None, "source": "default", "rule": None, "stage": None, "reason": None, "recheckAt": None}
            active = self._active(state, base)
            snapshot, detectors, raw = None, [], []
            progress, candidates = {"counts": {}, "work": [], "outcomes": []}, []
            if base["source"] != "unavailable" and (detailed or active):
                snapshot = ResearchSnapshot(self, scope, projection=self.scope_projection)
                if state["setting"] != "pause":
                    detectors, raw, progress, candidates = snapshot.analyze(detailed=detailed)
            prepared = base, snapshot, detectors, raw, progress, candidates
        base, snapshot, detectors, raw, progress, candidates = prepared
        active = self._active(state, base)
        if not active and not detailed:
            snapshot = None
        rows = self._offers(scope) if snapshot is not None else []
        planned = self._planned(scope, state, snapshot, raw, rows) if snapshot is not None and active else []
        current = next((item[2] for item in planned if item[2]["state"] in LIVE), None)
        candidate = current or next((item[2] for item in planned if item[2]["state"] != "deduplicated"), None)
        if candidate:
            candidate = self._public_response(snapshot, candidate) if detailed else {
                key: value for key, value in candidate.items() if key not in ("response", "rebuttalEvidence")
            }
        interventions = []
        if detailed and snapshot is not None:
            current_ids = {item[2]["id"] for item in planned}
            for row in rows:
                body = json.loads(row["body"])
                if not snapshot.visible(body["evidence"]):
                    continue
                status = row["state"]
                if status in LIVE and row["expires"] <= self.now:
                    status = "expired"
                elif status in LIVE and row["id"] not in current_ids:
                    status = "withdrawn"
                item = body | {"state": status, "expires": row["expires"], "cooldownUntil": row["cooldown"]}
                interventions.append(self._public_response(snapshot, item))
                if len(interventions) == 12:
                    break
        elif current and "expires" in current:
            interventions.append(candidate)
        effective = self._effective(scope, state, base, snapshot if active else None, candidate, origin)
        result = self._envelope(scope, state, effective, candidate, interventions, detectors if detailed else detectors[:4])
        if self.goal_focus is not None:
            result["goalFocus"] = self.goal_focus
            result["cursor"] = fingerprint([result["cursor"], self.goal_focus])
        if detailed:
            result.update(progress=progress, candidates=candidates, history=self._history(scope, snapshot), modes=list(MODES),
                          network=snapshot.network if snapshot else {"state": "unknown", "relations": []})
            result["cursor"] = fingerprint([result["cursor"], result["progress"], result["history"], result["network"],
                                           result["detectors"], result["interventions"], result["candidates"]])
        return result, planned, prepared, rows

    @staticmethod
    def _envelope(scope, state, effective, candidate, interventions, detectors):
        cursor = fingerprint(["behavior-view/v1", scope, state, effective["version"], candidate])
        return {"scope": scope, "state": state, "effective": effective, "candidate": candidate,
                "interventions": interventions, "detectors": detectors, "cursor": cursor}

    @staticmethod
    def _active(state, base):
        return (state["setting"] != "pause" and base["source"] != "unavailable" and
                bool(base["mode"] or state.get("configuredRevision")))

    @staticmethod
    def _public_response(snapshot, body):
        refs = body.get("rebuttalEvidence")
        if refs and not snapshot.projection.public_sources(refs):
            return {key: value for key, value in body.items() if key not in ("rebuttalEvidence", "response")}
        return body

    def view(self, data, origin=None):
        keys(data, READ_FIELDS, "behavior view")
        brief = read_flags(data)
        with nullcontext() if self.db.in_transaction else read_snapshot(self.store):
            scope = self._scope(data, origin)
            return self._evaluate(scope, self._state(scope), detailed=not brief, origin=origin)[0]

    def _joined_lineage(self, root, sessions, natives, role):
        if not self.project.ready:
            return {}
        positions = {session: index for index, session in enumerate(sessions)}
        depth = len(sessions) - 1
        joined = {}
        error = "native behavior lineage does not match the joined project"
        slots = ",".join("?" for _ in sessions)
        rows = self.db.execute(f"""SELECT id,session,root,native,parent,depth,role FROM ru_participants
            WHERE session IN ({slots}) OR (root=? AND native IN ({slots}))""", (*sessions, root, *natives))
        for row in rows:
            index = positions.get(row["session"])
            require(index is not None and index not in joined and row["root"] == root and
                    row["native"] == natives[index] and row["depth"] == depth - index, error)
            joined[index] = row
        for index, row in joined.items():
            if index == depth:
                require(row["role"] == "main" and row["parent"] is None, error)
            else:
                parent = joined.get(index + 1)
                require(parent is not None and row["parent"] == parent["id"] and row["role"] in TEAM_ROLES, error)
            if index == 0:
                require(row["role"] == role, error)
        return joined

    def startup(self, data, origin):
        """Read the policy for an exact native child after OMP has authenticated its live lineage."""
        keys(data, "parents", "behavior startup")
        keys(origin, "session root native parent depth role", "native behavior child")
        role = origin.get("role")
        require(isinstance(role, str) and role in STARTUP_ROLES, "session is outside the behavior startup roles")
        depth = bounded_int(origin.get("depth"), 1, 32, "Agent depth")
        parents = data.get("parents")
        require(isinstance(parents, list) and len(parents) == depth, "invalid native behavior lineage depth")
        members = [origin, *parents]
        for parent in parents:
            keys(parent, "session native", "native behavior parent")
        sessions, natives = (tuple(member.get(key) for member in members) for key in ("session", "native"))
        require(all(value and value == clean_label(value) for value in (*sessions, *natives)), "invalid native identity")
        root = origin.get("root")
        require(origin.get("parent") == natives[1] and root == sessions[-1], "invalid native behavior parent or root")
        require(len(set(sessions)) == len(set(natives)) == depth + 1, "aliased native behavior lineage")
        root_origin = {"session": root, "root": root, "native": natives[-1], "depth": 0, "role": "main"}

        with nullcontext() if self.db.in_transaction else read_snapshot(self.store):
            joined = self._joined_lineage(root, sessions, natives, role)
            require(depth in joined or self._registered_root(root, native=natives[-1]),
                    "behavior requires a registered project branch root")
            if 0 in joined:
                return self.view({"brief": True, "context": True}, origin)

            public_scope = {"project": self.identity, "session": root, "question": None, "focus": None}
            scope = public_scope
            self.scope_projection = None
            if self.project.ready:
                actors = (joined[index]["id"] for index in sorted(joined))
                question, focus = self._current_context(root, actors)
                scope = public_scope | {"question": question, "focus": focus}
            configured = self._state(scope)
            base = self._policy(scope, root_origin, child=origin)
            resolved = self._evaluate(scope, configured, base=base)[0]["effective"]

            # Keep the resolved version and its time boundary. The startup frame carries only policy.
            state = {key: configured[key] for key in ("revision", "setting", "mode", "configuredRevision") if key in configured}
            state["reason"] = None
            effective = {key: resolved[key] for key in ("mode", "source", "rule", "stage", "recheckAt", "version")}
            return self._envelope(public_scope, state, effective, None, [], []) | {"policyOnly": True}

    def _write_required(self):
        require(self.db.in_transaction and not self.store.read_only, "behavior writes require the project ledger transaction")

    def _setup(self):
        if not self.project.has_table("ru_behavior_settings"):
            for statement in SCHEMA:
                self.db.execute(statement)

    def _audit(self, scope, action, actor, detail):
        body = {"action": action, "actor": actor, "at": self.now, **detail}
        body["receipt"] = fingerprint([scope, body])
        event = self.store.event(None, "behavior_" + action, {"scope": scope, **body})
        self.db.execute("INSERT INTO ru_behavior_audit VALUES(?,?,?,?,?)", (event, *scope_key(scope), json_text(body)))
        return event

    def _record(self, scope, equivalent, row, body, state, *, actor="observer", reason=None, evidence=()):
        self._setup()
        item = {**body, "state": state}
        item.pop("expires", None)
        item.pop("cooldownUntil", None)
        if reason is not None:
            item["response"] = reason
        if evidence:
            item["rebuttalEvidence"] = list(evidence)
        previous = row["state"] if row else None
        event = self._audit(scope, state, actor, {"id": item["id"], "type": item["type"], "previous": previous,
                                                  "reason": reason or item["reason"], "evidence": item["evidence"],
                                                  **({"rebuttalEvidence": list(evidence)} if evidence else {})})
        cooldown = self.now + COOLDOWN if state in RESPONSES.values() else row["cooldown"] if row else self.now + COOLDOWN
        expires = row["expires"] if row else self.now + OFFER_LIFETIME
        self.db.execute("""INSERT INTO ru_behavior_offers VALUES(?,?,?,?,?,?,?,?,?,?,?)
            ON CONFLICT(id) DO UPDATE SET state=excluded.state,cooldown=excluded.cooldown,body=excluded.body,event=excluded.event""",
                        (item["id"], *scope_key(scope), equivalent, state, row["created"] if row else self.now,
                         expires, cooldown, json_text(item), event))

    def observe(self, data, origin=None):
        self._write_required()
        keys(data, READ_FIELDS, "behavior observation")
        read_flags(data)
        scope = self._scope(data, origin)
        state = self._state(scope)
        result, planned, prepared, rows = self._evaluate(scope, state, origin=origin)
        snapshot = prepared[1]
        if snapshot is None:
            return result | {"recorded": False}
        recorded = False
        live = next((body["id"] for _, _, body in planned if body["state"] in LIVE), None)
        for row in rows:
            if row["state"] not in LIVE or row["id"] == live:
                continue
            body = json.loads(row["body"])
            if not snapshot.visible(body["evidence"]):
                # A signal that becomes protected ceases to participate in even audit-output generation.
                continue
            expired = row["expires"] <= self.now
            self._record(scope, row["equivalent"], row, body, "expired" if expired else "withdrawn",
                         reason="The observation expired." if expired else "The current evidence superseded this intervention.")
            recorded = True
        for equivalent, row, body in planned:
            if row is None and (body["id"] == live or body["state"] == "deduplicated"):
                self._record(scope, equivalent, row, body, body["state"])
                recorded = True
        if recorded:
            result = self._evaluate(scope, state, origin=origin, prepared=prepared)[0]
        return result | {"recorded": recorded}

    def change(self, actor, operator, op, data, origin=None):
        self._write_required()
        require(type(operator) is bool and (operator and actor == "operator" or not operator and origin is not None),
                "behavior changes require the authenticated project actor")
        require(op in (*SETTINGS, *RESPONSES), "unknown behavior operation")
        require(operator or op in ("reject", "dismiss"), "this behavior operation requires the operator")
        if not operator:
            require(self.project.ready, "join the project first")
            require(self.project.participant(origin, join=False)[0] == actor, "behavior actor is outside the native branch")
        keys(data, f"{SCOPE} expected reason" + (" mode" if op in ("auto", "override") else
                                              " id evidence" if op in RESPONSES else ""), op)
        scope = self._scope(data, origin)
        state = self._state(scope)
        expected = bounded_int(data.get("expected"), 0, MAX_REVISION - 1, "expected behavior revision")
        require(expected == state["revision"], "behavior revision changed")
        reason = data.get("reason")
        require(isinstance(reason, str) and reason.strip() and len(reason) <= 800 and
                all(char.isprintable() or char in "\n\r\t" for char in reason), "record a behavior decision reason")
        reason = reason.strip()
        if op in SETTINGS:
            mode = data.get("mode")
            require(mode in MODES or mode is None and op != "override", "choose a supported behavior mode")
            if op == "override":
                policy_ = self._policy(scope, origin)
                require(not policy_["rule"] or policy_["rule"]["level"] != "HARD" or mode == policy_["mode"],
                        "override disagrees with a HARD RPG behavior rule")
            setting = {"setting": op, "mode": mode, "reason": reason}
            if expected and all(state[key] == value for key, value in setting.items()):
                return self._evaluate(scope, state, detailed=True, origin=origin)[0]
            self._setup()
            event = self._audit(scope, "setting", actor, {**setting, "revision": expected + 1})
            self.db.execute("""INSERT INTO ru_behavior_settings VALUES(?,?,?,?,?,?) ON CONFLICT(session,question,focus)
                DO UPDATE SET revision=excluded.revision,body=excluded.body,event=excluded.event""",
                            (*scope_key(scope), expected + 1, json_text(setting | {"updated": self.now}), event))
        else:
            identity = data.get("id")
            require(isinstance(identity, str) and DIGEST.fullmatch(identity), "invalid behavior intervention ID")
            result, planned, prepared, _ = self._evaluate(scope, state, origin=origin)
            snapshot = prepared[1]
            require(snapshot is not None, "no available behavior intervention")
            match = next((item for item in planned if item[2]["id"] == identity), None)
            require(match is not None and result["candidate"] is not None and result["candidate"]["id"] == identity,
                    "behavior intervention is unavailable or its evidence changed")
            equivalent, row, item = match
            refs = data.get("evidence", [])
            require(isinstance(refs, list) and len(refs) <= 8 and all(isinstance(ref, list) and len(ref) == 2 for ref in refs),
                    "cite up to eight exact evidence versions")
            if refs:
                refs = [[ident(name), bounded_int(version, 1, MAX_REVISION, "evidence version")] for name, version in refs]
                require(snapshot.projection.public_sources(refs), "behavior response evidence is unavailable")
                refs = snapshot.projection.evidence.refs(refs)
            disposition = RESPONSES[op]
            if item["state"] == disposition and item.get("response") == reason and item.get("rebuttalEvidence", []) == refs:
                return self._evaluate(scope, state, detailed=True, origin=origin)[0]
            require(item["state"] == "suggested" or item["state"] == "accepted" and op in ("dismiss", "reject"),
                    "behavior intervention is no longer open for a response")
            if row is None:
                self._record(scope, equivalent, None, item, "suggested")
                row = self.db.execute("SELECT * FROM ru_behavior_offers WHERE id=?", (identity,)).fetchone()
            self._record(scope, equivalent, row, item, disposition, actor=actor, reason=reason, evidence=refs)
        return self._evaluate(scope, self._state(scope), detailed=True, origin=origin)[0]
