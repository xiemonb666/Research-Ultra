"""Research goals through the project tool and exact independent reviews."""

import json
import os
import shutil
import sqlite3
import subprocess
import sys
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

DRIVER = Path(__file__).resolve().parents[1] / "assets" / "agent" / "research-ultra" / "tasks.py"
CRITERION = "Compare both hypotheses against the same sources and state one unresolved uncertainty."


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
            self.origin = {"session": "lead", "root": "lead", "native": "Lead", "role": "main", "depth": 0}
            self.peer_origin = self.origin | {"session": "peer", "native": "Peer", "parent": "Lead",
                                               "role": "research-collaborator", "depth": 1}
            self.lead, _ = project.participant(self.origin, join=True)
            self.peer, _ = project.participant(self.peer_origin, join=True)
            Discovery(store).question({"id": "models", "question": "Does the variant improve measured accuracy?",
                "scope": "Frozen classification fixture", "hypotheses": [
                    {"id": "gain", "mechanism": "Better labels", "conditions": "Same cases", "falsifier": "No gain"},
                    {"id": "flat", "mechanism": "Same labels", "conditions": "Same cases", "falsifier": "Higher accuracy"}]})

    def change(self, operation, key, *, actor="operator", goal="quality", **data):
        with Store(self.checkout) as store, store.tx():
            return Goals(store).change(actor, actor == "operator", "goal_" + operation, {"id": goal, "key": key, **data})

    def bridge(self, action, data, *, origin=None, error=None):
        call = subprocess.run([sys.executable, "-B", str(DRIVER), "--project", str(self.checkout), "collaborate"],
                              input=json_text({"origin": origin or self.origin, "action": action, "data": data}),
                              capture_output=True, encoding="utf-8", timeout=5)
        if error:
            self.assertEqual(call.returncode, 2, call.stderr)
            self.assertIn(error, call.stderr)
            self.assertEqual(call.stdout, "")
            return
        self.assertEqual(call.returncode, 0, call.stderr)
        return json.loads(call.stdout)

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
        with self.assertRaisesRegex(TaskError, "declare a goal title"):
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

    def test_agents_create_and_focus_independent_goals_on_the_normal_bridge(self):
        data = {"id": "synthesis", "key": "create-synthesis", "title": "Synthesize the competing accounts",
                "criterion": CRITERION, "nextAction": "Open the two source records"}
        stranger = self.peer_origin | {"session": "stranger", "native": "Stranger"}
        self.bridge("goal_create", data, origin=stranger, error="join the project first")
        self.assertEqual(self.bridge("goal_create", data), {"id": "synthesis", "revision": 1})
        self.assertEqual(self.bridge("goal_create", data), {"id": "synthesis", "revision": 1})
        self.bridge("goal_create", data | {"title": "Different request"}, error="different request")
        self.bridge("goal_create", data | {"key": "duplicate-id"}, error="already registered")
        self.bridge("goal_create", data | {"id": "mixed", "key": "ambiguous", "target": "0.9"},
                    error="either a written criterion or an exact accuracy target")
        other = {"id": "controls", "key": "create-controls", "title": "Design a discriminating control",
                 "criterion": "Specify a negative control and a result that would falsify each claim.",
                 "nextAction": "Derive predictions for each claim"}
        self.bridge("goal_create", other, origin=self.peer_origin)
        for origin, selected, unselected in ((self.origin, "synthesis", "controls"), (self.peer_origin, "controls", "synthesis")):
            self.bridge("goal_focus", {"id": selected, "key": "focus-goal", "expected": 1}, origin=origin)
            view = self.bridge("goal", {}, origin=origin)
            self.assertEqual(view["focus"], {"id": selected, "revision": 1})
            self.assertEqual({x["id"]: x["status"] for x in view["goals"]}, {selected: "open", unselected: "open"})
            behavior = self.bridge("behavior", {"brief": True}, origin=origin)
            self.assertEqual(behavior["scope"]["focus"], selected)
            self.assertEqual(behavior["goalFocus"], view["focus"])
        self.bridge("goal_note", {"id": "synthesis", "key": "internal", "text": "An internal contribution"})
        share = {"id": "synthesis", "revision": 1, "share": True}
        self.assertEqual(self.bridge("goal", share, origin=self.peer_origin),
                         {"id": "synthesis", "revision": 1, "title": data["title"], "criterion": CRITERION})
        self.bridge("goal", share, origin=stranger, error="join the project first")
        self.bridge("goal", share | {"detail": True}, error="unknown field")
        proposed = self.change("patch", "new-criterion", goal="synthesis", actor=self.lead, expected=1,
                               changes={"criterion": "Compare both sources and identify two uncertainties."})
        with self.assertRaisesRegex(TaskError, "only the operator"):
            self.change("patch", "self-approve", goal="synthesis", actor=self.lead, expected=1, proposal=proposed["proposal"])
        self.change("patch", "approve-criterion", goal="synthesis", expected=1, proposal=proposed["proposal"])
        self.bridge("goal", share, error="current goal revision")
        self.bridge("goal_focus", {"id": "synthesis", "key": "stale-focus", "expected": 1}, error="goal revision changed")
        self.assertIsNone(self.bridge("goal", {})["focus"])
        self.assertEqual(self.bridge("goal", share | {"revision": 2})["criterion"], "Compare both sources and identify two uncertainties.")
        self.create()
        self.assertEqual(self.bridge("goal", share | {"id": "quality"}),
                         {"id": "quality", "revision": 1, "title": "Validation accuracy",
                          "criterion": "Accuracy ≥ 9/10 under the frozen evaluation protocol."})

    def test_todo_completion_is_revisioned_and_cannot_self_approve(self):
        goal, task = "synthesis", "compare-sources"
        self.change("create", "create-synthesis", goal=goal, actor=self.lead, title="Synthesis", criterion=CRITERION,
                    nextAction="Prepare the source comparison")
        self.change("create", "create-controls", goal="controls", actor=self.peer, title="Controls",
                    criterion="List two negative controls.", nextAction="List candidates")
        with Store(self.checkout) as store, store.tx():
            Project(store).defined(self.lead, {"tasks": [{"id": task, "work": "Compare both sources on their common claims."}]})
        selection = {"id": goal, "expected": 1, "task": task, "taskRevision": 1}
        assignment = {"to": self.peer, "fence": 0}
        self.bridge("goal_link", selection | {"key": "not-mine"}, origin=self.peer_origin, error="may link this work")
        self.bridge("goal_link", selection | {"key": "stale-assignment", "assign": assignment | {"fence": 2}},
                    error="task generation changed")
        self.assertEqual(self.view(id=goal)["goals"][0]["links"], [])
        linked = self.bridge("goal_link", selection | {"key": "link-and-assign", "assign": assignment})
        self.assertEqual(linked["assignment"], {"task": task, "revision": 1, "assignee": self.peer, "fence": 1})
        self.assertEqual(self.bridge("goal_link", selection | {"key": "link-and-assign", "assign": assignment}), linked)
        self.bridge("goal_link", selection | {"key": "duplicate-link"}, error="already linked")
        claim = self.bridge("claim", {"task": task, "expected": 1}, origin=self.peer_origin)
        delivered = "Both accounts predict A. The sources differ on B, and C remains unresolved."
        self.bridge("finish", {"task": task, "fence": claim["fence"], "result": delivered}, origin=self.peer_origin)
        close = selection | {"key": "complete-synthesis"}
        item, = self.view(id=goal)["goals"]
        self.assertEqual(item["status"], "awaiting_review")
        self.assertEqual((item["links"][0]["goalRevision"], item["links"][0]["taskRevision"]), (1, 1))
        self.bridge("goal_complete", close | {"passed": True}, origin=self.peer_origin, error="unknown field")
        self.bridge("goal_complete", close, origin=self.peer_origin, error="current independent task acceptance")
        proof = {"goal": goal, "revision": 1, "task": task, "taskRevision": 1, "criterion": CRITERION, "passed": True,
                 "witness": {"kind": "deliverable"}, "reason": "The comparison covers both sources, including their uncertainty."}
        report = "acceptance.json"
        self.file(report, proof | {"criterion": "A different criterion"})
        with Store(self.checkout) as store:
            attest(store, task, "acceptance", report)
        self.bridge("goal_complete", close, error="bind the exact goal, criterion and task revision")
        self.file(report, proof)
        with Store(self.checkout) as store:
            attest(store, task, "acceptance", report)
        self.assertEqual(self.view(id=goal, compact=True)["goals"][0]["status"], "ready")
        closed = self.bridge("goal_complete", close)
        self.assertEqual(self.bridge("goal_complete", close), closed)
        self.assertEqual(closed["completion"]["witness"], {"kind": "deliverable", "sha256": fingerprint(delivered)})
        self.assertEqual(closed["completion"]["review"]["authority"], "operator")
        self.assertEqual({item["id"]: item["status"] for item in self.view()["goals"]}, {"synthesis": "complete", "controls": "open"})
        self.file(report, proof | {"reason": "Unsigned change after completion"})
        item, = self.view(id=goal)["goals"]
        self.assertEqual(item["status"], "proof_invalid")
        self.assertIsNone(item["completion"])
        self.bridge("goal_complete", close, error="current independent task acceptance")
        self.file(report, proof)
        with Store(self.checkout) as store:
            attest(store, task, "acceptance", report)
        self.assertEqual(self.view(id=goal)["goals"][0]["status"], "ready")
        self.bridge("goal_complete", close, error="proof is no longer current")
        renewed = self.bridge("goal_complete", close | {"key": "record-new-review"})
        self.assertNotEqual(renewed["completion"]["proof"], closed["completion"]["proof"])
        self.bridge("reopen", {"task": task, "expected": 1, "reason": "One source needs rechecking"})
        item, = self.view(id=goal)["goals"]
        self.assertEqual(item["status"], "proof_invalid")
        self.assertEqual((item["links"][0]["status"], item["links"][0]["currentTaskRevision"]), ("stale", 2))
        self.bridge("goal_complete", close | {"key": "reopened", "taskRevision": 2}, error="link the exact task revision")
        self.change("patch", "revise-criterion", goal=goal, expected=1, changes={"criterion": "Compare the sources and add a third control."})
        self.bridge("goal_complete", close, error="goal revision changed")
        self.assertEqual(self.view(id=goal, revision=1)["goals"][0]["status"], "superseded")

    def test_user_hold_blocks_new_claims_and_completion_and_preserves_late_work(self):
        goal, first, late = "synthesis", "first-report", "late-report"
        self.change("create", "hold-goal", goal=goal, actor=self.lead, title="Synthesis", criterion=CRITERION,
                    nextAction="Compare the registered claims")
        with Store(self.checkout) as store, store.tx():
            Project(store).defined(self.lead, {"tasks": [{"id": first, "work": "Compare sources on the first claim."},
                {"id": late, "work": "Compare sources on the second claim."}]})
        selection = {"id": goal, "expected": 1, "taskRevision": 1}
        for task in (first, late):
            self.bridge("goal_link", selection | {"task": task, "key": f"link-{task}"})
        running = self.bridge("claim", {"task": first, "expected": 1})
        change = {"id": goal, "expected": 1, "changes": {"criterion": "Compare all three sources with a new control."}}
        advice = self.bridge("goal_patch", change | {"key": "advice"}, origin=self.peer_origin)
        self.assertEqual(self.view(id=goal)["goals"][0]["status"], "open")
        self.bridge("goal_patch", change | {"key": "peer-hold", "hold": True}, origin=self.peer_origin,
                    error="project main")
        self.bridge("goal_patch", change | {"key": "cosmetic-hold", "hold": True, "changes": {"title": "New title"}},
                    error="material criterion or evaluation change")
        requested = change | {"key": "user-hold", "hold": True, "reason": "User changed the scope"}
        hold = self.bridge("goal_patch", requested)
        self.assertEqual(self.bridge("goal_patch", requested), hold)
        held = self.bridge("goal", {"id": goal})["goals"][0]
        self.assertEqual((held["status"], held["hold"]["proposal"]), ("held", hold["proposal"]))
        self.bridge("claim", {"task": late, "expected": 1}, error="goal change is on hold")
        with self.assertRaisesRegex(TaskError, "goal change is on hold"):
            self.change("patch", "not-the-hold", goal=goal, expected=1, proposal=advice["proposal"])
        with Store(self.checkout) as store:
            with self.assertRaisesRegex(sqlite3.IntegrityError, "goal change is on hold"), store.tx():
                store.db.execute("UPDATE tasks SET state='claimed' WHERE id=?", (late,))
            with self.assertRaisesRegex(sqlite3.IntegrityError, "goal change is on hold"), store.tx():
                store.db.execute("""INSERT INTO ru_goal_revisions SELECT id,revision+1,epoch,body
                                   FROM ru_goal_revisions WHERE id=? AND revision=1""", (goal,))

        def review(task):
            report = self.file(f"{task}-review.json", {"goal": goal, "revision": 1, "task": task, "taskRevision": 1,
                "criterion": CRITERION, "passed": True, "witness": {"kind": "deliverable"},
                "reason": "Independent verification under the original criterion."})
            with Store(self.checkout) as store:
                attest(store, task, "acceptance", report.name)

        self.bridge("finish", {"task": first, "fence": running["fence"], "result": "The first comparison is preserved."})
        review(first)
        self.bridge("goal_complete", selection | {"task": first, "key": "held-close"}, error="goal change is on hold")
        with Store(self.checkout) as store:
            gate = store.gates()[(first, "acceptance")]["revision"]
            with self.assertRaisesRegex(sqlite3.IntegrityError, "goal change is on hold"), store.tx():
                store.db.execute("INSERT INTO ru_goal_completions VALUES(?,1,?,1,?,'{}')", (goal, first, gate))

        def resolve(key, proposal, **fields):
            call = subprocess.run([sys.executable, "-B", str(DRIVER), "--project", str(self.checkout), "goal", "patch"],
                                  input=json_text({"id": goal, "expected": 1, "key": key, "proposal": proposal, **fields}),
                                  capture_output=True, encoding="utf-8", timeout=5)
            self.assertEqual(call.returncode, 0, call.stderr)
            return json.loads(call.stdout)

        self.bridge("goal_patch", {"id": goal, "key": "self-dismiss", "expected": 1, "proposal": hold["proposal"],
                                  "dismiss": True}, error="only the operator")
        dismissed = resolve("dismiss", hold["proposal"], dismiss=True)
        self.assertEqual((dismissed["status"], dismissed["revision"]), ("dismissed", 1))
        ready = self.view(id=goal)["goals"][0]
        self.assertEqual((ready["status"], ready["proposals"][-1]["status"]), ("ready", "dismissed"))
        self.assertNotIn("hold", ready)
        running = self.bridge("claim", {"task": late, "expected": 1})
        revised = self.bridge("goal_patch", requested | {"key": "user-hold-again"})
        applied = resolve("apply", revised["proposal"])
        self.assertEqual((applied["status"], applied["revision"]), ("applied", 2))
        delivered = "The second comparison arrived under the original criterion."
        self.bridge("finish", {"task": late, "fence": running["fence"], "result": delivered})
        review(late)
        current = self.view(id=goal)["goals"][0]
        self.assertEqual((current["revision"], current["criterion"], current["completion"]), (2, change["changes"]["criterion"], None))
        self.assertEqual([(link["goalRevision"], link["status"], link["state"]) for link in current["links"]],
                         [(1, "stale", "succeeded"), (1, "stale", "succeeded")])
        self.bridge("goal_complete", selection | {"task": late, "key": "superseded"}, error="goal revision changed")
        self.bridge("goal_link", selection | {"expected": 2, "task": late, "key": "recheck-late"})
        self.bridge("goal_complete", selection | {"expected": 2, "task": late, "key": "old-review"},
                    error="bind the exact goal, criterion and task revision")
        with Store(self.checkout, read_only=True) as store:
            self.assertEqual(store.tasks()[late]["result"]["deliverable_sha256"], fingerprint(delivered))
            self.assertIn((late, "acceptance"), store.gates())

    def test_exact_artifact_completion_rechecks_the_current_bytes(self):
        goal, task, artifact = "report", "recorded-report", "report.txt"
        self.change("create", "artifact-goal", goal=goal, actor=self.lead, title="Publish the reproducible report",
                    criterion=CRITERION, nextAction="Check the recorded report")
        self.file(artifact, "Comparison of both accounts and its remaining uncertainty.\n")
        with Store(self.checkout) as store:
            store.submit({"schema": 1, "limits": {"cpu": 1, "ram_mib": 64}, "tasks": [{"id": task, "artifacts": [artifact]}]})
            store.approve([task])
            external(store, task, reference="fixture-report")
            self.assertEqual(external(store, task), "succeeded")
        selection = {"goal": goal, "actor": self.lead, "expected": 1, "task": task, "taskRevision": 1}
        self.change("link", "artifact-result", **selection)
        report = self.file("review.json", {"goal": goal, "revision": 1, "task": task, "taskRevision": 1, "criterion": CRITERION,
            "passed": True, "witness": {"kind": "artifact", "path": artifact}, "reason": "The recorded report meets the written criterion."})
        with Store(self.checkout) as store:
            attest(store, task, "acceptance", report.name)
        completed = self.change("complete", "artifact-close", **selection)["completion"]
        self.assertEqual(completed["witness"]["sha256"], sha256(self.checkout / artifact))
        self.file(artifact, "Changed report")
        self.assertEqual(self.view(id=goal)["goals"][0]["status"], "proof_invalid")
        self.create()
        self.change("candidate", "sealed-candidate", candidate="variant")
        checksum = sha256(self.checkout / artifact)
        self.declare("sealed-report", custodian={"publicKey": "ssh-ed25519 " + "A" * 68,
            "evaluatorSha256": fingerprint("outside evaluator"), "casesSha256": checksum}, inputs={artifact: checksum})
        self.bridge("goal_link", {"id": goal, "key": "sealed-link", "expected": 1, "task": task, "taskRevision": 1},
                    error="goal task is unavailable")
        item, = self.view(id=goal)["goals"]
        self.assertEqual((item["status"], item["links"], item["completion"]), ("open", [], None))
        self.assertEqual(self.bridge("goal", {"id": goal, "revision": 1, "share": True}),
                         {"id": goal, "revision": 1, "title": "Publish the reproducible report", "criterion": CRITERION})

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

    def test_material_accuracy_revision_fences_stale_sealed_release(self):
        self.create()
        self.change("candidate", "variant", candidate="variant")
        self.declare("final", custodian={"publicKey": "ssh-ed25519 " + "A" * 68,
            "evaluatorSha256": fingerprint("evaluator"), "casesSha256": fingerprint("separate cases")})
        release = {"experiment": "final", "revision": 1, "candidate": "variant"}
        hold = self.change("patch", "hold-target", actor=self.lead, expected=1, changes={"target": "0.91"}, hold=True)
        with self.assertRaisesRegex(TaskError, "goal change is on hold"):
            self.change("reveal", "while-held", **release)
        self.change("patch", "apply-target", expected=1, proposal=hold["proposal"])
        with self.assertRaisesRegex(TaskError, "current goal evaluation for this cohort"):
            self.change("reveal", "stale-release", **release)
        self.assertEqual(self.goal()["reveals"], [])
        self.assertEqual(self.goal()["status"], "open")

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
