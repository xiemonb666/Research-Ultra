"""Accuracy goals through the task ledger, frozen experiments and exact reviews."""

import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from test_tasks import Store, TaskError, sha256
from research_goals import Goals
from research_network import Network
from research_project import Project
from research_graph_evidence import read_bytes
from scientific_discovery import AXES, REVIEW_NAMESPACE, Discovery
from task_protocol import KNOWLEDGE_ENV, NETWORK_ENV, attest, fingerprint, json_text
from tasks import external


class ResearchGoals(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="ru-goals-")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.checkout = self.root / "project"
        self.checkout.mkdir()
        self.enterContext(patch.dict(os.environ, {key: "" for key in
            (KNOWLEDGE_ENV, NETWORK_ENV, "OMP_RU_ASSETS_DB", "OMP_RU_ASSETS_NETWORK")}))
        self.enterContext(patch("workstation_queue.root_path", return_value=self.root / "fixture-queue"))
        self.cohort = fingerprint("Frozen development cases")
        with Store(self.checkout, create=True) as store, store.tx():
            project = Project(store, setup=True)
            root = {"session": "lead", "root": "lead", "native": "Lead", "role": "main", "depth": 0}
            self.lead, _ = project.participant(root, join=True)
            self.peer, _ = project.participant(root | {"session": "peer", "native": "Peer", "parent": "Lead",
                                                       "role": "research-collaborator", "depth": 1}, join=True)
            Discovery(store).question({"id": "models", "question": "Does the variant improve measured accuracy?",
                "scope": "Frozen classification fixture", "hypotheses": [
                    {"id": "gain", "mechanism": "Better labels", "conditions": "Same cases", "falsifier": "No gain"},
                    {"id": "flat", "mechanism": "Same labels", "conditions": "Same cases", "falsifier": "Higher accuracy"}]})

    def change(self, operation, key, *, actor="operator", goal="quality", **data):
        with Store(self.checkout) as store, store.tx():
            return Goals(store).change(actor, actor == "operator", "goal_" + operation, {"id": goal, "key": key, **data})

    def create(self, *, total=None):
        protocol = {"metric": "accuracy", "cohort": self.cohort}
        if total is not None:
            protocol["total"] = total
        return self.change("create", "new-goal", title="Validation accuracy", target="0.900", protocol=protocol, owner="lead")

    def view(self, *, compact=False, **data):
        with Store(self.checkout, read_only=True) as store:
            return Goals(store).view(data, compact=compact)

    def goal(self, **data):
        goal, = self.view(id="quality", **data)["goals"]
        return goal

    def declare(self, name, candidate="variant", *, revision=1, task=None, custodian=None, parent=None,
                task_parent=None, deps=(), inputs=None, artifacts=None, mode="exploration", confirmation=None):
        task = task or name
        spec = {"id": task, "artifacts": [f"{task}/metrics.json"] if artifacts is None else artifacts}
        if deps:
            spec["deps"] = list(deps)
        if inputs:
            spec["inputs"] = inputs
        if task_parent is not None:
            spec["parent"] = task_parent
        data = {"id": name, "task": task, "question": "models",
                "goal": {"id": "quality", "revision": revision, "candidate": candidate},
                "intervention": "Try the registered candidate", "stop": "Score the entire frozen cohort",
                "outcomes": ["gain", "flat"], "upper": {"seconds": 5, "quota": 0, "gpu_seconds": 0}}
        if mode is not None:
            data["mode"] = mode
        if mode != "exploration":
            data.update(controls={"positive": "Known improvement", "negative": "Constant classifier"},
                        predictions={"gain": ["gain"], "flat": ["flat"]})
        if mode in ("investigation", "confirmation"):
            data.update(mechanism="The variant reduces label noise", math="Compare exact accuracy on the frozen cases")
        if confirmation is not None:
            data["confirmation"] = confirmation
        if parent:
            data["parent"] = parent
        if custodian:
            data["custodian"] = custodian
        with Store(self.checkout) as store:
            store.submit({"schema": 1, "limits": {"cpu": 1, "ram_mib": 64}, "tasks": [spec]})
            with store.tx():
                return Discovery(store).experiment(data, allow_custodian=custodian is not None)["protocol"]

    def file(self, relative, data):
        path = self.checkout / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(data if isinstance(data, str) else json_text(data), encoding="utf-8")
        return path

    def complete(self, task, correct, total, *, cohort=None, raw=None):
        path = f"{task}/metrics.json"
        self.file(path, raw if raw is not None else {"metric": "accuracy", "cohort": cohort or self.cohort,
                                                      "correct": correct, "total": total})
        with Store(self.checkout) as store:
            store.approve([task])
            self.assertEqual(external(store, task, reference=f"fixture-{task}"), "external")
            self.assertEqual(external(store, task), "succeeded")
        return path

    def review(self, task, protocol, path, *, custodian=None, private=None):
        report = {"protocol": protocol, "outcome": "gain", "note": "An independent scorer verified the complete result.",
                  "checks": {axis: {"passed": True, "witness": path, "observation": "Exact artifact verified"} for axis in AXES}}
        if custodian:
            with Store(self.checkout, read_only=True) as store:
                completion = fingerprint(store.tasks()[task]["result"])
            signed = {"review": report, "completion": completion, "evaluatorSha256": custodian["evaluatorSha256"],
                      "casesSha256": custodian["casesSha256"]}
            request = self.root / "signed-report.json"
            request.write_bytes(json_text(signed).encode("ascii"))
            subprocess.run([shutil.which("ssh-keygen"), "-Y", "sign", "-f", str(private), "-n", REVIEW_NAMESPACE, str(request)],
                           capture_output=True, check=True, timeout=5)
            report = {"signed": signed, "signature": request.with_suffix(".json.sig").read_text(encoding="ascii")}
        mark = self.file(f"{task}/review.json", report).relative_to(self.checkout).as_posix()
        with Store(self.checkout) as store:
            attest(store, task, "acceptance", mark)
        return mark

    def publish(self, name, path, refs=()):
        with Store(self.checkout) as store, store.tx():
            version = Project(store).evidence.publish({"id": name, "expected": 0, "category": "observation",
                "subject": "Fixture provenance", "acquisition": "test", "unit": "case", "path": path,
                "sha256": sha256(self.checkout / path), "lines": [1, 1], "requires": list(refs)})["version"]
        return [name, version]

    def test_read_only_revisions_and_operator_proposal_application(self):
        with Store(self.checkout) as store:
            before = tuple(store.db.iterdump())
            empty = Goals(store).view({})
            with store.tx():
                self.assertEqual(Goals(store).view({}), empty)
            self.assertEqual(tuple(store.db.iterdump()), before)
            self.assertEqual(empty["goals"], [])
            self.assertFalse(store.db.in_transaction)
            with self.assertRaisesRegex(TaskError, "write transaction"):
                Goals(store).change("operator", True, "goal_create", {})
        with self.assertRaisesRegex(TaskError, "requires the operator"):
            self.change("create", "rejected", actor=self.lead)
        self.assertEqual(self.create(), {"id": "quality", "revision": 1})
        self.assertEqual(self.create(), {"id": "quality", "revision": 1})
        self.change("candidate", "candidate-add", actor=self.peer, candidate="variant", nextAction="Train on public cases")
        source = self.publish("public", self.file("validation.txt", "Public cohort\n").name)
        data = {"expected": 1, "changes": {"target": "0.915", "nextAction": "Schedule a new validation run"},
                "sources": [source], "reason": "Proposed improvement"}
        proposed = self.change("patch", "propose", actor=self.peer, **data)
        self.assertEqual(self.change("patch", "propose", actor=self.peer, **data), proposed)
        with self.assertRaisesRegex(TaskError, "different request"):
            self.change("patch", "propose", actor=self.peer, **(data | {"changes": {"target": "0.95"}}))
        self.change("note", "propose", actor=self.lead, text="Public verification is pending.", sources=[source])
        with self.assertRaisesRegex(TaskError, "only the operator"):
            self.change("patch", "denied", actor=self.lead, expected=1, proposal=proposed["proposal"])
        item = self.goal()
        self.assertEqual(item["target"], "9/10")
        self.assertEqual(item["proposals"][0]["status"], "pending")
        self.assertEqual(item["candidates"][0]["pendingTrain"], {"owner": self.peer, "nextAction": "Train on public cases"})
        applied = self.change("patch", "apply", expected=1, proposal=proposed["proposal"], reason="Approved target")
        self.assertEqual((applied["revision"], applied["status"]), (2, "applied"))
        self.assertEqual(self.change("patch", "apply", expected=1, proposal=proposed["proposal"], reason="Approved target"), applied)
        with self.assertRaisesRegex(TaskError, "revision changed"):
            self.change("patch", "stale", expected=1, changes={"title": "Stale revision"})
        self.assertEqual(self.goal()["target"], "183/200")
        self.assertEqual(self.goal(revision=1)["target"], "9/10")
        self.assertEqual(self.goal()["proposals"][0]["appliedRevision"], 2)
        with Store(self.checkout, read_only=True) as store:
            goals = Goals(store)
            with self.assertRaisesRegex(TaskError, "active goal revision"):
                goals.bind_experiment({"id": "quality", "revision": 1, "candidate": "variant"})
            with self.assertRaisesRegex(TaskError, "unknown candidate"):
                goals.bind_experiment({"id": "quality", "revision": 2, "candidate": "missing"})
            self.assertEqual(goals.bind_experiment({"id": "quality", "revision": 2, "candidate": "variant"}),
                             {"id": "quality", "revision": 2, "candidate": "variant", "cohort": self.cohort})
            full = goals.view({"id": "quality"})
            self.assertNotEqual(goals.view({})["cursor"], full["cursor"])
            self.assertEqual(goals.view({"id": "quality", "after": full["cursor"]}),
                             {"goals": [], "cursor": full["cursor"], "unchanged": True})
            brief = goals.view({"id": "quality"}, compact=True)
            self.assertEqual(brief["goals"][0]["counts"]["training"], 1)
            self.assertNotIn("notes", brief["goals"][0])
            self.assertNotIn("candidates", brief["goals"][0])
            with patch("research_goals.GoalSnapshot.public_sources", side_effect=AssertionError("compact view opened a note")):
                self.assertEqual(goals.view({"id": "quality"}, compact=True), brief)
            self.assertNotEqual(brief["cursor"], full["cursor"])
            self.assertTrue(goals.view({"id": "quality", "after": brief["cursor"]}, compact=True)["unchanged"])
            self.assertEqual(goals.view({"id": "quality", "detail": True}, compact=True), full)

    def test_cross_project_note_requires_exact_read_and_current_grant(self):
        self.create()
        bank = self.root / "network.sqlite"
        external = self.root / "external"
        external.mkdir()
        receiver = {"session": "lead", "root": "lead", "native": "Lead", "role": "main", "depth": 0}
        sender = receiver | {"session": "outside", "root": "outside", "native": "Outside"}
        with Network(bank, self.checkout, create=True) as network:
            network.enroll("owner")
            recipient = network.run(receiver, "touch", {})["actor"]
        with Network(bank, external) as network:
            network.enroll("external")
            network.run(sender, "touch", {})
            network.grant("owner", "external", {"message"})
            message = network.run(sender, "send", {"to": recipient, "key": "finding", "text": "A released counterexample."})["message"]
        with patch.dict(os.environ, {NETWORK_ENV: str(bank)}):
            data = {"text": "Independent review identified a counterexample.", "fromNetwork": message}
            with self.assertRaisesRegex(TaskError, "open the exact network message"):
                self.change("note", "network-note", actor=self.lead, **data)
            with Network(bank, self.checkout) as network:
                network.run(receiver, "inbox", {"message": message})
            self.change("note", "network-note", actor=self.lead, **data)
            note, = self.goal()["notes"]
            self.assertEqual(note["networkSource"]["message"], message)
            with Network(bank, self.checkout) as network:
                network.grant("owner", "external", set(), revoke=True)
            self.assertEqual(self.goal()["notes"], [])

    def test_scores_funnel_exact_distance_and_current_acceptance(self):
        self.create(total=10)
        self.change("candidate", "baseline", candidate="baseline", baseline=True)
        self.change("candidate", "variant", actor=self.peer, candidate="variant")
        underlying = self.declare("control", "baseline")
        superior = self.declare("win", task="signal")
        inferior = self.declare("later")
        self.declare("awaiting")
        self.declare("blocked", deps=[{"task": "awaiting", "require": "acceptance"}])
        with Store(self.checkout) as store:
            store.approve(["blocked"])
        baseline_path = self.complete("control", 7, 10)
        self.review("control", underlying, baseline_path)
        signal_path = self.complete("signal", 8, 10)
        mark = self.review("signal", superior, signal_path)
        automatic = self.view(id="quality")
        self.assertEqual(automatic["goals"][0]["development"]["best"]["experiment"], "win")
        first = self.change("score", "score-signal", actor=self.peer, experiment="win")
        self.assertEqual(self.change("score", "score-signal", actor=self.peer, experiment="win"), first)
        self.change("score", "same-proof", actor=self.lead, experiment="win")
        self.assertEqual(self.view(id="quality"), automatic)
        latest_path = self.complete("later", 6, 10)
        self.review("later", inferior, latest_path)
        self.complete("awaiting", 10, 10)
        item = self.goal()
        self.assertEqual(item["baseline"]["accuracy"], "7/10")
        self.assertEqual(item["development"]["best"]["accuracy"], "4/5")
        self.assertEqual(item["development"]["latest"]["accuracy"], "3/5")
        self.assertEqual(item["development"]["distance"], "1/10")
        self.assertEqual(item["development"]["deltaFromBaseline"], "1/10")
        breakthrough, = item["breakthroughs"]
        self.assertEqual((breakthrough["improvement"], breakthrough["score"]["sha256"], breakthrough["previous"]),
                         ("1/10", sha256(self.checkout / signal_path), "control"))
        variant = next(candidate for candidate in item["candidates"] if candidate["id"] == "variant")
        self.assertEqual(variant["funnel"], {"registered": 4, "queued": 1, "running": 0, "succeeded": 3,
                                             "awaitingReview": 1, "accepted": 2, "scored": 2, "blocked": 2, "failed": 0})
        self.assertEqual({entry["reason"] for entry in variant["blockers"]},
                         {"awaiting scientific review", "acceptance: awaiting not signed or revoked"})
        with Store(self.checkout) as store:
            # Reattestation of identical bytes creates a new independently reviewed generation.
            attest(store, "signal", "acceptance", mark)
        self.assertEqual(self.goal()["development"]["best"]["experiment"], "win")
        self.change("score", "current-signal", actor=self.peer, experiment="win")
        self.assertEqual(self.goal()["development"]["best"]["experiment"], "win")
        (self.checkout / signal_path).write_text("Changed artifact", encoding="ascii")
        self.assertEqual(self.goal()["development"]["best"]["experiment"], "control")
        variant = next(candidate for candidate in self.goal()["candidates"] if candidate["id"] == "variant")
        stale = next(run for run in variant["experiments"] if run["id"] == "win")
        self.assertEqual((stale["status"], stale["task"]), ("blocked", "signal"))
        self.assertNotIn("score", stale)
        with self.assertRaisesRegex(TaskError, "current passing scientific acceptance"):
            self.change("score", "changed-score", experiment="win")
        with Store(self.checkout, read_only=True) as store:
            self.assertEqual(store.db.execute("SELECT count(*) FROM ru_goal_scores WHERE experiment='win'").fetchone()[0], 2)
        self.change("patch", "raised-target", expected=1, changes={"target": "0.95"})
        self.assertEqual(self.goal()["development"]["distance"], "1/4")
        self.change("patch", "new-cohort", expected=2, changes={"protocol": {"metric": "accuracy", "cohort": fingerprint("new cases")}})
        self.assertIsNone(self.goal()["development"]["best"])
        self.assertEqual(self.goal(revision=1)["development"]["best"]["experiment"], "control")

    def test_modes_keep_shared_candidates_distinct_and_use_the_frozen_goal_scope(self):
        self.create(total=10)
        self.change("candidate", "variant", actor=self.peer, candidate="variant")
        self.change("candidate", "draft", candidate="draft", nextAction="Register a public training plan")
        protocol = self.declare("probe", task="probe-task")
        path = self.complete("probe-task", 8, 10)
        self.review("probe-task", protocol, path)
        self.declare("legacy", task="legacy-task", mode=None)
        self.complete("legacy-task", 9, 10)
        self.change("patch", "retarget", expected=1, changes={"target": "0.95"})
        self.change("candidate", "later", candidate="later")
        self.declare("formal", mode="investigation", revision=2)
        self.declare("confirm", revision=2, mode="confirmation", task="confirmation-task",
                     deps=[{"task": "legacy-task", "require": "acceptance"}], confirmation={
                         "baseline": {"method": "Constant classifier", "matching": "Same fixed cases", "rationale": "Calibrate gain"},
                         "keyAblations": ["labels"], "ablations": {"labels": "Use the original labels"}, "seeds": [2, 3],
                         "corroboration": {"task": "legacy-task", "basis": "Independent implementation"},
                         "metric": {"name": "accuracy", "unit": "case"},
                         "uncertainty": {"method": "Report the seed range", "conditions": "No exclusions"}})
        with Store(self.checkout) as store:
            store.approve(["confirmation-task"])

        def candidates(**scope):
            return {item["id"]: item for item in self.goal(**scope)["candidates"]}

        old = candidates(revision=1)
        active = candidates()
        self.assertEqual(set(old), {"draft", "variant"})
        self.assertEqual(set(active), {"draft", "later", "variant"})
        self.assertEqual(active["draft"]["experiments"], [])
        self.assertEqual(active["draft"]["pendingTrain"]["nextAction"], "Register a public training plan")
        current_runs = {run["id"]: run for run in active["variant"]["experiments"]}
        self.assertEqual({run["id"]: run for run in old["variant"]["experiments"]},
                         {name: current_runs[name] for name in ("probe", "legacy")})
        self.assertEqual({name: (run["mode"], run["revision"], run["status"]) for name, run in current_runs.items()}, {
            "probe": ("exploration", 1, "scored"), "legacy": ("investigation", 1, "awaiting_scientific_review"),
            "formal": ("investigation", 2, "awaiting_approval"), "confirm": ("confirmation", 2, "blocked"),
        })
        self.assertEqual(current_runs["confirm"]["task"], "confirmation-task")
        self.assertEqual(current_runs["confirm"]["blocker"], "acceptance: legacy-task not signed or revoked")
        score = current_runs["probe"]["score"]
        self.assertEqual((score["task"], score["artifact"], score["sha256"]), ("probe-task", path, sha256(self.checkout / path)))
        self.assertEqual(self.goal(compact=True)["counts"], {"candidates": 3, "training": 2, "running": 0, "review": 1})
        self.assertEqual(self.goal(revision=1, compact=True)["counts"], {"candidates": 2, "training": 1, "running": 0, "review": 1})

        self.change("patch", "new-protocol", expected=2, changes={"protocol": {
            "metric": "accuracy", "cohort": fingerprint("Fresh development cases")}})
        self.declare("fresh", revision=3, mode="investigation")
        with patch.object(Discovery, "verdict", side_effect=AssertionError("old cohort evidence was opened")):
            new = candidates()
            self.assertEqual([run["id"] for run in new["variant"]["experiments"]], ["fresh"])
            self.assertIsNone(new["variant"]["best"])
        self.assertEqual(candidates(revision=2), active)
        self.assertEqual(candidates(revision=1), old)

    def test_score_does_not_accept_request_metrics_or_noncomparable_artifacts(self):
        self.create()
        self.change("candidate", "variant", candidate="variant")
        with self.assertRaisesRegex(TaskError, "unknown field"):
            self.change("score", "manual", experiment="manual", correct=9, total=10)
        for name, correct, total, cohort, raw, error in (
            ("first", 7, 10, self.cohort, None, None),
            ("diffsize", 90, 100, self.cohort, None, "total differs"),
            ("wrongcohort", 7, 10, fingerprint("other cohort"), None, "frozen evaluation metric and cohort"),
            ("bool", True, 10, self.cohort, None, "correct must be an integer"),
            ("duplicate", 0, 0, self.cohort, f'{{"metric":"accuracy","cohort":"{self.cohort}","correct":0,"correct":1,"total":10}}',
             "duplicate JSON fields"),
        ):
            with self.subTest(name=name):
                protocol = self.declare(name)
                path = self.complete(name, correct, total, cohort=cohort, raw=raw)
                self.review(name, protocol, path)
                if error:
                    with self.assertRaisesRegex(TaskError, error):
                        self.change("score", f"score-{name}", actor=self.peer, experiment=name)
                else:
                    self.change("score", f"score-{name}", actor=self.peer, experiment=name)
        self.assertEqual(self.goal()["development"]["best"]["experiment"], "first")

    def test_reclassified_scores_cannot_choose_the_public_sample_size(self):
        self.create()
        self.change("candidate", "variant", candidate="variant")
        cases = self.file("synthetic_cases.txt", "Synthetic row identities\n")
        checksum = sha256(cases)
        original = self.declare("old", inputs={cases.name: checksum})
        self.review("old", original, self.complete("old", 2, 3))
        self.change("score", "audit-old", experiment="old")
        self.assertEqual(self.goal()["development"]["best"]["total"], 3)
        self.declare("sealed", custodian={"publicKey": "ssh-ed25519 " + "A" * 68,
                                         "evaluatorSha256": fingerprint("separate evaluator"), "casesSha256": checksum},
                     inputs={cases.name: checksum})
        newer = self.declare("new")
        self.review("new", newer, self.complete("new", 8, 11))
        self.assertEqual(self.goal()["development"]["best"]["total"], 11)
        self.change("score", "audit-new", experiment="new")
        with self.assertRaisesRegex(TaskError, "^goal experiment is unavailable$"):
            self.change("score", "audit-old", experiment="old")

    def test_sealed_and_derived_work_leave_no_counts_probes_or_cursor_changes(self):
        self.create()
        self.change("candidate", "variant", candidate="variant")
        public = self.declare("public")
        ordinary = self.complete("public", 7, 10)
        self.review("public", public, ordinary)
        self.change("score", "score-public", experiment="public")
        stable = self.view(id="quality")
        brief = self.view(id="quality", compact=True)
        cases = self.file("cases.txt", "isolated synthetic cases\n")
        case_digest = sha256(cases)
        authority = {"publicKey": "ssh-ed25519 " + "A" * 68, "evaluatorSha256": fingerprint("outside scorer"), "casesSha256": case_digest}
        self.declare("sealed", custodian=authority, inputs={cases.name: case_digest})
        self.declare("child", parent="sealed", mode="investigation")
        self.declare("nested", task_parent="child")
        self.declare("derived", deps=[{"task": "nested", "require": "execution"}])
        self.file("alias.txt", cases.read_text(encoding="utf-8"))
        self.declare("copied", inputs={"alias.txt": case_digest})
        self.complete("sealed", 9, 10, cohort=case_digest)
        self.file("derived/metrics.json", "Synthetic derivative\n")
        evidence = self.publish("derived-source", "derived/metrics.json")
        original_verdict = Discovery.verdict

        def guarded(discovery, node, *args, **kwargs):
            self.assertEqual(node["id"], "public")
            return original_verdict(discovery, node, *args, **kwargs)

        def guarded_read(root, path, limit):
            self.assertEqual(path, ordinary)
            return read_bytes(root, path, limit)

        with patch.object(Discovery, "verdict", autospec=True, side_effect=guarded), \
                patch("research_graph_evidence.read_bytes", side_effect=guarded_read):
            self.assertEqual(self.view(id="quality"), stable)
            self.assertEqual(self.view(id="quality", after=stable["cursor"]),
                             {"goals": [], "cursor": stable["cursor"], "unchanged": True})
            self.assertEqual(self.view(id="quality", compact=True), brief)
            self.assertEqual(self.view(id="quality", compact=True, after=brief["cursor"]),
                             {"goals": [], "cursor": brief["cursor"], "unchanged": True})
            for experiment in ("sealed", "child", "nested", "derived", "copied", "missing"):
                with self.assertRaisesRegex(TaskError, "^goal experiment is unavailable$"):
                    self.change("score", f"probe-{experiment}", actor=self.peer, experiment=experiment)
            with self.assertRaisesRegex(TaskError, "^goal sources are unavailable$"):
                self.change("note", "source-probe", actor=self.peer, text="Protected output", sources=[evidence])

    def test_sources_becoming_sealed_hide_transitive_notes_and_proposals(self):
        self.create()
        self.change("candidate", "variant", candidate="variant")
        cases = self.file("holdout.txt", "synthetic case rows\n")
        source = self.publish("initial", cases.name)
        derived = self.publish("derived", self.file("notes.txt", "Derived observations\n").name, [source])
        control = self.publish("control", self.file("control.txt", "Ordinary development notes\n").name)
        hidden = self.change("patch", "propose", actor=self.peer, expected=1, changes={"target": "0.92"}, sources=[derived])
        self.change("note", "derived-note", actor=self.peer, text="Reference to the derived observations", sources=[derived])
        keep = self.change("note", "control-note", actor=self.peer, text="Reference to the public control", sources=[control])
        self.assertEqual(len(self.goal()["notes"]), 2)
        self.declare("sealed", custodian={"publicKey": "ssh-ed25519 " + "A" * 68, "evaluatorSha256": fingerprint("scorer"),
                                         "casesSha256": sha256(cases)}, inputs={cases.name: sha256(cases)})
        item = self.goal()
        self.assertEqual(item["proposals"], [])
        self.assertEqual([note["id"] for note in item["notes"]], [keep["note"]])
        with self.assertRaisesRegex(TaskError, "^goal sources are unavailable$"):
            self.change("patch", "apply", expected=1, proposal=hidden["proposal"])
        self.assertEqual(self.goal()["revision"], 1)

    @unittest.skipUnless(shutil.which("ssh-keygen"), "OpenSSH is required for the signed disclosure fixture")
    def test_reveal_is_explicit_frozen_and_separate_from_development(self):
        self.create()
        self.change("candidate", "variant", candidate="variant")
        stable = self.view(id="quality")
        private = self.root / "fixture-evaluator"
        subprocess.run([shutil.which("ssh-keygen"), "-q", "-t", "ed25519", "-N", "", "-f", str(private)],
                       capture_output=True, check=True, timeout=5)
        public = " ".join(private.with_suffix(".pub").read_text(encoding="ascii").split()[:2])
        cases = self.file("opaque-cases.txt", "synthetic holdout fixture\n")
        holdout = sha256(cases)
        custodian = {"publicKey": public, "evaluatorSha256": fingerprint("independent evaluator"), "casesSha256": holdout}
        protocol = self.declare("final", custodian=custodian, inputs={cases.name: holdout})
        result = self.complete("final", 13, 17, cohort=holdout)
        request = {"experiment": "final", "revision": 1, "candidate": "variant"}
        with self.assertRaisesRegex(TaskError, "requires the operator"):
            self.change("reveal", "native", actor=self.lead, **request)
        with self.assertRaisesRegex(TaskError, "current signed custodian acceptance"):
            self.change("reveal", "premature", **request)
        self.review("final", protocol, result, custodian=custodian, private=private)
        self.assertEqual(self.view(id="quality"), stable)
        with self.assertRaisesRegex(TaskError, "exact frozen goal revision and candidate"):
            self.change("reveal", "wrong-revision", **(request | {"revision": 2}))
        self.change("patch", "rename", expected=1, changes={"title": "Frozen validation"})
        released = self.change("reveal", "explicit-disclosure", **request)
        self.assertEqual(self.change("reveal", "explicit-disclosure", **request), released)
        self.assertEqual((released["reveal"]["accuracy"], released["reveal"]["cohort"], released["reveal"]["target"]),
                         ("13/17", holdout, "9/10"))
        item = self.goal()
        self.assertEqual(item["reveals"], [released["reveal"]])
        self.assertIsNone(item["development"]["best"])
        self.assertEqual(item["candidates"][0]["funnel"]["registered"], 0)
        self.assertNotIn(result, json_text(item))
        with self.assertRaisesRegex(TaskError, "already finalized"):
            self.change("reveal", "duplicate-disclosure", **request)
        with self.assertRaisesRegex(TaskError, "finalized"):
            self.change("patch", "unsafe-retarget", expected=2, changes={"target": "0.8"})
        with Store(self.checkout) as store:
            with self.assertRaisesRegex(TaskError, "finalized"):
                Goals(store).bind_experiment({"id": "quality", "revision": 2, "candidate": "variant"})
            attest(store, "final", "acceptance", None)
        (self.checkout / result).unlink()
        self.assertEqual(self.goal(), item)
        fresh = fingerprint("A fresh development cohort")
        self.change("patch", "new-era", expected=2, changes={"target": "0.95", "protocol": {"metric": "accuracy", "cohort": fresh}})
        self.assertEqual(self.goal()["reveals"], [])
        self.assertEqual(self.goal(revision=1)["reveals"], [released["reveal"]])
        with self.assertRaisesRegex(TaskError, "finalized"):
            self.change("patch", "restore-revealed", expected=3, changes={"protocol": {"metric": "accuracy", "cohort": self.cohort}})
        with Store(self.checkout, read_only=True) as store:
            expected = {"id": "quality", "revision": 3, "candidate": "variant", "cohort": fresh}
            self.assertEqual(Goals(store).bind_experiment({key: value for key, value in expected.items() if key != "cohort"}), expected)
            proof = json.loads(store.db.execute("SELECT proof FROM ru_goal_reveals WHERE goal='quality'").fetchone()[0])
        self.assertEqual(fingerprint(proof), released["reveal"]["proof"])


if __name__ == "__main__":
    unittest.main()
