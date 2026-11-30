"""Principle governance through the shared assets authority and real network identities."""

from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "assets/agent/research-ultra"))

from research_assets import Assets
from research_network import Network
from research_principles import WRITES
from task_protocol import TaskError


def root(session):
    return {"session": session, "root": session, "native": "Main", "role": "main", "depth": 0}


def principle_ids(snapshot):
    return {row["id"] for row in snapshot["principles"]}


class PrinciplesContract(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory(prefix="ru-principles-")
        self.addCleanup(temporary.cleanup)
        base = Path(temporary.name).resolve()
        self.network = base / "network.sqlite3"
        self.assets = base / "assets.sqlite3"
        self.workspaces, self.projects = {}, {}
        for project in ("alpha", "beta", "gamma"):
            checkout = base / project
            checkout.mkdir()
            self.workspaces[project] = checkout
            with Network(self.network, checkout, create=project == "alpha") as network:
                network.enroll()
                if project != "alpha":
                    network.enroll(project)
                self.projects[project] = network.project_id
        self.origins = {
            "alpha": ("alpha", root("alpha-main")), "other": ("alpha", root("alpha-other")),
            "child": ("alpha", {"session": "alpha-child", "root": "alpha-main", "native": "0-Challenge",
                                "parent": "Main", "role": "research-challenger", "depth": 1}),
            "beta": ("beta", root("beta-main")), "gamma": ("gamma", root("gamma-main")),
        }
        self.actors = {}
        for actor, (project, origin) in self.origins.items():
            with Network(self.network, self.workspaces[project]) as network:
                identity, fields = network.identity(origin)
                network.touch(identity, fields, {})
                self.actors[actor] = identity
        with Assets(self.assets, self.network, self.workspaces["alpha"], operator=True, create=True):
            pass
        self.operations = 0

    def call(self, action, data=None, *, actor="alpha", operator=False, workspace="alpha", domain="rpg"):
        project, origin = (workspace, None) if operator else self.origins[actor]
        self.operations += 1
        key = f"test-operation-{self.operations}" if action in WRITES else None
        with Assets(self.assets, self.network, self.workspaces[project], origin=origin, operator=operator) as store:
            return store.execute(domain, action, data if data is not None else {}, key)

    def grant(self, first, second, *, revoke=False):
        with Network(self.network, self.workspaces[first]) as network:
            network.grant(self.projects[first], self.projects[second], set() if revoke else {"governance"}, revoke=revoke)

    def propose(self, item, *, actor="alpha", **fields):
        return self.call("propose", {"id": item, "expected": 0, "title": item, "summary": f"Execute {item}.",
                                     "body": f"Full policy for {item}.", **fields}, actor=actor)

    def approve(self, draft, *, workspace="alpha"):
        return self.call("approve", {"id": draft["id"], "expected": draft["head"], "version": draft["version"],
                                     "reason": "Reviewed the exact proposal and approved the scope."},
                         operator=True, workspace=workspace)

    def change_state(self, row, state):
        return self.call("state", {"id": row["id"], "expected": row["head"], "state": state,
                                  "reason": "Operator reviewed this lifecycle transition."}, operator=True)

    def test_canonical_project_scope_and_verified_session_inheritance(self):
        universal = self.approve(self.propose("integrity", scope="global", level="HARD"))
        mission = self.approve(self.propose("mission", scope="project", body="  Keep exact Markdown indentation.\n"))
        self.approve(self.propose("root-only", scope="session", level="HARD"))
        child = self.approve(self.propose("child-only", actor="child", scope="session"))
        with Network(self.network, self.workspaces["alpha"]) as network:
            network.enroll("named-alpha")
            self.assertEqual(network.project_id, self.projects["alpha"])
        cases = {
            "alpha": {"integrity", "mission", "root-only"},
            "child": {"integrity", "mission", "root-only", "child-only"},
            "other": {"integrity", "mission"}, "beta": {"integrity"}, "gamma": {"integrity"},
        }
        for actor, expected in cases.items():
            with self.subTest(actor=actor):
                result = self.call("effective", actor=actor)
                self.assertEqual(principle_ids(result), expected)
                self.assertTrue(all("body" not in row for row in result["principles"]))
                self.assertEqual(result["pins"], [[row["id"], row["version"]] for row in result["principles"]])
        self.assertEqual(self.call("effective", {"project": "named-alpha"})["context"]["project"], self.projects["alpha"])
        inspected = self.call("effective", {"actor": self.actors["child"], "session": "alpha-child"}, operator=True)
        self.assertEqual(principle_ids(inspected), cases["child"])
        self.assertEqual(inspected["digest"], self.call("effective", actor="child")["digest"])
        listed = self.call("list", {"query": "mission", "scope": "project"})["principles"]
        self.assertEqual([row["id"] for row in listed], ["mission"])
        self.assertNotIn("body", listed[0])
        exact = self.call("get", {"id": "mission", "version": mission["version"]})
        self.assertEqual(exact["projects"], [self.projects["alpha"]])
        self.assertEqual(exact["body"], "  Keep exact Markdown indentation.\n")
        self.assertEqual(self.call("get", {"id": "integrity", "version": universal["version"]}, actor="gamma")["state"], "active")
        with self.assertRaisesRegex(TaskError, "native session unavailable"):
            self.call("effective", {"actor": self.actors["child"]}, actor="other")
        with self.assertRaisesRegex(TaskError, "principle version unavailable"):
            self.call("get", {"id": "child-only", "version": child["version"]}, actor="other")
        with self.assertRaisesRegex(TaskError, "governance"):
            self.call("effective", {"project": "beta"})
        with self.assertRaisesRegex(TaskError, "unavailable"):
            self.propose("scope-typo", scope="project", projects=["betta"])
        with self.assertRaisesRegex(TaskError, "unknown field"):
            self.propose("field-typo", porjects=["beta"])

    def test_review_requires_operator_and_an_exact_pending_head_even_after_aba(self):
        first = self.propose("fairness", scope="global", level="HARD", body="Policy A")
        self.assertEqual((first["current"], first["pending"], first["state"]), (None, first["version"], "proposed"))
        self.assertEqual(self.call("effective")["principles"], [])
        with self.assertRaisesRegex(TaskError, "operator authorization"):
            self.call("approve", {"id": "fairness", "expected": first["head"], "reason": "Native user text is insufficient."})
        second = self.call("revise", {"id": "fairness", "expected": first["head"], "body": "Policy B"})
        third = self.call("revise", {"id": "fairness", "expected": second["head"], "body": "Policy A"})
        with self.assertRaisesRegex(TaskError, "version conflict"):
            self.approve(first)
        with self.assertRaisesRegex(TaskError, "pending principle version unavailable"):
            self.call("approve", {"id": "fairness", "expected": third["head"], "version": first["version"],
                                  "reason": "The displayed text returned but its revision changed."}, operator=True)
        live = self.approve(third)
        self.assertGreater(live["version"], third["version"])
        revised = self.call("revise", {"id": "fairness", "expected": live["head"], "changes": {"body": "Rejected alternative"}})
        self.assertEqual(self.call("effective")["pins"], [["fairness", live["version"]]])
        rejected = self.call("reject", {"id": "fairness", "expected": revised["head"], "version": revised["version"],
                                        "reason": "The supporting evidence does not justify this change."}, operator=True)
        self.assertEqual((rejected["state"], rejected["current"], rejected["pending"]), ("rejected", live["version"], None))
        self.assertEqual(self.call("effective")["pins"], [["fairness", live["version"]]])
        with self.assertRaisesRegex(TaskError, "version conflict"):
            self.change_state(live, "paused")

    def test_cross_project_stage_lifecycle_cohort_and_explicit_completion(self):
        fields = {"scope": "stage", "projects": [self.projects["alpha"], "beta"], "level": "HARD",
                  "stage": {"start_condition": "Both project leads sign the cohort plan.",
                            "completion_condition": "The cross-project replication is accepted.",
                            "exit_condition": "Either lead withdraws authorization."},
                  "cohort": {"roles": ["main"], "task_kinds": ["experiment"]}, "starts_at": 110, "expires_at": 130}
        with patch("research_principles.wall", return_value=100) as clock:
            with self.assertRaisesRegex(TaskError, "governance"):
                self.propose("joint", **fields)
            self.grant("alpha", "beta")
            scheduled = self.approve(self.propose("joint", **fields))
            self.assertEqual(scheduled["state"], "scheduled")
            self.assertEqual(self.call("effective")["principles"], [])
            with self.assertRaisesRegex(TaskError, "start conditions"):
                self.call("start_stage", {"id": "joint", "expected": scheduled["head"], "reason": "Opening early."}, operator=True)
            clock.return_value = 110
            self.assertEqual(self.call("effective")["principles"], [])
            active = self.call("start_stage", {"id": "joint", "expected": scheduled["head"],
                                               "reason": "Both leads signed and the start window opened."}, operator=True)
            self.assertEqual(self.call("effective", actor="beta")["pins"], [["joint", active["version"]]])
            self.assertEqual(self.call("effective")["principles"][0]["task_kinds"], ["experiment"])
            self.assertEqual(self.call("effective")["recheck_at"], 130)
            self.assertEqual(self.call("effective", {"task_kind": "analysis"})["principles"], [])
            self.assertEqual(self.call("effective", actor="child")["principles"], [])
            self.assertEqual(self.call("effective", actor="gamma")["principles"], [])
            impact = self.call("impact", {"id": "joint", "version": active["version"]}, operator=True)
            self.assertEqual(set(impact["projects"]), {self.projects["alpha"], self.projects["beta"]})
            self.assertEqual({row["session"] for row in impact["sessions"]}, {"alpha-main", "alpha-other", "beta-main"})
            self.grant("alpha", "beta", revoke=True)
            self.assertEqual(self.call("effective", actor="beta")["principles"], [])
            self.assertEqual(self.call("effective")["pins"], [["joint", active["version"]]])
            done = self.call("complete_stage", {"id": "joint", "expected": active["head"],
                                                "reason": "The accepted replication receipt was checked."}, operator=True)
            self.assertEqual(done["state"], "completed")
            self.assertEqual(self.call("effective")["principles"], [])
            with self.assertRaisesRegex(TaskError, "closed or expired"):
                self.call("rollback", {"id": "joint", "expected": done["head"], "version": active["version"],
                                       "reason": "Attempting historical restore."})
            self.assertEqual(self.call("get", {"id": "joint", "version": done["version"]})["audit"]["detail"]["condition"],
                             "completion_condition")

    def test_future_and_expired_policies_across_reads_and_resume(self):
        with patch("research_principles.wall", return_value=100) as clock:
            live = self.approve(self.propose("window", level="HARD", starts_at=105, expires_at=115))
            before = self.call("effective")
            self.assertEqual((before["principles"], before["recheck_at"]), ([], 105))
            clock.return_value = 105
            during = self.call("effective")
            self.assertEqual((during["pins"], during["recheck_at"]), ([["window", live["version"]]], 115))
            self.assertNotEqual(during["digest"], before["digest"])
            paused = self.change_state(live, "paused")
            clock.return_value = 115
            after = self.call("effective")
            self.assertEqual((after["principles"], after["recheck_at"]), ([], None))
            self.assertEqual(self.call("list", {"state": "expired"})["principles"][0]["version"], paused["version"])
            with self.assertRaisesRegex(TaskError, "closed or expired"):
                self.change_state(paused, "active")
            with self.assertRaisesRegex(TaskError, "closed or expired"):
                self.call("rollback", {"id": "window", "expected": paused["head"], "version": live["version"],
                                       "reason": "Trying a historical window."})
            self.assertEqual(self.call("effective")["digest"], after["digest"])

    def test_declared_typed_conflicts_precedence_and_disjoint_task_cohorts(self):
        hard = self.approve(self.propose("global-holdout", scope="global", level="HARD",
                                         effect={"key": "data.holdout", "value": False}))
        self.approve(self.propose("local-holdout", priority=100, effect={"key": "data.holdout", "value": 0}))
        result = self.call("effective")
        self.assertEqual(principle_ids(result), {"global-holdout"})
        self.assertFalse(result["blocked"])
        self.assertEqual(result["conflicts"][0]["winner"], ["global-holdout", hard["version"]])
        self.assertEqual([type(value) for value in result["conflicts"][0]["values"]], [bool, int])
        incompatible = self.approve(self.propose("narrow-hard", scope="session", level="HARD",
                                                  effect={"key": "data.holdout", "value": True}))
        blocked = self.call("conflicts", actor="child")
        self.assertTrue(blocked["blocked"])
        self.assertEqual([item["key"] for item in blocked["conflicts"] if item["blocked"]], ["data.holdout"])
        self.assertFalse(self.call("effective", actor="other")["blocked"])
        self.change_state(incompatible, "paused")
        self.approve(self.propose("explicit-hard", scope="session", level="HARD", conflicts=["global-holdout"]))
        conflicts = self.call("conflicts")["conflicts"]
        self.assertEqual([item["type"] for item in conflicts if item["blocked"]], ["explicit"])
        for name, kind, value in (("train-only", "experiment", "train"), ("analysis-only", "analysis", "analyze")):
            self.approve(self.propose(name, level="HARD", cohort={"task_kinds": [kind]}, effect={"key": "task.run", "value": value}))
        other = self.call("effective", actor="other")
        self.assertFalse(other["blocked"])
        self.assertEqual(principle_ids(other), {"global-holdout", "train-only", "analysis-only"})
        self.assertEqual(principle_ids(self.call("effective", {"task_kind": "experiment"}, actor="other")),
                         {"global-holdout", "train-only"})
        self.assertEqual(other["digest"], self.call("effective", actor="other")["digest"])

    def test_exceptions_are_explicit_scoped_timed_and_bound_to_exact_policy_versions(self):
        with patch("research_principles.wall", return_value=100) as clock:
            base = self.approve(self.propose("repeat", allow_exceptions=True))
            hard = self.approve(self.propose("signoff", level="HARD", dependencies=[["repeat", base["version"]]]))
            requested = {"id": "repeat", "expected": base["head"], "scope": "session", "session": "alpha-main",
                         "expires_at": 120, "reason": "A formally matched independent replication substitutes for this repeat."}
            with self.assertRaisesRegex(TaskError, "operator authorization"):
                self.call("exception", requested)
            with self.assertRaisesRegex(TaskError, "only an effective DEFAULT"):
                self.call("exception", dict(requested, id="signoff", expected=hard["head"]), operator=True)
            grant = self.call("exception", requested, operator=True)
            waived = self.call("effective")
            self.assertEqual([row["exception"] for row in waived["exceptions"]], [grant["exception"]])
            self.assertEqual(waived["recheck_at"], 120)
            self.assertTrue(waived["blocked"])
            self.assertEqual(waived["conflicts"][0]["required"], ["repeat", base["version"]])
            self.assertEqual(self.call("get", {"id": "repeat", "version": base["version"]}, actor="other")["exceptions"], [])
            self.assertEqual(principle_ids(self.call("effective", actor="child")), {"repeat", "signoff"})
            clock.return_value = 120
            self.assertFalse(self.call("effective")["blocked"])
            temporary_grant = self.call("exception", dict(requested, expires_at=135), operator=True)
            revoked = self.call("exception", {"id": "repeat", "expected": base["head"], "action": "revoke",
                                               "exception": temporary_grant["exception"], "reason": "The alternative no longer applies."},
                                operator=True)
            self.assertEqual(revoked["state"], "revoked")
            self.assertFalse(self.call("effective")["blocked"])
            new_grant = self.call("exception", dict(requested, expires_at=140), operator=True)
            paused = self.change_state(base, "paused")
            resumed = self.change_state(paused, "active")
            resumed_state = self.call("effective")
            self.assertEqual(resumed_state["pins"], [["repeat", resumed["version"]]])
            self.assertEqual(resumed_state["exceptions"], [])
            self.assertTrue(resumed_state["blocked"])
            with self.assertRaisesRegex(TaskError, "exception unavailable"):
                self.call("exception", {"id": "repeat", "expected": resumed["head"], "action": "revoke",
                                        "exception": new_grant["exception"], "reason": "The grant references an old policy."}, operator=True)

    def test_rollback_writes_fresh_version_and_scope_withdrawal_redacts_audit(self):
        first = self.approve(self.propose("scope-move", scope="global", body="Shared policy version one."))
        change = self.call("revise", {"id": "scope-move", "expected": first["head"],
                                     "changes": {"scope": "project", "body": "Local policy version two."}})
        self.assertEqual(self.call("effective", actor="gamma")["pins"], [["scope-move", first["version"]]])
        second = self.approve(change)
        self.assertEqual(self.call("effective", actor="gamma")["principles"], [])
        audit = self.call("changes", {"id": "scope-move", "after": first["event"]}, actor="gamma")["changes"]
        self.assertEqual([(entry["action"], entry["version"]) for entry in audit], [("withdrawn", first["version"])])
        self.assertNotIn("detail", audit[0])
        suggestions = self.call("history", {"id": "scope-move"}, actor="gamma")["versions"]
        self.assertEqual([entry["version"] for entry in suggestions], [first["version"]])
        diff = self.call("diff", {"id": "scope-move", "from": first["version"], "to": second["version"]})["changes"]
        self.assertEqual(diff["scope"], {"from": "global", "to": "project"})
        self.assertIn("+Local policy version two.", diff["body"]["patch"])
        restore = self.call("rollback", {"id": "scope-move", "expected": second["head"], "version": first["version"],
                                        "reason": "The baseline scope should be restored after operator review."})
        self.assertEqual(restore["current"], second["version"])
        self.assertEqual(self.call("effective", actor="gamma")["principles"], [])
        restored = self.approve(restore)
        self.assertGreater(restored["version"], second["version"])
        self.assertEqual(self.call("effective", actor="gamma")["pins"], [["scope-move", restored["version"]]])
        self.assertEqual(self.call("get", {"id": "scope-move", "version": first["version"]})["body"],
                         "Shared policy version one.")

    def test_archived_proposals_stay_private_and_batch_uses_one_transaction(self):
        private = self.propose("private-draft", scope="global", level="HARD")
        archived = self.change_state(private, "archived")
        self.assertFalse(archived["released"])
        self.assertEqual(principle_ids(self.call("list", actor="gamma")), set())
        self.assertEqual(self.call("changes", {"id": private["id"]}, actor="gamma")["changes"], [])
        with self.assertRaisesRegex(TaskError, "principle version unavailable"):
            self.call("get", {"id": private["id"], "version": archived["version"]}, actor="gamma")
        with self.assertRaisesRegex(TaskError, "approved revision"):
            self.propose("missing-approved-dependency", dependencies=[[private["id"], archived["version"]]])
        first, second = self.propose("batch-a"), self.propose("batch-b")
        def approval(row, expected):
            return {"domain": "rpg", "operation": "approve", "data": {"id": row["id"], "expected": expected,
                                                                   "version": row["version"], "reason": "Batch operator review."}}
        operations = [approval(first, first["head"]), approval(second, 0)]
        with self.assertRaisesRegex(TaskError, "version conflict"):
            self.call("batch", {"operations": operations}, operator=True, domain="common")
        self.assertEqual(self.call("effective")["principles"], [])
        result = self.call("batch", {"operations": [approval(first, first["head"]), approval(second, second["head"])]},
                           operator=True, domain="common")
        self.assertEqual(len(result["results"]), 2)
        self.assertEqual(principle_ids(self.call("effective")), {"batch-a", "batch-b"})

    def test_copy_requires_review_and_delete_preserves_frozen_history(self):
        original = self.approve(self.propose("original-rule", body="Independent confirmation is required."))
        copied = self.call("copy", {"id": "alternative-rule", "expected": 0,
                                    "source": ["original-rule", original["version"]],
                                    "changes": {"title": "Alternative rule"}})
        self.assertEqual(copied["state"], "proposed")
        self.assertEqual(principle_ids(self.call("effective")), {"original-rule"})
        deleted = self.change_state(original, "deleted")
        self.assertEqual(self.call("effective")["principles"], [])
        self.assertEqual(self.call("get", {"id": "original-rule", "version": original["version"]})["body"],
                         "Independent confirmation is required.")
        with self.assertRaisesRegex(TaskError, "closed or expired"):
            self.call("rollback", {"id": "original-rule", "expected": deleted["head"], "version": original["version"],
                                   "reason": "An old version cannot bring back a deleted ID."})
        self.approve(copied)
        self.assertEqual(principle_ids(self.call("effective")), {"alternative-rule"})


if __name__ == "__main__":
    unittest.main()
