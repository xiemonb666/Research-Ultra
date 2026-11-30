"""Frozen accuracy goals and public development progress on the project ledger."""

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
from scientific_discovery import LEGACY_MODE, Discovery
from task_protocol import (
    COLLAB_KIND, COLLAB_SCOPE, DIGEST, TaskError, bindings, bounded_int, fingerprint, ident,
    input_error, json_text, keys, relative, require,
)

MAX_REVISION = 2**31 - 1
MAX_COUNT = 2**53 - 1
MAX_METRIC = 16 * 1024
TARGET = re.compile(r"[0-9]{1,24}(?:[./][0-9]{1,24})?\Z")
FIELDS = "title target protocol owner nextAction"
OPERATIONS = {
    "goal_create": FIELDS,
    "goal_patch": "expected changes proposal sources reason",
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


def digest(value, name):
    require(isinstance(value, str) and DIGEST.fullmatch(value), f"{name} must be a SHA-256 digest")
    return value


def revision(value):
    return bounded_int(value, 1, MAX_REVISION, "goal revision")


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
    for name, check in (("title", lambda value: label(value, 120, "goal title")), ("target", target), ("protocol", protocol)):
        if name in raw:
            result[name] = check(raw[name])
    for name, limit in (("owner", 80), ("nextAction", 320)):
        if name in raw:
            result[name] = None if raw[name] is None else label(raw[name], limit, name)
    return result


def unique_object(pairs):
    result = dict(pairs)
    require(len(result) == len(pairs), "score artifact has duplicate JSON fields")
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
        task_revision = 1
        if self.todo:
            task_revision = self.db.execute("SELECT coalesce(max(revision),1) FROM ru_todo_revisions WHERE task=?",
                                            (row["id"],)).fetchone()[0]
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


class Goals:
    def __init__(self, store):
        self.store = store
        self.db = store.db

    def _ready(self):
        return self.db.execute("SELECT 1 FROM sqlite_schema WHERE name='ru_goal_revisions' AND type='table'").fetchone() is not None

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

    def bind_experiment(self, raw):
        keys(raw, "id revision candidate", "experiment goal binding")
        name, number, candidate = ident(raw.get("id")), revision(raw.get("revision")), ident(raw.get("candidate"))
        active = self._revision(name) if self._ready() else None
        require(active is not None and active["revision"] == number, "experiment must bind the active goal revision")
        self._candidate(name, candidate, number)
        cohort = json.loads(active["body"])["protocol"]["cohort"]
        require(not self._finalized(name, cohort), "goal cohort is finalized; choose a new development cohort")
        return {"id": name, "revision": number, "candidate": candidate, "cohort": cohort}

    def change(self, actor, operator, operation, data):
        require(self.db.in_transaction and not self.store.read_only, "goal changes require the task ledger write transaction")
        require(isinstance(actor, str) and actor and type(operator) is bool and operator == (actor == "operator"),
                "goal changes require the authenticated project actor")
        require(isinstance(operation, str) and operation in OPERATIONS, "unknown goal operation")
        require(operator or operation not in ("goal_create", "goal_reveal"), "this goal operation requires the operator")
        keys(data, f"id key {OPERATIONS[operation]}", operation)
        name, request = ident(data.get("id")), ident(data.get("key"))
        signature = fingerprint([operation, data])
        ready = self._ready()
        if ready:
            prior = self.db.execute("SELECT digest,result FROM ru_goal_requests WHERE actor=? AND key=?", (actor, request)).fetchone()
            if prior is not None:
                require(prior["digest"] == signature, "goal request key was already used for a different request")
                if operation == "goal_score":
                    GoalSnapshot(self.store).node(ident(data.get("experiment")), public=True)
                return json.loads(prior["result"])
        active = self._revision(name) if ready else None
        task = None
        if operation == "goal_create":
            require(active is None, "goal ID is already registered")
            body = {"owner": actor, "nextAction": None, **goal_fields({field: data[field] for field in FIELDS.split() if field in data})}
            require({"title", "target", "protocol"} <= body.keys(), "declare the goal title, target and protocol")
            if not ready:
                for statement in SCHEMA:
                    self.db.execute(statement)
            self.db.execute("INSERT INTO ru_goal_revisions VALUES(?,1,1,?)", (name, json_text(body)))
            result = {"id": name, "revision": 1}
        else:
            require(active is not None, "unknown research goal")
            result = {"id": name, "revision": active["revision"]}
            if operation == "goal_patch":
                result.update(self._patch(active, actor, operator, request, data))
            elif operation == "goal_candidate":
                result.update(self._add_candidate(active, actor, data))
            elif operation == "goal_note":
                result.update(self._note(active, actor, request, data))
            else:
                scored, task = self._score(active, data, reveal=operation == "goal_reveal")
                result.update(scored)
        self.db.execute("INSERT INTO ru_goal_requests VALUES(?,?,?,?)", (actor, request, signature, json_text(result)))
        self.store.event(task, operation, {"goal": name, "actor": actor, "revision": result["revision"]})
        return result

    def _sources(self, data):
        refs = message_refs({"evidence": data.get("sources", [])}).get("evidence", [])
        require(not refs or GoalSnapshot(self.store).public_sources(refs), "goal sources are unavailable")
        return refs

    def _patch(self, active, actor, operator, request, data):
        name, number = active["id"], active["revision"]
        require(revision(data.get("expected")) == number, "goal revision changed")
        reason = label(data["reason"], 320, "goal edit reason") if "reason" in data else None
        proposal = None
        if "proposal" in data:
            require(operator and "changes" not in data and "sources" not in data,
                    "only the operator may apply an exact goal proposal")
            proposal = digest(data["proposal"], "goal proposal ID")
            row = self.db.execute("SELECT revision,body,applied FROM ru_goal_entries WHERE id=? AND goal=? AND kind='proposal'",
                                  (proposal, name)).fetchone()
            require(row is not None and row["revision"] == number and row["applied"] is None, "goal proposal is unavailable or stale")
            item = json.loads(row["body"])
            self._sources(item)
            changes = item["changes"]
        else:
            changes = goal_fields(data.get("changes"))
            require(changes, "provide at least one goal change")
            sources = self._sources(data)
            if not operator:
                entry = fingerprint(["goal proposal", actor, request])
                body = {"actor": actor, "changes": changes, "sources": sources, "reason": reason}
                self.db.execute("INSERT INTO ru_goal_entries VALUES(?,?,?,'proposal',?,NULL)", (entry, name, number, json_text(body)))
                return {"proposal": entry, "status": "pending"}
        body = json.loads(active["body"])
        updated = {**body, **changes}
        require(updated != body, "goal fields are unchanged")
        before, after = body["protocol"], updated["protocol"]
        if before != after or body["target"] != updated["target"]:
            require(not self._finalized(name, after["cohort"]), "goal cohort is finalized; choose a new development cohort")
        new = bounded_int(number + 1, 1, MAX_REVISION, "next goal revision")
        epoch = new if before != after else active["epoch"]
        self.db.execute("INSERT INTO ru_goal_revisions VALUES(?,?,?,?)", (name, new, epoch, json_text(updated)))
        if proposal is not None:
            self.db.execute("UPDATE ru_goal_entries SET applied=? WHERE id=?", (new, proposal))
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
            disclosure.update(metric=evaluation["metric"], target=json.loads(frozen["body"])["target"], proof=fingerprint(proof))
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

    def view(self, data, *, compact=False):
        keys(data, "id after revision detail", "goal view")
        detail = data.get("detail", not compact)
        require(type(detail) is bool, "goal detail must be Boolean")
        name = ident(data["id"]) if "id" in data else None
        number = revision(data["revision"]) if "revision" in data else None
        require(name is not None or number is None, "select a goal when requesting a revision")
        after = digest(data["after"], "goal view cursor") if "after" in data else None
        with nullcontext() if self.db.in_transaction else read_snapshot(self.store):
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
            # Scope the digest to this checkout and this public projection. Ledger event numbers,
            # excluded trials, and undisclosed holdout state never participate.
            cursor = fingerprint(["research-goals/v1", str(self.store.project), name, number, detail, goals])
            if after == cursor:
                return {"goals": [], "cursor": cursor, "unchanged": True}
            return {"goals": goals, "cursor": cursor}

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
        result = {"id": name, "revision": number, **body, "baseline": baseline,
                  "development": {"best": best, "latest": scores[-1][1] if scores else None,
                                  "distance": str(max(Fraction(0), Fraction(body["target"]) - accuracy(best))) if best else None,
                                  "deltaFromBaseline": str(accuracy(best) - accuracy(baseline)) if best and baseline else None}}
        if not detail:
            return self._brief(result, candidates.values())
        notes, proposals = [], []
        for row in self.db.execute("SELECT * FROM ru_goal_entries WHERE goal=? AND revision<=? ORDER BY rowid", (name, number)):
            item = json.loads(row["body"])
            if not snapshot.public_sources(item["sources"]):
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
                status = "applied" if applied is not None else "pending" if row["revision"] == active else "stale"
                proposals.append({"id": row["id"], "expected": row["revision"], **item, "status": status,
                                  **({"appliedRevision": applied} if applied is not None else {})})
        reveals = [json.loads(row[0]) for row in self.db.execute("SELECT disclosure FROM ru_goal_reveals WHERE goal=? AND epoch=?"
                                                                 " AND revision<=? ORDER BY revision", (name, epoch, number))]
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
            candidate = candidates.get(body["goal"]["candidate"])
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


def accuracy(score):
    return Fraction(score["correct"], score["total"])
