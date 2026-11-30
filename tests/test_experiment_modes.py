"""Experiment modes, independent review and prerequisites on temporary ledgers."""

import json
import os
import sys
import tempfile
import unittest
from base64 import b64encode
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "assets/agent/research-ultra"))

from research_goals import Goals
from research_project import Project
from scientific_discovery import AXES, Discovery
from task_protocol import COLLAB_SCOPE, KNOWLEDGE_ENV, NETWORK_ENV, Store, TaskError, attest, fingerprint, json_text, sha256
from tasks import Scheduler, select_step


class ExperimentModes(unittest.TestCase):
    budget = {"seconds": 9, "quota": 0, "gpu_seconds": 0}
    controls = {"positive": "Exact rank oracle on an invertible matrix", "negative": "Rank-zero matrix"}
    predictions = {"rank": ["match"], "redundant": ["match"], "alias": ["miss"]}

    def setUp(self):
        self.enterContext(patch.dict(os.environ, {key: "" for key in
            (KNOWLEDGE_ENV, NETWORK_ENV, "OMP_RU_ASSETS_DB", "OMP_RU_ASSETS_NETWORK")}))
        self.root = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="ru-modes-"))).resolve()
        self.project = self.root / "workspace"
        self.project.mkdir()
        with Store(self.project, create=True) as store, store.tx():
            Project(store, setup=True)
            Discovery(store).question({"id": "rank", "question": "Can removing a column alter rank?", "scope": "Frozen integer matrices",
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

    def test_goal_binding_freezes_current_revision_as_display_scope(self):
        self.submit(self.command("probe"), self.command("second"))
        cohort = fingerprint("frozen validation cases")
        goal = {"id": "quality", "revision": 1, "candidate": "variant"}
        with Store(self.project) as store, store.tx():
            goals = Goals(store)
            goals.change("operator", True, "goal_create", {"id": "quality", "key": "quality-create", "title": "Quality",
                "target": "0.9", "protocol": {"metric": "accuracy", "cohort": cohort}})
            goals.change("operator", True, "goal_candidate", {"id": "quality", "key": "variant-add", "candidate": "variant"})
        receipt = self.register(self.plan("probe", "exploration", goal=goal))
        with Store(self.project) as store, store.tx():
            Goals(store).change("operator", True, "goal_patch", {"id": "quality", "key": "quality-target", "expected": 1,
                                                               "changes": {"target": "0.91"}})
        with self.assertRaises(TaskError):
            self.register(self.plan("second", "exploration", goal=goal))
        [view] = self.status(mode="exploration")["experiments"]
        self.assertEqual(view["goal"], goal | {"cohort": cohort})
        self.assertEqual(view["protocol"], receipt["protocol"])
        self.approve("probe")
        self.assertEqual(self.select(mode="exploration")["task"], "probe")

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
        public_key = bytes.fromhex("d75a980182b10ab7d54bfed3c964073a0ee172f3daa62325af021a68f707511a")
        wire_key = b64encode(b"\0\0\0\x0bssh-ed25519\0\0\0\x20" + public_key).decode("ascii")
        self.register(self.plan("sealed", "investigation", custodian={"publicKey": "ssh-ed25519 " + wire_key,
                                "evaluatorSha256": fingerprint("independent evaluator"), "casesSha256": digest}), operator=True)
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
