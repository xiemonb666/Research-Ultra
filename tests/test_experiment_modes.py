"""Experiment modes, independent review and prerequisites on temporary ledgers."""

import json
import os
import sqlite3
import sys
import tempfile
import unittest
from base64 import b64encode
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "assets/agent/research-ultra"))

from release_health import knowledge_state, probe
from research_goals import GOAL_HELD, Goals
from research_knowledge import Knowledge
from research_project import Project
from scientific_discovery import AXES, Discovery
from task_protocol import COLLAB_SCOPE, KNOWLEDGE_ENV, NETWORK_ENV, Store, TaskError, attest, fingerprint, json_text, sha256
from tasks import Attempt, Scheduler, select_step


class ExperimentModes(unittest.TestCase):
    budget = {"seconds": 9, "quota": 0, "gpu_seconds": 0}
    controls = {"positive": "Exact rank oracle on an invertible matrix", "negative": "Rank-zero matrix"}
    predictions = {"rank": ["match"], "redundant": ["match"], "alias": ["miss"]}

    def setUp(self):
        self.enterContext(patch.dict(os.environ, {key: "" for key in
            (KNOWLEDGE_ENV, NETWORK_ENV, "OMP_RU_ASSETS_DB", "OMP_RU_ASSETS_NETWORK", "OMP_RU_WAVE_OWNER")}))
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="ru-modes-"))).resolve()
        self.project = self.root / "workspace"
        self.project.mkdir()
        with Store(self.project, create=True) as store, store.tx():
            Project(store, setup=True)
            Discovery(store).question({"id": "rank", "question": "Can removing a column alter rank?", "scope": "Frozen integer matrices",
                "knowledgeScope": {"topics": ["rank-diagnostics"], "facts": ["integer-matrices"]},
                "hypotheses": [{"id": "rank", "mechanism": "Independent basis", "conditions": "Full basis", "falsifier": "Rank falls"},
                    {"id": "redundant", "mechanism": "Dependent columns", "conditions": "Extra column", "falsifier": "Rank gain"},
                    {"id": "alias", "mechanism": "Broken index alias", "conditions": "Reordered columns", "falsifier": "Exact match", "risk": "high"}]})

    def command(self, name, value="match", **spec):
        body = "from pathlib import Path; import sys; Path(sys.argv[1]).write_text(sys.argv[2],encoding='ascii')"
        return {"id": name, "argv": [sys.executable, "-B", "-c", body, f"{name}.out", value], "timeout": 3,
                "resources": {"cpu": 1, "ram_mib": 64}, "artifacts": [f"{name}.out"], **spec}

    def submit(self, *tasks):
        with Store(self.project) as store:
            store.submit({"schema": 1, "limits": {"cpu": 1, "ram_mib": 128}, "tasks": list(tasks)})

    def approve(self, *tasks):
        with Store(self.project) as store:
            store.approve(list(tasks))

    def plan(self, task, mode=None, **fields):
        plan = {"id": task, "question": "rank", "task": task, "intervention": "Remove the last column", "stop": "One fixed comparison",
                "outcomes": ["match", "miss"], "upper": {**self.budget, "seconds": 3}}
        if mode is not None:
            plan["mode"] = mode
        if mode != "exploration":
            plan.update(controls=self.controls, predictions=self.predictions)
        if mode in ("investigation", "confirmation"):
            plan.update(mechanism="The column can remove a basis direction or expose aliasing", math="Rank is the dimension of the column span")
        return plan | fields

    def register(self, plan, *, operator=False):
        with Store(self.project) as store, store.tx():
            return Discovery(store).experiment(plan, allow_custodian=operator)

    def register_sealed(self, digest):
        public_key = bytes.fromhex("d75a980182b10ab7d54bfed3c964073a0ee172f3daa62325af021a68f707511a")
        wire_key = b64encode(b"\0\0\0\x0bssh-ed25519\0\0\0\x20" + public_key).decode("ascii")
        return self.register(self.plan("sealed", "investigation", custodian={"publicKey": "ssh-ed25519 " + wire_key,
                             "evaluatorSha256": fingerprint("independent evaluator"), "casesSha256": digest}), operator=True)

    def request(self, **view):
        return {"kind": "science", "data": {"question": "rank", "remaining": self.budget, **view}}

    def select(self, **view):
        with Store(self.project, read_only=True) as store:
            return select_step(store, self.request(**view))

    def status(self, *, public=True, **view):
        with Store(self.project, read_only=True) as store:
            return Discovery(store).status(self.request(**view)["data"], public_only=public)

    def run_tasks(self, *tasks, advance=None):
        with Store(self.project) as store:
            return Scheduler(store, self.root / "owner.json", "critical", 0, list(tasks), advance=advance).run()

    def review(self, receipt, *, passed=True):
        task, digest = receipt["experiment"], receipt["protocol"]
        review = {"protocol": digest, "outcome": "match", "note": "Checked the artifact against the integer oracle",
                  "checks": {axis: {"passed": passed or axis != "math", "witness": f"{task}.out",
                                    "observation": "Independent comparison with the reference"} for axis in AXES}}
        if not passed:
            review["failure"] = "implementation"
        path = f"{task}-{'pass' if passed else 'fail'}.json"
        (self.project / path).write_text(json_text(review), encoding="ascii")
        with Store(self.project) as store:
            attest(store, task, "acceptance" if passed else "evidence", path)

    def test_unscoped_discovery_explains_registration_and_catalog_health(self):
        with Store(self.project) as store, store.tx():
            project = store.setting(COLLAB_SCOPE)
            Discovery(store).question({"id": "ordinary", "question": "Does one exact row change the rank?", "scope": "Integer matrices",
                "hypotheses": [{"id": "same", "mechanism": "Redundant row", "conditions": "Spanned row", "falsifier": "Rank changes"},
                    {"id": "new", "mechanism": "Independent row", "conditions": "New pivot", "falsifier": "Rank remains"}]})
        view = self.status(question="ordinary")
        self.assertEqual((view["project"], view["id"], view["mode"], view["visibility"]), (project, "ordinary", "all", "public"))
        self.assertEqual((view["status"], view["experiments"]), ("no_visible_experiments", []))
        self.assertEqual(view["next_action"], {"tool": "research_project", "operation": "science_experiment",
                                              "data": {"question": "ordinary"}})
        self.assertEqual((view["knowledgeScope"], view["knowledge_status"], view["knowledge_matches"]), (None, "unavailable", []))

    def test_pending_and_conflicting_exploration_preserve_independent_dispatch(self):
        self.submit(self.command("a"), self.command("b"), self.command("c", deps=[{"task": "a", "require": "acceptance"}]))
        splits = {"rank": ["match"], "redundant": ["miss"], "alias": ["miss"]}
        a = self.register(self.plan("a", "exploration", predictions=splits))
        b = self.register(self.plan("b", "investigation"))
        self.register(self.plan("c", "investigation", predictions=splits))
        self.approve("a", "b", "c")
        explored = self.run_tasks(advance=self.request(mode="exploration"))
        self.assertEqual(explored["targets"], {"a": "succeeded"})
        self.assertEqual(explored["research_step"]["mode"], "exploration")
        self.assertNotIn("branches", explored["research_step"])

        pending = self.status()
        self.assertEqual(pending["experiments"][0]["result"]["state"], "awaiting_scientific_review")
        self.assertEqual(pending["experiments"][2]["ledger_blocker"], "acceptance: a not signed or revoked")
        first_choice = self.select()
        self.assertEqual(first_choice["task"], "b")

        self.review(a)
        accepted = self.status()
        self.assertEqual(accepted["experiments"][0]["result"]["state"], "accepted")
        self.assertEqual(accepted["frontier"]["remaining_hypotheses"], ["alias", "rank", "redundant"])
        self.assertEqual(accepted["relations"], [])
        self.assertNotIn("ledger_blocker", accepted["experiments"][2])
        self.assertEqual(self.select()["accepted_reviews"], first_choice["accepted_reviews"])
        exploration = self.status(mode="exploration")
        self.assertEqual([row["id"] for row in exploration["experiments"]], ["a"])
        self.assertIsNone(exploration["frontier"])

        self.review(a, passed=False)
        conflicting = self.status()
        self.assertEqual(conflicting["experiments"][0]["result"]["state"], "conflicting_reviews")
        self.assertEqual(conflicting["experiments"][2]["ledger_blocker"], "acceptance: a has conflicting scientific reviews")
        run = self.run_tasks(advance=self.request())
        self.assertEqual(run["targets"], {"b": "succeeded"})
        self.assertEqual(run["research_step"]["accepted_reviews"], first_choice["accepted_reviews"])
        self.assertFalse((self.project / "c.out").exists())
        self.assertEqual(self.select()["experiments"], ["b"])
        self.review(b)
        self.assertEqual(self.select(mode="investigation")["state"], "no_executable_step")
        with Store(self.project) as store:
            attest(store, "a", "evidence", None)
        resolved = self.status(mode="investigation")
        self.assertEqual([row["id"] for row in resolved["experiments"]], ["b", "c"])
        self.assertEqual(resolved["frontier"]["remaining_hypotheses"], ["rank", "redundant"])
        self.assertEqual(self.run_tasks(advance=self.request(mode="investigation"))["targets"], {"c": "succeeded"})

    def test_light_exploration_and_legacy_investigation_contract(self):
        self.submit(self.command("early"), self.command("legacy"))
        light = self.plan("early", "exploration")
        for submitted, error in (
            (light | {"mode": "Exploration"}, "experiment mode"),
            (light | {"upper": {**light["upper"], "seconds": None}}, "resource bounds"),
            (light | {"pairedSign": {}}, "paired sign inference"),
            (light | {"stop": ""}, "stopping rule"),
            (light | {"predictions": {"unknown": ["match"]}}, "registered hypotheses"),
        ):
            with self.subTest(error=error), self.assertRaisesRegex(ValueError, error):
                self.register(submitted)
        early = self.register(light)
        self.assertEqual(early["mode"], "exploration")
        legacy = self.plan("legacy", upper={**self.budget, "seconds": None},
                           predictions={key: ["match", "miss"] for key in self.predictions})
        frozen = self.register(legacy)
        self.assertNotIn("mode", frozen)
        [view] = self.status(mode="investigation")["experiments"]
        self.assertEqual(view["mode"], "investigation")
        with Store(self.project, read_only=True) as store:
            body, digest = store.db.execute("SELECT body,digest FROM ru_experiments WHERE id='legacy'").fetchone()
            expected = {key: legacy[key] for key in ("intervention", "stop", "controls", "outcomes", "predictions", "upper")}
            expected.update(evidence=[], task_digest=store.tasks()["legacy"]["digest"], pairedSign=None)
            self.assertEqual(json.loads(body), expected)
            self.assertEqual(digest, fingerprint([store.setting(COLLAB_SCOPE), "rank", "legacy", "legacy", None, expected]))
        self.assertEqual(self.status()["hypotheses"]["alias"]["risk"], "high")
        self.assertEqual(self.select(mode="exploration")["state"], "no_executable_step")
        self.approve("early")
        self.assertEqual(self.status(mode="exploration")["exploration_frontier"], ["early"])
        self.assertEqual(self.select(mode="exploration", remaining={**self.budget, "seconds": 2})["state"], "no_executable_step")
        self.assertEqual(self.select(mode="exploration")["task"], "early")
        with self.assertRaisesRegex(TaskError, "experiment mode"):
            self.status(mode=None)

    def test_structured_investigation_and_confirmation_prerequisites(self):
        needs_replica = [{"task": "replica", "require": "acceptance"}]
        self.submit(self.command("replica"), self.command("investigate"), self.command("confirm", deps=needs_replica),
                    self.command("unguarded", deps=[{"task": "replica", "require": "execution"}]))
        investigation = self.plan("investigate", "investigation")
        for change, error in (({"mechanism": ""}, "preregistered mechanism"), ({"math": None}, "preregistered math"),
            ({"intervention": ""}, "intervention"), ({"controls": {}}, "positive control"),
            ({"predictions": {"rank": ["match"]}}, "every frozen hypothesis"),
            ({"predictions": {key: ["match"] for key in self.predictions}}, "distinguish at least two")):
            with self.subTest(error=error), self.assertRaisesRegex(TaskError, error):
                self.register(investigation | change)
        self.register(investigation)

        design = {"baseline": {"method": "Exact rational elimination", "matching": "Same cases and resource budget",
                               "rationale": "Checks rank without the proposed shortcut"},
                  "keyAblations": ["ordering", "cutoff"], "ablations": {"ordering": "Reverse column order", "cutoff": "Disable truncation"},
                  "seeds": [19, 37], "corroboration": {"task": "replica", "basis": "Separate instrument and implementation"},
                  "metric": {"name": "Absolute rank discrepancy", "unit": "rank"},
                  "uncertainty": {"method": "Report exact limits over the frozen seed set", "conditions": "No excluded cases"}}
        with self.assertRaisesRegex(TaskError, "confirmation plan"):
            self.register(self.plan("confirm", "confirmation"))
        candidate = self.plan("confirm", "confirmation", confirmation=design)
        for change, error in (({"baseline": {"method": "arbitrary reference"}}, "baseline matching"),
            ({"ablations": {"ordering": "Reverse order"}}, "cover every key ablation"),
            ({"ablations": design["ablations"] | {"surplus": "Undeclared component"}}, "cover every key ablation"),
            ({"seeds": [12]}, "2..256 distinct seeds"), ({"seeds": [19, 19]}, "distinct seeds"),
            ({"seeds": [True, 19]}, "seed must be an integer"), ({"metric": {}}, "metric name"),
            ({"uncertainty": {"method": "Report limits"}}, "uncertainty conditions")):
            with self.subTest(error=error), self.assertRaisesRegex(TaskError, error):
                self.register(candidate | {"confirmation": design | change})
        with self.assertRaisesRegex(TaskError, "explicit acceptance dependency"):
            self.register(self.plan("unguarded", "confirmation", confirmation=design))
        receipt = self.register(candidate)
        self.assertEqual(receipt["mode"], "confirmation")
        with self.assertRaisesRegex(TaskError, "exploration cannot serve"):
            self.register(self.plan("replica", "exploration"))
        self.approve("confirm", "replica")
        [view] = self.status(mode="confirmation")["experiments"]
        self.assertEqual(view["confirmation"], design | {"keyAblations": ["cutoff", "ordering"]})
        self.assertEqual(view["ledger_blocker"], "acceptance: replica is queued")
        self.assertEqual(self.select(mode="confirmation")["state"], "no_executable_step")
        self.assertEqual(self.run_tasks("replica")["targets"], {"replica": "succeeded"})
        (self.project / "replica-check.txt").write_text("Independent rank oracle", encoding="ascii")
        with Store(self.project) as store:
            attest(store, "replica", "acceptance", "replica-check.txt")
        self.assertEqual(self.run_tasks(advance=self.request(mode="confirmation"))["targets"], {"confirm": "succeeded"})
        self.review(receipt)
        [view] = self.status(mode="confirmation")["experiments"]
        self.assertEqual(view["result"]["state"], "accepted")

    def test_accuracy_goal_binding_keeps_the_superseded_revision_as_history(self):
        self.submit(self.command("probe"), self.command("second"))
        cohort = fingerprint("frozen validation cases")
        goal = {"id": "quality", "revision": 1, "candidate": "variant"}
        with Store(self.project) as store, store.tx():
            goals = Goals(store)
            goals.change("operator", True, "goal_create", {"id": "quality", "key": "quality-create", "title": "Quality",
                "target": "0.9", "protocol": {"metric": "accuracy", "cohort": cohort}})
            goals.change("operator", True, "goal_candidate", {"id": "quality", "key": "variant-add", "candidate": "variant"})
        with self.assertRaises(TaskError):
            self.register(self.plan("second", "exploration", goal={"id": "quality", "revision": 1}))
        receipt = self.register(self.plan("probe", "exploration", goal=goal))
        with Store(self.project) as store, store.tx():
            Goals(store).change("operator", True, "goal_patch", {"id": "quality", "key": "quality-target", "expected": 1,
                                                               "changes": {"target": "0.91"}})
        with self.assertRaises(TaskError):
            self.register(self.plan("second", "exploration", goal=goal))
        scope = {"id": "quality", "revision": 1}
        [view] = self.status(mode="exploration", goal=scope)["experiments"]
        self.assertEqual(view["goal"], goal | {"cohort": cohort})
        self.assertEqual(view["protocol"], receipt["protocol"])
        self.approve("probe")
        self.assertEqual(self.select(mode="exploration", goal=scope)["state"], "goal_blocked")
        self.assertEqual(self.select(mode="exploration")["state"], "no_executable_step")
        blocked = self.run_tasks("probe")
        self.assertEqual(blocked["targets"], {"probe": "queued"})
        self.assertIn("goal revision", blocked["reasons"]["probe"])
        self.assertFalse((self.project / "probe.out").exists())

    def test_scoped_advance_spawns_only_the_focused_goal_and_excludes_other_reviews(self):
        g1, g2 = {"id": "g1", "revision": 1}, {"id": "g2", "revision": 1}
        session = "study-main"
        with Store(self.project) as store, store.tx():
            actor, _ = Project(store).participant({"session": session, "root": session, "native": "Study",
                                                   "role": "main", "depth": 0}, join=True)
            goals = Goals(store)
            for target in (g1, g2):
                goals.change(actor, False, "goal_create", {"id": target["id"], "key": target["id"],
                    "title": target["id"], "criterion": "Check the rank against the exact oracle.",
                    "nextAction": "Run the formal comparison"})
            goals.change(actor, False, "goal_focus", {"id": "g1", "key": "focus-g1", "expected": 1})
        self.submit(*(self.command(task) for task in ("g1-probe", "g2-strong", "g2-reviewed")))
        stronger = {"outcomes": ["match", "miss", "other"],
                    "predictions": {"rank": ["match"], "redundant": ["miss"], "alias": ["other"]}}
        mode = "investigation"
        with self.assertRaisesRegex(TaskError, "qualitative goal bindings do not use candidates"):
            self.register(self.plan("g1-probe", mode, goal=g1 | {"candidate": "variant"}))
        receipt = self.register(self.plan("g1-probe", mode, goal=g1))
        self.assertEqual(receipt["goal"], g1)
        self.register(self.plan("g2-strong", mode, goal=g2, **stronger))
        self.approve("g1-probe", "g2-strong")
        self.assertEqual(self.select(mode=mode)["task"], "g2-strong")
        initial = self.status(mode=mode, goal=g1)
        self.assertEqual([row["id"] for row in initial["experiments"]], ["g1-probe"])
        self.assertEqual(initial["research_step"]["task"], "g1-probe")

        reviewed = self.register(self.plan("g2-reviewed", mode, goal=g2, **stronger))
        self.approve("g2-reviewed")
        self.assertEqual(self.run_tasks("g2-reviewed")["targets"], {"g2-reviewed": "succeeded"})
        self.review(reviewed)
        self.assertEqual(self.status(mode=mode, goal=g2)["frontier"]["remaining_hypotheses"], ["rank"])
        scoped = self.status(mode=mode, goal=g1)
        for field in ("frontier", "relations", "research_step"):
            self.assertEqual(scoped[field], initial[field])

        def place_hold():
            with Store(self.project) as store, store.tx():
                return Goals(store).change(actor, False, "goal_patch", {"id": "g1", "key": "hold-g1", "expected": 1,
                    "hold": True, "changes": {"criterion": "Check the rank and the null vector."}})

        execute = Attempt.work
        pending = []

        def hold_before_spawn(attempt):
            pending.append(place_hold())
            return execute(attempt)

        with patch.dict(os.environ, {"OMP_RU_WAVE_OWNER": session}), patch.object(Attempt, "work", hold_before_spawn):
            deferred = self.run_tasks(advance=self.request(mode=mode))
        self.assertEqual(deferred["targets"], {"g1-probe": "queued"})
        self.assertEqual(deferred["reasons"]["g1-probe"], GOAL_HELD)
        self.assertFalse((self.project / "g1-probe.out").exists())
        held, = pending
        self.assertEqual(self.select(mode=mode, goal=g1)["state"], "goal_blocked")
        self.assertEqual(self.run_tasks("g1-probe")["targets"], {"g1-probe": "queued"})
        with Store(self.project) as store:
            with self.assertRaisesRegex(sqlite3.IntegrityError, "goal change is on hold"), store.tx():
                store.db.execute("UPDATE tasks SET state='running',allocation=? WHERE id='g1-probe'",
                                 (json_text({"science_protocol": receipt["protocol"]}),))
            with store.tx():
                Goals(store).change("operator", True, "goal_patch", {"id": "g1", "key": "dismiss-g1", "expected": 1,
                    "proposal": held["proposal"], "dismiss": True})
        with patch.dict(os.environ, {"OMP_RU_WAVE_OWNER": session}):
            self.assertEqual(self.select(mode=mode, goal=g2)["state"], "goal_scope_mismatch")
            self.assertEqual(self.select(mode=mode), initial["research_step"])
            run = self.run_tasks(advance=self.request(mode=mode))
        self.assertEqual(run["targets"], {"g1-probe": "succeeded"})
        self.assertEqual(run["research_step"], initial["research_step"])
        self.assertTrue((self.project / "g1-probe.out").is_file())
        self.assertFalse((self.project / "g2-strong.out").exists())
        with Store(self.project, read_only=True) as store:
            spawned = [tuple(row) for row in store.db.execute("""SELECT task,json_extract(data,'$.research_step.goal.id')
                FROM events WHERE name='spawned' ORDER BY seq""")]
        self.assertEqual(spawned, [("g2-reviewed", None), ("g1-probe", "g1")])
        self.review(receipt)
        decision = self.project / "g1-decision.json"
        decision.write_text(json_text({"goal": "g1", "revision": 1, "task": "g1-probe", "taskRevision": 1,
            "criterion": "Check the rank against the exact oracle.", "passed": True,
            "witness": {"kind": "artifact", "path": "g1-probe.out"}, "reason": "Independent comparison with exact rank."}), encoding="ascii")
        linked = {"id": "g1", "expected": 1, "task": "g1-probe", "taskRevision": 1}
        with Store(self.project) as store:
            attest(store, "g1-probe", "decision", decision.name)
            with store.tx():
                goals = Goals(store)
                goals.change(actor, False, "goal_link", linked | {"key": "link-g1-probe"})
                closed = goals.change(actor, False, "goal_complete", linked | {"key": "close-g1"})
                self.assertEqual(closed["completion"]["review"]["kind"], "decision")
            self.assertEqual(Goals(store).view({"id": "g1"})["goals"][0]["status"], "complete")

    def test_knowledge_bank_status_and_loss_of_bound_science_gates(self):
        catalog = self.root / "knowledge.sqlite"
        donor = self.root / "donor"
        donor.mkdir()
        query = {"query": "rank"}
        scope = {"goal": {"id": "quality", "revision": 1}, "mode": "investigation"}
        with Store(self.project) as store, store.tx():
            Goals(store).change("operator", True, "goal_create", {"id": "quality", "key": "rank-goal",
                "title": "Rank", "criterion": "Compare with exact elimination."})

        def check_status(status, health):
            with Store(self.project, read_only=True) as store:
                self.assertEqual(Knowledge(store).search(query), {"status": status, "matches": []})
            found = self.status(**scope)
            self.assertEqual((found["knowledge_status"], found["knowledge_matches"]), (status, []))
            self.assertEqual(probe(lambda: knowledge_state(catalog, self.project)), health)

        check_status("unavailable", "uninitialized")
        with patch.dict(os.environ, {KNOWLEDGE_ENV: str(catalog)}):
            check_status("uninitialized", "uninitialized")
            raw = donor / "rank.txt"
            raw.write_text("An integer null vector witnesses a lost direction.\n", encoding="ascii")
            with Store(donor, create=True) as source:
                with source.tx():
                    evidence = Project(source, setup=True).evidence
                    evidence.publish({"id": "rank-proof", "expected": 0, "category": "observation", "subject": "Rank control",
                        "acquisition": "Independent oracle", "unit": "matrix", "path": raw.name, "sha256": sha256(raw), "lines": [1, 1]})
                Knowledge(source).enroll("donor", initialize=True)
            check_status("unenrolled", "unenrolled")
            with Store(self.project) as receiver:
                Knowledge(receiver).enroll("receiver")
            check_status("catalog", "ready")
            with Store(donor) as source:
                Knowledge(source).publish({"id": "rank-control", "expected": 0, "kind": "counterexample", "title": "Rank diagnostic",
                    "statement": "A null vector can separate the rival mechanisms.", "conditions": "Integer matrices",
                    "falsifier": "Independent elimination gives a contradictory rank.", "evidence": [["rank-proof", 1]],
                    "audience": ["receiver"], "application": {"topics": ["rank-diagnostics"], "requires": ["integer-matrices"]}})
            with Store(self.project) as receiver, receiver.tx():
                Knowledge(receiver).link({"id": "rank-control", "version": 1, "local": "rank-link", "expected": 0})
            with Store(self.project, read_only=True) as receiver:
                match, = Knowledge(receiver).search(query)["matches"]
                self.assertEqual(match["id"], "rank-control")
            report = self.status(**scope)
            self.assertEqual(report["knowledge_status"], "catalog")
            match, = report["knowledge_matches"]
            self.assertEqual((match["id"], match["project"], match["version"], match["review"]),
                             ("rank-control", "donor", 1, "source-evidence"))
            self.assertEqual(match["digest"], fingerprint(["ru-skb-revision/v1", match["collection"], "rank-control", 1]))

            self.submit(self.command("bound-done"), self.command("bound-next"), self.command("plain"))
            bound = self.register(self.plan("bound-done", **scope, evidence=[["rank-link", 1]]))
            self.register(self.plan("bound-next", **scope, evidence=[["rank-link", 1]]))
            self.register(self.plan("plain", **scope,
                          predictions={"rank": ["match"], "redundant": ["miss"], "alias": ["match"]}))
            self.approve("bound-done", "bound-next", "plain")
            self.assertEqual(self.run_tasks("bound-done")["targets"], {"bound-done": "succeeded"})
            self.review(bound)
            self.assertEqual(self.status(**scope)["frontier"]["remaining_hypotheses"], ["rank", "redundant"])
            saved = catalog.replace(self.root / "saved.sqlite")
            check_status("unavailable", "unavailable")
            catalog.write_bytes(b"not a database")
            check_status("unavailable", "unavailable")
            view = self.status(**scope)
            rows = {item["id"]: item for item in view["experiments"]}
            self.assertEqual(rows["bound-done"]["result"]["state"], "invalid_evidence")
            self.assertTrue(rows["bound-done"]["ledger_blocker"])
            self.assertTrue(rows["bound-next"]["ledger_blocker"])
            self.assertEqual(view["relations"], [])
            self.assertEqual(view["frontier"]["remaining_hypotheses"], ["alias", "rank", "redundant"])
            self.assertEqual(view["ledger_frontier"], ["plain"])
            with self.assertRaisesRegex(TaskError, "execution evidence changed"):
                self.review(bound)
            self.assertEqual(self.run_tasks(advance=self.request(**scope))["targets"], {"plain": "succeeded"})
            self.assertFalse((self.project / "bound-next.out").exists())
            catalog.unlink()
            saved.replace(catalog)
            with Store(self.project, read_only=True) as store:
                self.assertIn(("bound-done", "acceptance"), store.gates())
                self.assertTrue((self.project / "bound-done.out").is_file())

    def test_public_discovery_opens_only_visible_experiments(self):
        empty = self.status(mode="investigation")
        unfiltered = self.status()
        self.assertEqual((empty["mode"], empty["status"], empty["experiments"]), ("investigation", "no_visible_experiments", []))
        self.assertEqual(empty["next_action"]["data"], {"question": "rank", "mode": "investigation"})
        self.submit({"id": "sealed"}, {"id": "public"})
        self.register_sealed(fingerprint("independent cases"))
        self.assertEqual(self.status(), unfiltered)
        self.assertEqual(self.status(mode="investigation", experiment="sealed"), self.status(mode="investigation", experiment="unknown"))
        self.assertEqual([row["id"] for row in self.status(public=False)["experiments"]], ["sealed"])
        self.register(self.plan("public", "exploration"))
        public = self.status()
        self.assertEqual(self.status(mode="investigation"), empty)
        self.assertEqual((public["status"], public["mode"]), ("visible", "all"))
        self.assertEqual([row["id"] for row in public["experiments"]], ["public"])
        action = public["next_action"]
        self.assertEqual((action["tool"], action["operation"]), ("research_lookup", "discovery"))
        exact = self.status(**action["data"])
        self.assertEqual(exact["experiments"], public["experiments"])
        self.assertIsNone(exact["next_action"])

    def test_public_discovery_and_advance_exclude_seals_and_derived_records(self):
        self.submit(self.command("sealed"), self.command("derived", "synthetic derivative"),
                    self.command("alias"), self.command("public"))
        secret = self.project / "case.txt"
        secret.write_bytes(b"Synthetic sealed input\n")
        control = self.project / "control.txt"
        control.write_bytes(b"Synthetic public control\n")
        digest = sha256(secret)
        metadata = {"expected": 0, "category": "observation", "subject": "Independent fixture",
                    "unit": "text", "acquisition": "frozen fixture", "lines": [1, 1]}
        with Store(self.project) as store, store.tx():
            evidence = Discovery(store).evidence
            evidence.publish(metadata | {"id": "private", "path": secret.name, "sha256": digest})
            evidence.publish(metadata | {"id": "derived", "path": control.name, "sha256": sha256(control), "requires": [["private", 1]]})
        self.register_sealed(digest)
        derived = self.register(self.plan("derived", "exploration", evidence=[["derived", 1]]))
        self.approve("derived", "alias", "public")
        self.assertEqual(self.run_tasks("derived")["targets"], {"derived": "succeeded"})
        self.review(derived)
        alias = self.project / "aliased.txt"
        alias.write_bytes((self.project / "derived.out").read_bytes())
        with Store(self.project) as store, store.tx():
            Discovery(store).evidence.publish(metadata | {"id": "aliased", "path": alias.name, "sha256": sha256(alias)})
        self.register(self.plan("alias", "investigation", evidence=[["aliased", 1]]))
        self.register(self.plan("public", "exploration"))
        private = self.status(public=False)
        self.assertEqual([row["id"] for row in private["experiments"]], ["sealed", "derived", "alias", "public"])
        public = self.status()
        self.assertEqual([row["id"] for row in public["experiments"]], ["public"])
        self.assertEqual(public["relations"], [])
        self.assertEqual(self.status(mode="investigation")["experiments"], [])
        self.assertEqual(self.select(mode="investigation")["state"], "no_executable_step")
        self.assertEqual(self.run_tasks(advance=self.request())["targets"], {"public": "succeeded"})
        self.assertFalse((self.project / "alias.out").exists())


if __name__ == "__main__":
    unittest.main()
