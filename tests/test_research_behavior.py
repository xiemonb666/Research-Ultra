"""Behavior governance against isolated project, RPG and Network ledgers."""

import json
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "assets/agent/research-ultra"))

from research_assets import Assets
from research_behavior import COOLDOWN, OFFER_LIFETIME, PLANNING_AGE, Behavior
from research_goals import Goals
from research_network import Network
from research_project import Project
from scientific_discovery import AXES, Discovery
from task_protocol import Store, TaskError, artifact_inventory, attest, fingerprint, json_text, wall
from task_schedule import GPU_EXTERNAL

QUESTION = "Does a change in the recurrence alter the ordering rule?"
GPU = "gpu-00000000-0000-0000-0000-000000000001"
MAIN = {"session": "alpha-main", "root": "alpha-main", "native": "Main", "role": "main", "depth": 0}
CHILD = {"session": "alpha-child", "root": "alpha-main", "native": "Challenge", "role": "research-challenger",
         "depth": 1, "parent": "Main"}
GRANDCHILD = {**CHILD, "session": "alpha-grandchild", "native": "Nested", "parent": CHILD["native"],
              "role": "research-collaborator", "depth": 2}
OTHER = {**MAIN, "session": "other-root", "root": "other-root"}
CAPACITY = {"schema": 1, "limits": {"cpu": 2, "ram_mib": 128}, "gpus": {GPU: {"vram_mib": 128}}}
PREDICTIONS = {"recurrence": ["ordered"], "lookup": ["ordered", "misordered"]}


def definition(question=QUESTION, name="ordering"):
    return {"id": name, "question": question, "scope": "Frozen integer inputs",
            "hypotheses": [{"id": "recurrence", "mechanism": "Recurrence", "conditions": "Integer inputs", "falsifier": "Order loss"},
                           {"id": "lookup", "mechanism": "Indexed lookup", "conditions": "Known table", "falsifier": "Table miss"}]}


class BehaviorContract(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, {key: "" for key in (
            "OMP_RU_KNOWLEDGE_DB", "OMP_RU_NETWORK_DB", "OMP_RU_ASSETS_DB", "OMP_RU_ASSETS_NETWORK")}))
        self.base = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="ru-behavior-"))).resolve()
        self.checkout = self.base / "alpha"
        self.checkout.mkdir()
        self.network_db = self.base / "network.sqlite3"
        self.assets_db = self.base / "assets.sqlite3"
        with Store(self.checkout, create=True) as store, store.tx():
            project = Project(store, setup=True)
            self.actor = project.participant(MAIN, join=True)[0]
            self.child_actor = project.participant(CHILD, join=True)[0]
            project.participant(OTHER, join=True)
            Discovery(store).question(definition())

    def view(self, origin=MAIN, **data):
        with Store(self.checkout, read_only=True) as store:
            return Behavior(store).view(data, origin)

    def startup(self, origin, *parents):
        chain = [{key: parent[key] for key in ("native", "session")} for parent in parents]
        with Store(self.checkout, read_only=True) as store:
            return Behavior(store).startup({"parents": chain}, origin)

    def observe(self, origin=MAIN, **data):
        with Store(self.checkout) as store, store.tx():
            return Behavior(store).observe(data, origin)

    def change(self, op, origin=None, **data):
        with Store(self.checkout) as store, store.tx():
            actor = Project(store).participant(origin, join=False)[0] if origin else "operator"
            return Behavior(store).change(actor, origin is None, op, data, origin)

    def enable(self):
        return self.change("auto", session=MAIN["root"], expected=0, reason="Enable advisory behavior for this branch")

    def task(self, name, *, gpu=False, approve=True, metric=False, preregister=True, question="ordering", due=None, native=None, **science):
        path = f"{name}/metrics.json" if metric else f"{name}.out"
        spec = {"id": name, "argv": [sys.executable, "-B", "-c", "pass", path], "timeout": 2,
                "resources": {"cpu": 1, "ram_mib": 32}, "artifacts": [path]}
        if gpu:
            spec["gpu"] = {"vram_mib": 64}
        if due:
            spec["deps"] = [{"task": due, "require": "acceptance"}]
        with Store(self.checkout) as store:
            store.submit(CAPACITY | {"tasks": [spec]})
            receipt = None
            if preregister:
                plan = {"id": name, "task": name, "question": question, "intervention": "Reverse the order of the recurrence",
                        "stop": "One fixed comparison", "outcomes": ["ordered", "misordered"], "predictions": PREDICTIONS,
                        "controls": {"positive": "Known order", "negative": "Known counterexample"},
                        "upper": {"seconds": 2, "quota": 0, "gpu_seconds": 2 if gpu else 0}, **science}
                with store.tx():
                    receipt = Discovery(store).experiment(plan, allow_custodian="custodian" in science, origin=native)
            if approve:
                store.approve([name])
            return receipt

    def complete(self, receipt, *, outcome="ordered", failure=None, metric=None):
        name = receipt["experiment"]
        with Store(self.checkout) as store, store.tx():
            spec = store.tasks()[name]["spec"]
            path = self.checkout / spec["artifacts"][0]
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(json_text(metric) if metric else outcome, encoding="ascii")
            result = {"exit_code": 0, "artifacts": artifact_inventory(self.checkout, spec), "receipt": None, "bindings": {}}
            store.db.execute("UPDATE tasks SET result=?,state='succeeded',stopped=? WHERE id=?",
                             (json_text(result), wall(), name))
            store.event(name, "succeeded", {"exit_code": 0})
        review = {"protocol": receipt["protocol"], "outcome": outcome, "note": "Verified using the integer oracle",
                  "checks": {axis: {"passed": failure is None or axis != "mechanism", "witness": spec["artifacts"][0],
                                    "observation": "Independent oracle comparison"} for axis in AXES}}
        if failure:
            review["failure"] = failure
        path = f"{name}-review.json"
        (self.checkout / path).write_text(json_text(review), encoding="ascii")
        with Store(self.checkout) as store:
            attest(store, name, "evidence" if failure else "acceptance", path)

    def block(self, name, reason=GPU_EXTERNAL):
        with Store(self.checkout) as store, store.tx():
            store.db.execute("UPDATE tasks SET reason=? WHERE id=?", (reason, name))
            store.event(name, "blocked", {"reason": reason})

    @staticmethod
    def detector(view, kind):
        return next(row for row in view["detectors"] if row["kind"] == kind)

    def goal(self):
        self.cohort = fingerprint("frozen public development cases")
        with Store(self.checkout) as store, store.tx():
            service = Goals(store)
            service.change("operator", True, "goal_create", {"id": "accuracy", "key": "create", "title": "Order accuracy", "target": "0.9",
                           "protocol": {"metric": "accuracy", "cohort": self.cohort, "artifact": "metrics.json", "total": 10}})
            for name, baseline in (("baseline", True), ("new", False)):
                service.change("operator", True, "goal_candidate", {"id": "accuracy", "key": f"add-{name}", "candidate": name, "baseline": baseline})

    def enroll(self, checkout, origin, *, create=False):
        checkout.mkdir(exist_ok=True)
        with Network(self.network_db, checkout, create=create) as network:
            network.enroll()
            network.enroll(checkout.name)
            actor, fields = network.identity(origin)
            network.touch(actor, fields, {})
            return network.project_id, actor

    def publish(self, checkout, actor, question, *, status="idle"):
        with Network(self.network_db, checkout) as network, network.transaction(write=True):
            network.db.execute("UPDATE actors SET status=? WHERE id=?", (status, actor))
            network.profile(network.actor(actor), {"question": question, "tags": ["recurrence"]})

    def test_small_variations_in_same_reviewed_design_support_structural_review(self):
        self.enable()
        for name, change in (("first", "Reverse first slot"), ("second", "Reverse second slot"), ("third", "Reverse third slot")):
            self.complete(self.task(name, intervention=change))
        view = self.view(question="ordering")
        self.assertEqual(view["candidate"]["type"], "conservatism")
        self.assertEqual(view["effective"]["mode"], "radical-exploration")
        self.assertEqual(len(view["candidate"]["evidence"]), 3)

    def test_old_approved_plans_without_execution_and_parked_work(self):
        self.enable()
        for name in ("first", "second", "third"):
            self.task(name)
        with patch("research_behavior.wall", return_value=wall() + PLANNING_AGE + 1):
            view = self.view(question="ordering")
            self.assertEqual(view["candidate"]["type"], "stagnation")
            self.assertTrue(all(ref["event"] == "approved" for ref in view["candidate"]["evidence"]))
        with Store(self.checkout) as store, store.tx():
            store.event("first", "research_task_parked", {"actor": self.actor})
        with patch("research_behavior.wall", return_value=wall() + PLANNING_AGE + 1):
            self.assertNotEqual(self.detector(self.view(question="ordering"), "stagnation")["state"], "observed")

    def test_repeats_use_current_review_and_deduplicate_equivalent_rows(self):
        self.enable()
        split = {"recurrence": ["ordered"], "lookup": ["misordered"]}
        self.complete(self.task("reference", predictions=split))
        self.task("repeat", predictions=split)
        first = self.observe(question="ordering")
        self.assertEqual(first["candidate"]["type"], "avoid-repeat")
        self.assertTrue(first["recorded"])
        self.assertFalse(self.observe(question="ordering")["recorded"])
        with Store(self.checkout) as store:
            store.approve(["repeat"], approved=False)
        self.task("other-copy", predictions=split)
        self.assertTrue(self.observe(question="ordering")["recorded"])
        history = self.view(question="ordering")["history"]
        self.assertEqual([event["action"] for event in history], ["deduplicated", "withdrawn", "suggested"])
        self.assertFalse(self.observe(question="ordering")["recorded"])
        with Store(self.checkout) as store:
            attest(store, "reference", "acceptance", None)
        self.assertIsNone(self.view(question="ordering")["candidate"])

    def test_network_exact_match_explicit_replication_close_and_revoke(self):
        self.enable()
        peer_checkout, hidden_checkout = self.base / "beta", self.base / "hidden"
        own, me = self.enroll(self.checkout, MAIN, create=True)
        remote, peer = self.enroll(peer_checkout, {**MAIN, "session": "beta-main", "root": "beta-main"})
        _, hidden = self.enroll(hidden_checkout, {**MAIN, "session": "hidden-main", "root": "hidden-main"})
        self.publish(self.checkout, me, QUESTION)
        self.publish(peer_checkout, peer, QUESTION)
        self.publish(hidden_checkout, hidden, QUESTION)
        os.environ["OMP_RU_NETWORK_DB"] = str(self.network_db)
        self.assertEqual(self.view()["network"]["relations"], [])
        with Network(self.network_db, self.checkout) as network:
            network.grant(own, remote, {"discover", "delegation"})
        [relation] = self.view()["network"]["relations"]
        self.assertEqual(relation["state"], "potential-overlap")
        self.assertEqual(self.view()["candidate"]["type"], "differentiate-overlap")
        with Network(self.network_db, self.checkout) as network, network.transaction(write=True):
            request = network.request(network.actor(me), {"key": "replication", "to": peer, "scope": "replication", "question": QUESTION,
                "context": "Independently test the published ordering claim", "deliverable": "Oracle comparison", "acceptance": "Frozen cases"})
        with Network(self.network_db, peer_checkout) as network, network.transaction(write=True):
            network.transition(network.actor(peer), "respond", {"request": request["request"], "revision": 1, "response": "accept"})
        [relation] = self.view()["network"]["relations"]
        self.assertEqual(relation["state"], "independent-replication")
        self.assertIsNone(self.view()["candidate"])
        self.publish(peer_checkout, peer, QUESTION, status="closed")
        self.assertEqual(self.view()["network"]["relations"], [])
        self.publish(peer_checkout, peer, QUESTION)
        with Network(self.network_db, self.checkout) as network:
            network.grant(own, remote, set(), revoke=True)
        self.assertEqual(self.view()["network"]["relations"], [])

    def test_learning_candidate_freeze_gate_requires_an_explicit_nondiscriminating_probe(self):
        self.enable()
        self.goal()
        self.task("freeze", mode="exploration", predictions={}, controls={})
        self.task("learn", gpu=True, due="freeze", goal={"id": "accuracy", "revision": 1, "candidate": "new"})
        view = self.view(question="ordering")
        self.assertEqual(view["candidate"]["type"], "review-frozen-gate")
        self.assertIn("new approved protocol", view["candidate"]["action"])
        with Store(self.checkout) as store:
            self.assertEqual(store.tasks()["learn"]["spec"]["deps"], [{"task": "freeze", "require": "acceptance"}])

    def test_gpu_blocker_uses_approved_bounded_relevant_cpu_task(self):
        self.enable()
        self.task("accelerated", gpu=True)
        self.block("accelerated")
        self.task("cpu", predictions={"recurrence": ["ordered"], "lookup": ["misordered"]})
        view = self.view(question="ordering", focus="accelerated")
        self.assertEqual(view["candidate"]["type"], "gpu-alternative")
        self.assertEqual([source["task"] for source in view["candidate"]["evidence"]], ["accelerated", "cpu"])
        self.assertEqual(view["candidate"]["evidence"][0]["event"], "blocked")

    def test_reviewed_negative_is_material_progress(self):
        self.enable()
        self.complete(self.task("mechanism"), failure="mechanism")
        view = self.view(question="ordering")
        self.assertEqual(view["candidate"]["type"], "learn-from-negative")
        self.assertEqual(view["effective"]["mode"], "mechanism-discovery")
        self.assertEqual(self.detector(view, "stagnation")["state"], "clear")
        self.assertEqual(view["progress"]["outcomes"][0]["finding"], "mechanism")

    def test_frozen_goal_target_crossing_recommends_independent_confirmation(self):
        self.enable()
        self.goal()
        for name, correct in (("baseline", 6), ("new", 9)):
            receipt = self.task(name, metric=True, native=MAIN, goal={"id": "accuracy", "revision": 1, "candidate": name})
            self.complete(receipt, metric={"metric": "accuracy", "cohort": self.cohort, "correct": correct, "total": 10})
        self.assertTrue(self.observe(context=True)["recorded"])
        view = self.view(context=True)
        self.assertEqual(view["candidate"]["type"], "confirm-breakthrough")
        self.assertEqual(view["effective"]["mode"], "scientific-confirmation")
        policy = self.startup(GRANDCHILD, CHILD, MAIN)
        self.assertEqual(policy["effective"], {key: view["effective"][key] for key in (
            "mode", "source", "rule", "stage", "recheckAt", "version")})
        self.assertEqual(policy["effective"]["recheckAt"], view["candidate"]["expires"])
        self.assertIsNone(policy["candidate"])

    def test_startup_selects_released_goal_and_pins_revision_before_redaction(self):
        self.enable()
        self.goal()
        self.task("goal-probe", approve=False, native=MAIN, goal={"id": "accuracy", "revision": 1, "candidate": "new"})
        child = GRANDCHILD | {"role": "research-mechanism"}

        def resolved(expected_revision):
            joined = self.view(CHILD, context=True)["effective"]
            self.assertEqual(joined["goal"], {"id": "accuracy", "version": expected_revision})
            policy = self.startup(child, CHILD, MAIN)
            self.assertEqual(policy["effective"], {"mode": "rapid-validation", "source": "goal", "rule": None,
                            "stage": None, "version": joined["version"], "recheckAt": None})
            self.assertIsNone(policy["scope"]["question"])
            self.assertIsNone(policy["scope"]["focus"])
            self.assertEqual(policy["interventions"], [])
            self.assertIsNone(policy["candidate"])
            return policy["effective"]["version"]

        before = resolved(1)
        with Store(self.checkout) as store, store.tx():
            Goals(store).change("operator", True, "goal_patch", {"id": "accuracy", "key": "revise-goal", "expected": 1,
                                "changes": {"title": "Updated ordering goal"}})
        self.assertNotEqual(resolved(2), before)

    def test_unrelated_setting_does_not_change_startup_focus_or_policy_pin(self):
        self.enable()
        with Store(self.checkout) as store, store.tx():
            project = Project(store)
            project.defined(self.child_actor, {"tasks": [{"id": "parent-focus", "work": "Check the first table."}]})
            Discovery(store).question(definition("Does the second table preserve the rank?", "second-table"), origin=MAIN)
            project.claim(self.child_actor, {"task": "parent-focus"})
        self.task("newer-experiment", question="second-table", native=MAIN, approve=False)
        self.assertEqual(self.view(context=True)["scope"]["question"], "second-table")
        self.assertEqual(self.view(CHILD, context=True)["scope"]["focus"], "parent-focus")
        before = self.startup(GRANDCHILD, CHILD, MAIN)
        self.change("pause", session=MAIN["root"], focus="unrelated-third-table", expected=0,
                    reason="Review a different work item")
        self.assertEqual(self.startup(GRANDCHILD, CHILD, MAIN), before)
        self.change("override", session=MAIN["root"], focus="parent-focus", expected=0,
                    mode="integration", reason="Compose the checked controls")
        self.assertEqual(self.startup(GRANDCHILD, CHILD, MAIN)["effective"]["mode"], "integration")

    def test_restore_reopens_current_branch_projection_and_expires_offers_once(self):
        self.enable()
        self.task("eligible", predictions={"recurrence": ["ordered"], "lookup": ["misordered"]})
        observed = self.observe(question="ordering")
        self.assertEqual(self.view(question="ordering", context=True)["cursor"], observed["cursor"])
        self.assertTrue(observed["recorded"])
        with patch("research_behavior.wall", return_value=wall() + OFFER_LIFETIME + 1):
            self.assertTrue(self.observe(question="ordering")["recorded"])
            self.assertEqual(self.view(question="ordering")["candidate"]["state"], "expired")
            self.assertFalse(self.observe(question="ordering")["recorded"])

    def test_context_selects_public_branch_question_and_respects_scoped_override(self):
        self.task("public", native=MAIN)
        self.change("override", session=MAIN["root"], question="ordering", expected=0,
                    mode="integration", reason="Compose the baselines in this question")
        current = self.view(context=True)
        self.assertEqual(current["scope"]["question"], "ordering")
        self.assertEqual(current["effective"]["mode"], "integration")
        self.assertEqual(self.view(CHILD, context=True)["effective"]["version"], current["effective"]["version"])
        self.assertIsNone(self.view(OTHER, context=True)["effective"]["mode"])

    def test_behavior_defaults_to_silence_until_activated(self):
        self.task("eligible", predictions={"recurrence": ["ordered"], "lookup": ["misordered"]})
        report = self.view(question="ordering", brief=True)
        self.assertIsNone(report["effective"]["mode"])
        self.assertEqual(report["detectors"], [])
        self.assertIsNone(report["candidate"])
        self.assertFalse(self.observe(question="ordering")["recorded"])
        self.enable()
        self.assertEqual(self.view(question="ordering", brief=True)["candidate"]["type"], "validate-candidate")

    def test_advice_requires_a_guaranteed_discriminating_step(self):
        self.enable()
        self.task("overlap", outcomes=["ordered", "misordered", "tie"],
                  predictions={"recurrence": ["ordered", "tie"], "lookup": ["misordered", "tie"]})
        self.assertIsNone(self.view(question="ordering", brief=True)["candidate"])
        self.task("distinguishes", predictions={"recurrence": ["ordered"], "lookup": ["misordered"]})
        offer = self.view(question="ordering", brief=True)["candidate"]
        self.assertEqual(offer["evidence"][0]["task"], "distinguishes")

    def test_child_inherits_root_scope_and_cannot_select_another_branch(self):
        self.change("override", session=MAIN["root"], expected=0, mode="integration", reason="Combine compatible mechanisms")
        self.assertEqual(self.view(CHILD)["effective"], self.view()["effective"])
        self.assertIsNone(self.view(OTHER)["effective"]["mode"])
        with self.assertRaisesRegex(TaskError, "outside the native branch"):
            self.view(CHILD, session=OTHER["root"])
        with self.assertRaisesRegex(TaskError, "requires the operator"):
            self.change("override", CHILD, expected=0, mode="rapid-validation", reason="Attempted override")

    def test_startup_only_inherits_policy_until_join(self):
        with Store(self.checkout) as store, store.tx():
            project = Project(store)
            project.defined(self.actor, {"tasks": [
                {"id": "root-focus", "work": "Check the first table."},
                {"id": "parent-focus", "work": "Check the second table."},
            ]})
            project.claim(self.actor, {"task": "root-focus"})
            project.claim(self.child_actor, {"task": "parent-focus"})
        self.change("override", session=MAIN["root"], focus="root-focus", expected=0,
                    mode="integration", reason="Use the new control")
        self.change("override", session=MAIN["root"], focus="parent-focus", expected=0,
                    mode="integration", reason="Parent-only rationale")
        parent = self.view(CHILD, brief=True, context=True)
        self.assertEqual(self.startup(CHILD, MAIN), parent)
        self.assertEqual(parent["effective"]["task"]["id"], "parent-focus")
        before = self.startup(GRANDCHILD, CHILD, MAIN)
        for role in ("research-collaborator", "research-challenger", "research-mechanism", "research-experiment", "research-methods"):
            with self.subTest(role=role):
                startup = self.startup(GRANDCHILD | {"role": role}, CHILD, MAIN)
                self.assertTrue(startup.pop("policyOnly"))
                self.assertEqual(startup.keys(), parent.keys())
                self.assertEqual(startup["scope"], parent["scope"] | {"question": None, "focus": None})
                self.assertEqual(startup["effective"]["mode"], "integration")
                self.assertEqual(startup["state"], {"revision": 1, "configuredRevision": 1, "setting": "override",
                                                   "mode": "integration", "reason": None})
                self.assertIsNone(startup["candidate"])
                self.assertEqual(startup["detectors"], [])
                self.assertEqual(startup["interventions"], [])
                self.assertFalse({"question", "task", "goal"} & startup["effective"].keys())
                body = json.dumps(startup)
                self.assertNotIn("Parent-only rationale", body)
                self.assertNotIn("parent-focus", body)
        self.change("pause", session=MAIN["root"], focus="parent-focus", expected=1, reason="Suspend scoped advice")
        paused = self.startup(GRANDCHILD, CHILD, MAIN)
        self.assertEqual(paused["effective"]["source"], "paused")
        self.assertIsNone(paused["effective"]["mode"])
        with Store(self.checkout) as store, store.tx():
            project = Project(store)
            project.transition("release", self.child_actor, False, {"task": "parent-focus", "fence": 1})
            self.assertIsNone(store.db.execute("SELECT 1 FROM ru_participants WHERE session=?", (GRANDCHILD["session"],)).fetchone())
        fallback = self.startup(GRANDCHILD, CHILD, MAIN)
        self.assertEqual(fallback["state"], before["state"])
        self.assertEqual(fallback["effective"]["mode"], "integration")
        self.assertNotEqual(fallback["effective"]["version"], before["effective"]["version"])

    def test_startup_does_not_inherit_protected_experiment_scope(self):
        self.enable()
        self.goal()
        before = self.startup(GRANDCHILD, CHILD, MAIN)
        self.task("sealed-proof", native=CHILD, goal={"id": "accuracy", "revision": 1, "candidate": "new"}, custodian={
            "publicKey": "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAI" + "A" * 43,
            "evaluatorSha256": fingerprint("independent-evaluator"), "casesSha256": fingerprint("sealed-cases"),
        })
        self.change("override", session=MAIN["root"], question="ordering", expected=0,
                    mode="scientific-confirmation", reason="Private evaluation scope")
        startup = self.startup(GRANDCHILD, CHILD, MAIN)
        self.assertEqual(startup, before)
        self.assertEqual(startup["effective"]["mode"], "mechanism-discovery")
        self.assertEqual(startup["state"]["setting"], "auto")
        self.task("public-proof", native=CHILD)
        self.assertEqual(self.startup(GRANDCHILD, CHILD, MAIN)["effective"]["mode"], "scientific-confirmation")

    def test_startup_rejects_unknown_roles_and_mismatched_lineage(self):
        cases = (
            (GRANDCHILD | {"role": "research-falsifier"}, (CHILD, MAIN), "startup roles"),
            (GRANDCHILD | {"role": "unknown"}, (CHILD, MAIN), "startup roles"),
            (GRANDCHILD, (MAIN,), "lineage depth"),
            (GRANDCHILD | {"parent": MAIN["native"]}, (CHILD, MAIN), "parent or root"),
            (GRANDCHILD | {"root": OTHER["root"]}, (CHILD, MAIN), "parent or root"),
            (GRANDCHILD | {"root": OTHER["root"]}, (CHILD, OTHER), "joined project"),
            (GRANDCHILD, (CHILD | {"session": "forged-parent"}, MAIN), "joined project"),
            (GRANDCHILD | {"session": CHILD["session"]}, (CHILD, MAIN), "aliased"),
            (GRANDCHILD | {"native": CHILD["native"]}, (CHILD, MAIN), "aliased"),
            (CHILD | {"role": "research-experiment"}, (MAIN,), "joined project"),
        )
        for origin, parents, error in cases:
            with self.subTest(origin=origin, parents=parents):
                with self.assertRaisesRegex(TaskError, error):
                    self.startup(origin, *parents)

    def test_startup_applies_current_rpg_policy_to_the_child_cohort(self):
        root = MAIN | {"session": "enrolled-main", "root": "enrolled-main"}
        child = CHILD | {"session": "enrolled-child", "root": root["root"]}
        reader = child | {"session": "enrolled-reader", "native": "Reader", "role": "research-mechanism"}
        own, root_actor = self.enroll(self.checkout, root, create=True)
        _, child_actor = self.enroll(self.checkout, child)
        with Assets(self.assets_db, self.network_db, self.checkout, operator=True, create=True):
            pass
        os.environ.update(OMP_RU_ASSETS_DB=str(self.assets_db), OMP_RU_ASSETS_NETWORK=str(self.network_db))

        def rpg(action, key, data, *, checkout=self.checkout):
            with Assets(self.assets_db, self.network_db, checkout, operator=True) as assets:
                return assets.execute("rpg", action, data, key)

        def approve(name, mode, *, checkout=self.checkout, **fields):
            draft = rpg("propose", f"propose-{name}", {"id": name, "expected": 0, "title": name, "summary": "Bound the advice",
                "body": "Formal policy for the approved cohort", "projects": [own],
                "effect": {"key": "rbg-mode", "value": mode}, **fields}, checkout=checkout)
            return rpg("approve", f"approve-{name}", {"id": name, "expected": draft["head"], "version": draft["version"],
                                                      "reason": "Reviewed exact scope"}, checkout=checkout)

        def start_stage(name, mode, role, actor):
            approved = approve(name, mode, scope="stage", level="HARD", cohort={"roles": [role], "actors": [actor]},
                               stage={"start_condition": "Start", "completion_condition": "Complete", "exit_condition": "Exit"})
            return rpg("start_stage", f"start-{name}", {"id": name, "expected": approved["head"], "reason": "Opened stage"})

        common = approve("branch-policy", "rapid-validation", scope="session", session=root["session"])
        start_stage("parent-stage", "radical-exploration", "main", root_actor)
        stage = start_stage("child-stage", "scientific-confirmation", child["role"], child_actor)
        effective = self.startup(child, root)["effective"]
        self.assertEqual(effective["mode"], "scientific-confirmation")
        self.assertEqual(effective["rule"]["id"], stage["id"])
        self.assertEqual(effective["stage"], {"id": stage["id"], "version": stage["version"], "scope": "stage"})
        read_only = self.startup(reader, root)["effective"]
        self.assertEqual(read_only["mode"], "rapid-validation")
        self.assertEqual(read_only["rule"]["id"], common["id"])
        self.assertIsNone(read_only["stage"])
        sibling = child | {"session": "enrolled-sibling", "native": "Sibling"}
        self.assertEqual(self.startup(sibling, root)["effective"], read_only)
        rpg("state", "pause-child-stage", {"id": stage["id"], "expected": stage["head"], "state": "paused", "reason": "Hold stage"})
        self.assertEqual(self.startup(child, root)["effective"], read_only)
        remote_checkout = self.base / "partner"
        remote, _ = self.enroll(remote_checkout, MAIN)
        with Network(self.network_db, self.checkout) as network:
            network.grant(own, remote, {"governance"})
        shared = approve("shared-rule", "integration", checkout=remote_checkout, scope="project", level="HARD")
        self.assertEqual(self.startup(reader, root)["effective"]["rule"]["id"], shared["id"])
        with Network(self.network_db, self.checkout) as network:
            network.grant(own, remote, set(), revoke=True)
        self.assertEqual(self.startup(reader, root)["effective"], read_only)
        with self.assertRaisesRegex(TaskError, "registered project branch root"):
            self.startup(reader | {"parent": "Alias"}, root | {"native": "Alias"})

    def test_rpg_stage_and_rules_are_current_and_operator_can_pause(self):
        own, _ = self.enroll(self.checkout, MAIN, create=True)
        with Assets(self.assets_db, self.network_db, self.checkout, operator=True, create=True):
            pass
        os.environ.update(OMP_RU_ASSETS_DB=str(self.assets_db), OMP_RU_ASSETS_NETWORK=str(self.network_db))

        def rpg(action, key, data):
            with Assets(self.assets_db, self.network_db, self.checkout, operator=True) as assets:
                return assets.execute("rpg", action, data, key)

        draft = rpg("propose", "draft", {"id": "confirmation", "expected": 0, "title": "Confirm ordering",
            "summary": "Review the accepted ordering evidence", "body": "Require a distinct confirmation design", "scope": "stage",
            "projects": [own], "level": "HARD", "effect": {"key": "rbg-mode", "value": "scientific-confirmation"},
            "stage": {"start_condition": "First pass is accepted", "completion_condition": "Replicate", "exit_condition": "Question withdrawn"}})
        self.assertIsNone(self.view()["effective"]["rule"])
        approved = rpg("approve", "approve", {"id": draft["id"], "expected": draft["head"], "version": draft["version"], "reason": "Checked"})
        started = rpg("start_stage", "start", {"id": draft["id"], "expected": approved["head"], "reason": "The development run was accepted"})
        effective = self.view()["effective"]
        self.assertEqual((effective["rule"]["id"], effective["rule"]["version"]), (started["id"], started["version"]))
        self.assertEqual(effective["stage"]["version"], started["version"])
        self.assertEqual(effective["mode"], "scientific-confirmation")
        with self.assertRaisesRegex(TaskError, "HARD RPG"):
            self.change("override", session=MAIN["root"], expected=0, mode="integration", reason="Conflicting policy")
        paused = self.change("pause", session=MAIN["root"], expected=0, reason="Hold on advice")
        self.assertEqual(paused["effective"]["source"], "paused")
        self.assertFalse(self.observe()["recorded"])
        self.change("auto", session=MAIN["root"], expected=1, mode="integration", reason="Approved fallback")
        rpg("complete_stage", "complete", {"id": draft["id"], "expected": started["head"], "reason": "Finished", "outcome": "completed"})
        self.assertEqual(self.view()["effective"]["mode"], "integration")
        os.environ["OMP_RU_ASSETS_DB"] = str(self.base / "missing.sqlite3")
        self.assertEqual(self.view()["effective"]["source"], "unavailable")

    def test_joined_child_can_rebut_with_a_reason_and_stale_responses_fail(self):
        self.enable()
        self.task("eligible", predictions={"recurrence": ["ordered"], "lookup": ["misordered"]})
        before = self.view(question="ordering")
        offer = before["candidate"]
        request = {"id": offer["id"], "expected": 0, "question": "ordering", "reason": "A cheaper oracle already resolves the same distinction"}
        after = self.change("reject", CHILD, **request)
        self.assertEqual(after["candidate"]["state"], "rejected")
        self.assertEqual(after["history"][0]["actor"], self.child_actor)
        self.assertEqual(after["history"][0]["reason"], request["reason"])
        self.assertEqual(self.change("reject", CHILD, **request)["history"], after["history"])
        self.assertLessEqual(after["candidate"]["cooldownUntil"], wall() + COOLDOWN)
        with self.assertRaisesRegex(TaskError, "no longer open"):
            self.change("accept", session=MAIN["root"], **request)
        self.change("pause", session=MAIN["root"], question="ordering", expected=0, reason="Wait for updated evidence")
        with self.assertRaisesRegex(TaskError, "revision changed"):
            self.change("reject", CHILD, **request)

    def test_unapproved_gpu_and_cpu_never_generate_execution_suggestion(self):
        self.enable()
        self.task("accelerated", gpu=True, approve=False)
        self.block("accelerated")
        self.task("cpu", approve=False)
        view = self.observe(question="ordering")
        self.assertIsNone(view["candidate"])
        self.assertFalse(view["recorded"])
        with Store(self.checkout) as store:
            self.assertTrue(all(not row["approved"] and row["state"] == "queued" for row in store.tasks().values()))

    def test_protected_and_activity_changes_do_not_invalidate_cached_projection(self):
        self.enable()
        self.task("public")
        self.observe(question="ordering")
        before = self.view(question="ordering", context=True)
        detail = self.view(question="ordering")
        with Store(self.checkout) as store, store.tx():
            Discovery(store).question(definition("Sealed-only question", "private-question"))
            for i in range(25):
                store.event(None, "blind_report_recorded", {"pair": f"private-{i}", "state": "sealed"})
                store.event(None, "message_committed", {"message": i + 1, "actor": self.actor})
        self.task("sealed-unseen", question="private-question", custodian={
            "publicKey": "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAI" + "A" * 43,
            "evaluatorSha256": fingerprint("evaluator"), "casesSha256": fingerprint("sealed-cases")})
        self.assertEqual(self.view(question="ordering", context=True), before)
        self.assertEqual(self.view(question="ordering"), detail)
        self.assertNotIn("history", before)
        self.assertLess(len(json.dumps(before)), len(json.dumps(detail)))
        self.assertFalse(self.observe(question="ordering")["recorded"])
        self.assertNotIn("sealed-unseen", json.dumps(self.view(question="private-question")))


if __name__ == "__main__":
    unittest.main()
