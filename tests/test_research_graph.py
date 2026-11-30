"""Integrated knowledge graph contracts against the assets and network ledgers."""

from pathlib import Path
import sys
from tempfile import TemporaryDirectory
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "assets/agent/research-ultra"))
from research_assets import Assets
from research_network import Network
from run import sha256
from task_protocol import Store, TaskError, attest
from tasks import external


class GraphContracts(unittest.TestCase):
    def setUp(self):
        work = TemporaryDirectory(prefix="ru-rkg-contract-")
        self.addCleanup(work.cleanup)
        self.root = Path(work.name).resolve()
        self.assets = self.root / "assets.sqlite"
        self.network = self.root / "network.sqlite"
        for name in ("alpha", "beta", "outside"):
            path = self.root / name
            path.mkdir()
            with Network(self.network, path, create=True) as network:
                network.enroll(name)
        with Assets(self.assets, self.network, self.root / "alpha", operator=True, create=True):
            pass
        self.grant("alpha", "beta", "knowledge", "knowledge_contribute", "knowledge_review")
        self.operation = 0

    def grant(self, left, right, *scopes):
        with Network(self.network) as network:
            network.grant(left, right, set(scopes))

    @staticmethod
    def origin(session, *, root=None):
        identity = {"session": session, "root": root or session, "native": "Reviewer" if root else "Main",
                    "role": "research-collaborator" if root else "main", "depth": 1 if root else 0}
        if root:
            identity["parent"] = "Main"
        return identity

    def call(self, op, *, project="alpha", origin=None, operator=True, lane="rkg", **data):
        self.operation += 1
        with Assets(self.assets, self.network, self.root / project, origin=origin, operator=operator) as store:
            return store.execute(lane, op, data, key=f"graph-test-{self.operation}")

    def node(self, asset, *, project="alpha", **data):
        return self.call("create", project=project, id=asset, **({"kind": "idea", "title": asset} | data))

    def relation(self, asset, source, target, **data):
        return self.call("edge", action="create", id=asset, source=source, target=target,
                         **({"kind": "derived_from", "reason": "Directly sourced from the original."} | data))

    @staticmethod
    def pair(result):
        return [result["id"], result["version"]]

    @staticmethod
    def ids(rows):
        return [row["id"] for row in rows]

    def typed_evidence(self, *, name="observed", audience=(), reviewed=True):
        path = self.root / "alpha"
        report = path / f"{name}-review.txt"
        report.write_text("The recorded observation agrees with its specified control.\n", encoding="utf-8")
        if reviewed:
            with Store(path, create=True) as source:
                source.knowledge_path = source.network_path = None
                source.submit({"schema": 1, "limits": {"cpu": 1, "ram_mib": 64}, "tasks": [{"id": name}]})
                source.approve([name])
                self.assertEqual(external(source, name, reference=f"fixture-{name}"), "external")
                self.assertEqual(external(source, name), "succeeded")
                attest(source, name, "acceptance", report.name)
                witness = source.gates()[(name, "acceptance")]["revision"]
            record = {"kind": "review", "id": name, "version": 1, "review": witness}
        else:
            record = {"kind": "local", "path": report.name, "sha256": sha256(report), "lines": [1, 1]}
        return self.call("append", lane="evidence", expected=0, source=record, audience=list(audience))

    def test_revision_rollback_and_reactivation_preserve_identity(self):
        initial = self.node("model", kind="hypothesis", title="A bounded claim", body="Original proposition",
                            fields={"falsifiability": "A positive divergence rejects it"}, category=["candidate"], importance=42)
        self.assertEqual((initial["id"], initial["version"], initial["origin_session"], initial["status"]), ("model", 1, "", "draft"))
        self.assertEqual(initial["fields"]["falsifiability"], "A positive divergence rejects it")
        self.assertEqual(initial["importance"], 42)
        with self.assertRaisesRegex(TaskError, "unknown field"):
            self.call("revise", id="model", expected=1, fields={"optimizer": "unknown typed field"})
        revised = self.call("revise", id="model", expected=1, body="Qualified conditions", reason="Clarified wording")
        self.assertEqual(revised["version"], 2)
        with self.assertRaisesRegex(TaskError, "stale"):
            self.call("state", id="model", expected=1, status="archived", reason="Stale write")
        with self.assertRaisesRegex(TaskError, "unknown lifecycle"):
            self.call("state", id="model", expected=2, status="implemented", reason="Not a hypothesis state")
        restored = self.call("rollback", id="model", expected=2, version=1)
        self.assertEqual((restored["id"], restored["version"], restored["body"]), ("model", 3, initial["body"]))
        first = self.call("history", id="model", limit=2)
        self.assertEqual([row["version"] for row in first["versions"]], [3, 2])
        second = self.call("history", id="model", limit=2, cursor=first["next_cursor"])
        self.assertEqual([row["version"] for row in second["versions"]], [1])
        self.assertIsNone(second["next_cursor"])
        self.call("state", id="model", expected=3, status="deleted", reason="Retract test record")
        self.assertEqual(self.call("search", id="model")["records"], [])
        self.assertEqual(self.call("get", id="model", version=1)["body"], initial["body"])
        self.assertEqual(self.call("state", id="model", expected=4, status="reactivated", reason="Revisit the claim")["version"], 5)
        self.assertEqual(self.call("search", id="model")["records"][0]["id"], "model")

    def test_unicode_search_projection_filter_and_cursor(self):
        self.node("han", kind="mathematics", title="低秩矩阵分解", body="A proof for analytic controls.", tags=["LOW-RANK"],
                  domains=["线性代数"], category=["derivation"], importance=70)
        self.node("bangla", title="বাংলা গবেষণা", body="গবেষণা পদ্ধতি with ÉTAPE", importance=20)
        self.node("short", title="BN baseline", summary="LoW-RaNk control", importance=30)
        self.node("secret", title="বাংলা private claim", body="rank source", visibility="private")
        self.node("published", title="বাংলা research note", visibility="shared", audience=["beta"])
        self.assertEqual(self.ids(self.call("search", query="矩阵分")["records"]), ["han"])
        self.assertEqual(self.ids(self.call("search", query="矩阵", tag="low-rank", domain="线性代数")["records"]), ["han"])
        self.assertEqual(self.ids(self.call("search", query="গবেষণা étape")["records"]), ["bangla"])
        self.assertEqual(self.ids(self.call("search", query="bn")["records"]), ["short"])
        self.assertEqual(self.ids(self.call("search", project="beta", query="বাংলা")["records"]), ["published"])
        self.assertEqual(self.call("search", query='" OR * --')["records"], [])
        order = {"sort": "importance", "limit": 2}
        first = self.call("search", **order)
        self.assertEqual(self.ids(first["records"]), ["han", "short"])
        self.assertNotIn("body", first["records"][0])
        second = self.call("search", **order, cursor=first["next_cursor"])
        self.assertEqual(second["records"][0]["id"], "bangla")
        self.assertFalse(set(self.ids(first["records"])) & set(self.ids(second["records"])))
        with self.assertRaisesRegex(TaskError, "invalid cursor"):
            self.call("search", sort="title", cursor=first["next_cursor"])

    def test_audience_withdrawal_blocks_all_historical_egress(self):
        shared = self.node("shared", title="original", visibility="shared", audience=["beta"])
        self.assertEqual(self.call("get", project="beta", id="shared")["version"], 1)
        with self.assertRaisesRegex(TaskError, "unavailable"):
            self.call("get", project="outside", id="shared")
        self.call("revise", id="shared", expected=1, visibility="private", body="private interval")
        with self.assertRaisesRegex(TaskError, "unavailable"):
            self.call("history", project="beta", id="shared")
        self.call("revise", id="shared", expected=2, visibility="shared", audience=["beta"], body="release again")
        self.assertEqual([row["version"] for row in self.call("history", project="beta", id="shared")["versions"]], [3])
        with self.assertRaisesRegex(TaskError, "unavailable"):
            self.call("get", project="beta", id="shared", version=1)
        with self.assertRaisesRegex(TaskError, "unavailable"):
            self.call("graph", project="beta", id="shared", at=shared["updated_at"])
        self.grant("alpha", "beta")
        self.grant("alpha", "beta", "knowledge")
        with self.assertRaisesRegex(TaskError, "unavailable"):
            self.call("get", project="beta", id="shared")
        self.call("revise", id="shared", expected=3, visibility="shared", audience=["beta"])
        self.assertEqual([row["version"] for row in self.call("history", project="beta", id="shared")["versions"]], [4])
        rolled = self.call("rollback", id="shared", expected=4, version=2)
        self.assertEqual(rolled["visibility"], "private")
        self.assertEqual(self.call("search", project="beta", id="shared")["records"], [])

    def test_visible_diamond_hidden_chain_and_edge_history(self):
        for asset, visibility in (("child", "global"), ("hidden", "private"), ("parent", "global")):
            self.node(asset, visibility=visibility)
        first = self.relation("via-hidden", "child", "hidden", visibility="global")
        self.relation("hidden-parent", "hidden", "parent", visibility="global")
        graph = self.call("graph", project="beta", id="child", mode="ancestors", depth=2)
        self.assertEqual(self.ids(graph["nodes"]), ["child"])
        self.assertEqual(graph["edges"], [])
        for op, payload in (("edge", {"action": "get"}), ("history", {"edge": True})):
            with self.subTest(op=op), self.assertRaisesRegex(TaskError, "unavailable"):
                self.call(op, project="beta", id=first["id"], **payload)
        self.call("revise", id="hidden", expected=1, visibility="global")
        self.assertEqual(self.call("edges", project="beta", id="child")["edges"], [])
        for asset in ("arm-a", "arm-b"):
            self.node(asset, visibility="global")
        visible = []
        for arm in ("arm-a", "arm-b"):
            visible.append(self.relation(f"child-{arm}", "child", arm, visibility="global")["id"])
            visible.append(self.relation(f"parent-{arm}", arm, "parent", visibility="global")["id"])
        graph = self.call("graph", project="beta", id="child", mode="ancestors", depth=2)
        self.assertEqual([(item["id"], item["distance"]) for item in graph["nodes"]],
                         [("child", 0), ("arm-a", 1), ("arm-b", 1), ("parent", 2)])
        self.assertEqual(set(self.ids(graph["edges"])), set(visible))
        inverted = self.call("graph", project="beta", id="parent", mode="descendants", depth=2)
        self.assertEqual(self.ids(inverted["nodes"]), ["parent", "arm-a", "arm-b", "child"])
        with self.assertRaisesRegex(TaskError, "lineage cycle"):
            self.relation("forbidden", "parent", "child")
        self.relation("nonlineage-a", "parent", "child", kind="complements")
        self.relation("nonlineage-b", "child", "parent", kind="conflicts_with")
        event = self.call("edge", action="revise", id="child-arm-a", expected=1, reason="Better definition")
        self.assertEqual(self.call("edge", action="get", id=event["id"], version=1)["reason"], "Directly sourced from the original.")
        self.call("edge", action="delete", id=event["id"], expected=2, reason="Remove current relation")
        historical = self.call("graph", project="beta", id="child", mode="ancestors", depth=2, at=event["updated_at"])
        self.assertNotIn(event["id"], self.ids(historical["edges"]))
        prior = self.call("graph", id="child", mode="ancestors", depth=2, at=event["updated_at"])
        self.assertIn(event["id"], self.ids(prior["edges"]))
        restored = self.call("edge", action="rollback", id=event["id"], expected=3, version=1)
        self.assertEqual((restored["id"], restored["version"]), (event["id"], 4))
        self.assertEqual([row["version"] for row in self.call("history", id=restored["id"], edge=True)["versions"]], [4, 3, 2, 1])
        self.call("revise", id="arm-b", expected=1, visibility="private")
        latest = self.call("graph", project="beta", id="child", mode="ancestors", depth=2)
        self.assertEqual(self.ids(latest["nodes"]), ["child", "arm-a", "parent"])
        self.assertEqual(set(self.ids(latest["edges"])), {"child-arm-a", "parent-arm-a"})
        with self.assertRaisesRegex(TaskError, "unavailable"):
            self.call("edge", action="get", project="beta", id="parent-arm-b", version=1)

    def test_cross_project_append_is_separate_and_scopes_are_live(self):
        self.node("claim", visibility="shared", audience=["beta"])
        with self.assertRaisesRegex(TaskError, "unavailable"):
            self.call("revise", project="beta", id="claim", expected=1, body="attempted overwrite")
        with self.assertRaisesRegex(TaskError, "unavailable"):
            self.call("contribute", project="outside", id="claim", expected=1, kind="comment", body="no read access")
        note = self.call("contribute", project="beta", id="claim", expected=1, kind="counterexample", body="A distinct boundary case")
        own = self.call("get", id="claim")
        self.assertEqual((own["version"], own["body"], self.ids(own["contributions"])), (1, "", [note["id"]]))
        self.assertEqual(self.call("get", project="beta", id="claim")["contributions"][0]["project"], "beta")
        for viewer in ("alpha", "beta"):
            self.assertEqual(self.ids(self.call("search", project=viewer, cross_project_contributions=True)["records"]), ["claim"])
        self.node("countercase", project="beta", visibility="global")
        edge = self.relation("counterpoints", "countercase", "claim", kind="contradicts", project="beta", visibility="global")
        self.assertIn(edge["id"], self.ids(self.call("edges", id="claim")["edges"]))
        self.grant("alpha", "beta", "knowledge")
        with self.assertRaisesRegex(TaskError, "contribution scope"):
            self.call("contribute", project="beta", id="claim", expected=1, kind="comment", body="lost contribution permission")
        self.assertEqual(self.call("get", id="claim")["contributions"], [])
        self.assertEqual(self.call("search", cross_project_contributions=True)["records"], [])
        self.grant("alpha", "beta", "knowledge", "knowledge_contribute")
        self.assertEqual(self.call("get", id="claim")["contributions"], [])
        self.grant("alpha", "beta")
        self.assertEqual(self.call("edges", id="claim")["edges"], [])

    def test_scientific_review_requires_live_approved_exact_evidence(self):
        local = self.typed_evidence(name="file", reviewed=False)
        accepted = self.typed_evidence(audience=["beta"])
        author = self.origin("research-root")
        same_team = self.origin("research-peer", root="research-root")
        self.call("create", origin=author, operator=False, id="reviewable", kind="experiment_result", title="Observed claim",
                  visibility="shared", audience=["beta"], evidence=[self.pair(accepted)])
        self.node("local-only", evidence=[self.pair(local)])
        decision = {"decision": "approve", "reason": "Checked the original record."}
        with self.assertRaisesRegex(TaskError, "operator"):
            self.call("review", id="reviewable", expected=1, origin=self.origin("reviewer"), operator=False, **decision)
        with self.assertRaisesRegex(TaskError, "independent"):
            self.call("review", id="reviewable", expected=1, origin=same_team, **decision)
        with self.assertRaisesRegex(TaskError, "approved scientific evidence"):
            self.call("review", id="local-only", expected=1, origin=self.origin("reviewer"), **decision)
        with self.assertRaisesRegex(TaskError, "requires an independent review"):
            self.call("state", id="reviewable", expected=1, status="verified", reason="Cannot self-assert")
        with self.assertRaisesRegex(TaskError, "independent"):
            self.call("review", id="reviewable", expected=1, **decision)
        reviewed = self.call("review", id="reviewable", expected=1, project="beta", **decision)
        self.assertEqual((reviewed["version"], reviewed["validation"], reviewed["review_state"]), (1, "verified", "approved"))
        self.assertEqual(self.ids(self.call("search", status="verified", evidence_kind="review")["records"]), ["reviewable"])
        self.assertEqual(self.call("graph", id="reviewable", at=reviewed["updated_at"])["nodes"][0]["validation"], "unverified")
        current = self.call("revise", id="reviewable", expected=1, summary="New qualification")
        self.assertEqual((current["version"], current["validation"]), (2, "unverified"))
        self.assertEqual(self.call("get", id="reviewable", version=1)["validation"], "verified")
        with self.assertRaisesRegex(TaskError, "stale"):
            self.call("review", id="reviewable", expected=1, project="beta", **decision)
        self.call("review", id="reviewable", expected=2, project="beta", **decision)
        with Store(self.root / "alpha") as source:
            attest(source, "observed", "acceptance", None)
        changed = self.call("get", id="reviewable")
        self.assertEqual((changed["validation"], changed["review_state"], changed["evidence"][0]["status"]),
                         ("unavailable", "approved", "stale"))
        self.assertEqual(self.call("search", status="verified")["records"], [])

    def test_duplicate_evidence_cannot_verify_replication(self):
        evidence = self.typed_evidence()
        ref = self.pair(evidence)
        self.node("first", title="Controlled acquisition", evidence=[ref])
        self.node("copy", title="An unrelated title", evidence=[ref])
        referee = self.origin("referee")
        by_source = self.call("duplicates", id="first")["records"]
        self.assertEqual(self.ids(by_source), ["copy"])
        self.assertIn("same_evidence_acquisition", by_source[0]["signals"])
        with self.assertRaisesRegex(TaskError, "one revision per evidence"):
            self.node("duplicate-pins", evidence=[ref, {"id": ref[0], "version": ref[1], "stance": "context"}])
        edge = self.relation("copied-evidence", "copy", "first", kind="reproduces", evidence=[ref])
        with self.assertRaisesRegex(TaskError, "approved scientific evidence"):
            self.call("review", id=edge["id"], edge=True, expected=1, origin=referee, decision="approve", reason="Same source")
        self.assertEqual(self.call("edge", id=edge["id"], action="get")["validation"], "unverified")

    def test_relation_review_follows_pinned_endpoint_revisions(self):
        ref = self.pair(self.typed_evidence())
        self.node("experiment", kind="experiment_result", evidence=[ref])
        self.node("proposition", kind="hypothesis")
        self.relation("supports-proposition", "experiment", "proposition", kind="supports", evidence=[ref])
        decision = {"id": "supports-proposition", "expected": 1, "edge": True, "decision": "approve",
                    "reason": "The report addresses the original proposition.", "origin": self.origin("relation-referee")}
        reviewed = self.call("review", **decision)
        self.assertEqual(reviewed["validation"], "verified")
        observed_at = reviewed["reviews"][0]["at"]
        self.call("revise", id="proposition", expected=1, body="A materially different proposition.")
        current = self.call("edge", id=reviewed["id"], action="get")
        self.assertEqual((current["target_version"], current["validation"]), (1, "unavailable"))
        self.assertEqual(self.call("edges", id="proposition", status="verified")["edges"], [])
        self.assertEqual(self.call("edges", id="proposition", status="verified", at=observed_at)["edges"][0]["target_version"], 1)
        with self.assertRaisesRegex(TaskError, "current endpoint revisions"):
            self.call("review", **(decision | {"origin": self.origin("second-referee")}))
        revised = self.call("edge", id=current["id"], action="revise", expected=1, target_version=2)
        self.assertEqual((revised["version"], revised["target_version"], revised["validation"]), (2, 2, "unverified"))

    def test_merge_split_and_taxonomy_retain_exact_provenance(self):
        self.call("category", lane="common", domain="rkg", id="optimization", expected=0, label="Optimization")
        self.call("category", lane="common", domain="rkg", id="adaptive", expected=0, label="Adaptive methods", parent="optimization")
        self.call("category", lane="common", domain="rkg", id="old-label", expected=0, label="Older label")
        self.call("category", lane="common", domain="rkg", id="old-label", expected=1, redirect="adaptive")
        evidence = self.typed_evidence(name="source", reviewed=False)
        base = self.node("method", category=["old-label"], visibility="global", evidence=[self.pair(evidence)])
        original = self.node("archived-mechanism", kind="learning_mechanism", body="Old source notes")
        self.assertEqual(self.ids(self.call("search", category="Optimization")["records"]), ["method"])
        self.assertEqual(self.ids(self.call("search", category="Adaptive methods")["records"]), ["method"])
        merged = self.call("merge", id="method", expected=1, sources=[{"id": original["id"], "expected": 1}],
                           reason="Consolidated related observations", summary="A combined account")
        self.assertEqual((merged["record"]["id"], merged["record"]["version"], self.ids(merged["record"]["evidence"])),
                         (base["id"], 2, [evidence["id"]]))
        self.assertEqual((merged["sources"][0]["id"], merged["sources"][0]["status"]), (original["id"], "superseded"))
        self.assertEqual(merged["edges"][0]["target_version"], 1)
        self.assertEqual(self.call("get", id=original["id"], version=1)["body"], "Old source notes")
        self.assertEqual(self.call("graph", project="beta", id="method", mode="ancestors", depth=1)["edges"], [])
        split = self.call("split", id="method", expected=2, reason="Separate scope from method", parts=[
            {"id": "mechanism-slice", "title": "Mechanism", "category": ["adaptive"]},
            {"id": "scope-slice", "title": "Scope", "visibility": "private"},
        ])
        self.assertEqual((split["record"]["id"], split["record"]["version"]), ("method", 3))
        self.assertEqual(self.ids(split["parts"]), ["mechanism-slice", "scope-slice"])
        self.assertEqual([edge["target_version"] for edge in split["edges"]], [2, 2])
        self.assertEqual(self.ids(self.call("graph", project="beta", id="method", mode="descendants", depth=1)["nodes"]),
                         ["method", "mechanism-slice"])
        self.assertEqual(self.call("get", id="method", version=2)["category"], ["old-label"])

    def test_combination_discovery_preserves_conflicts_and_proposal_status(self):
        traits = {"domains": ["Optimization"], "tags": ["stability"]}
        self.node("original", kind="learning_mechanism", fields={"function": "curvature damping"}, **traits)
        self.node("retained", kind="failure_experience", fields={"retained_mechanisms": "noise estimation"}, **traits)
        self.node("same", kind="learning_mechanism", fields={"function": "curvature damping"}, **traits)
        candidates = self.call("overview")["suggestions"]
        found = next(item for item in candidates if {item["source"], item["target"]} == {"original", "retained"})
        self.assertEqual((found["status"], found["validation"]), ("proposed", "unverified"))
        self.assertNotIn("id", found)
        self.assertFalse(any({pair["source"], pair["target"]} == {"original", "same"} for pair in candidates))
        self.relation("complement", "original", "retained", kind="complements")
        self.relation("known-conflict", "retained", "original", kind="conflicts_with")
        existing = next(item for item in self.call("overview")["suggestions"] if item.get("id") == "complement")
        self.assertEqual(self.ids(existing["conflicts"]), ["known-conflict"])
        self.assertEqual(existing["validation"], "unverified")


if __name__ == "__main__":
    unittest.main()
