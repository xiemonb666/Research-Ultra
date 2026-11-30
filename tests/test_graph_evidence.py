"""Contract checks for typed evidence, custody, and independent acquisition."""

from argparse import Namespace
from pathlib import Path
import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "assets/agent/research-ultra"))
from research_assets import Assets
from research_graph_evidence import (
    WRITES, dispatch, evidence_authored_by, evidence_visible_to, independent_replication, same_acquisition,
)
from research_network import Network
from research_project import Project
from run import execute, sha256, verify_receipt
from scientific_discovery import AXES, Discovery
from task_protocol import Store, TaskError, attest, fingerprint
from tasks import external


class EvidenceContract(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory(prefix="ru-graph-evidence-")
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name).resolve()
        self.assets = self.root / "assets.sqlite"
        self.network = self.root / "network.sqlite"
        self.projects = {name: self.root / name for name in ("owner", "peer", "other")}
        for name, path in self.projects.items():
            path.mkdir()
            with Network(self.network, path, create=True) as network:
                network.enroll(name)
        with Assets(self.assets, self.network, self.projects["owner"], operator=True, create=True):
            pass
        self.grant("owner", "peer", {"knowledge", "knowledge_contribute", "knowledge_review"})
        workstation = patch("workstation_queue.root_path", return_value=self.root / "workstation")
        workstation.start()
        self.addCleanup(workstation.stop)

    @staticmethod
    def origin(project, session="lead"):
        name = f"{project}-{session}"
        return {"session": name, "root": name, "native": "Main", "role": "main", "depth": 0}

    def grant(self, a, b, scopes):
        with Network(self.network) as network:
            network.grant(a, b, scopes)

    def caller(self, project, session="lead"):
        return Assets(self.assets, self.network, self.projects[project], origin=self.origin(project, session))

    def op(self, project, op, *, session="lead", **data):
        with self.caller(project, session) as store, store.transaction(write=op in WRITES, lock_grants=op in WRITES):
            return dispatch(store, op, data)

    def publish(self, project, source, *, audience=()):
        return self.op(project, "append", source=source, expected=0, audience=list(audience))

    @staticmethod
    def pin(result):
        return {key: result[key] for key in ("id", "version")}

    @staticmethod
    def pair(result):
        return [result["id"], result["version"]]

    def local(self, project, name, contents, *, lines=(1, 1)):
        path = self.projects[project] / name
        path.write_bytes(contents)
        return {"kind": "local", "path": name, "sha256": sha256(path), "lines": list(lines)}

    def archive(self, project, *, seed, name="original", observation="result", input_owner=None):
        checkout = self.projects[project]
        if not (checkout / ".git").exists():
            def git(*args, stdin=None):
                return subprocess.run(["git", "-C", str(checkout), *args], input=stdin,
                                      capture_output=True, check=True, timeout=5).stdout.decode().strip()

            git("init", "-q")
            (checkout / "frozen.txt").write_bytes(f"fixture input from {input_owner or project}\n".encode("ascii"))
            (checkout / ".git" / "info" / "exclude").write_text("archives/\n.ru-tasks/\n", encoding="utf-8")
            blob = git("hash-object", "-w", "--", "frozen.txt")
            tree = git("mktree", stdin=f"100644 blob {blob}\tfrozen.txt\n".encode())
            commit = git("-c", "user.name=Fixture", "-c", "user.email=fixture@example.invalid",
                         "-c", "commit.gpgsign=false", "commit-tree", tree, stdin=b"evidence fixture\n")
            git("update-ref", "HEAD", commit)
            git("read-tree", commit)
        run_id = f"{project}-{name}"
        result = execute(Namespace(workspace=checkout, out=self.root / "run-output", id=run_id, seed=seed, timeout=4,
                                   input=["frozen.txt"], artifact=[], gpu=None,
                                   command=["--", sys.executable, "-c", f"print({observation!r})"]))
        self.assertEqual(result["status"], "succeeded")
        relative = f"archives/{name}"
        shutil.copytree(self.root / "run-output" / run_id, checkout / relative)
        return {"kind": "receipt", "path": relative}

    def task_store(self, project):
        source = Store(self.projects[project], create=True)
        source.knowledge_path = source.network_path = None
        return source

    def todo(self, project, op, **data):
        with self.task_store(project) as source, source.tx():
            local = Project(source, setup=True)
            actor, main = local.participant(self.origin(project), join=True)
            return local.execute(actor, main, op, data)

    def reviewed_task(self, project, name, receipt=None):
        checkout = self.projects[project]
        review_file = checkout / f"{name}-review.txt"
        review_file.write_text("Independent operator reviewed the result.\n", encoding="utf-8")
        with self.task_store(project) as source:
            job = {"id": name, **({"receipt": receipt["path"]} if receipt else {})}
            source.submit({"schema": 1, "limits": {"cpu": 1, "ram_mib": 128}, "tasks": [job]})
            source.approve([name])
            self.assertEqual(external(source, name, reference=f"fixture-{name}"), "external")
            self.assertEqual(external(source, name), "succeeded")
            attest(source, name, "acceptance", review_file.name)
            return {"kind": "review", "id": name, "version": 1,
                    "review": source.gates()[(name, "acceptance")]["revision"]}

    def test_local_range_author_audience_and_preserved_versions(self):
        source = self.local("owner", "sample.txt", b"first\r\nsecond\nthird\n", lines=(2, 3))
        asset = self.publish("owner", source, audience=["peer"])
        pin = self.pin(asset)
        own = self.op("owner", "open", **pin)
        self.assertEqual(own["text"], "second\nthird\n")
        self.assertEqual(own["source"]["path"], "sample.txt")
        self.assertEqual(own["verification"], {"integrity": "verified", "provenance": "local_digest",
                                              "review": "unreviewed", "replication": "unestablished"})
        peer = self.op("peer", "open", **pin)
        self.assertEqual(peer["status"], "verified")
        self.assertNotIn("sha256", own["source"])
        self.assertNotIn("path", peer["source"])
        self.assertNotIn("text", peer)
        self.assertNotIn(source["sha256"], json.dumps(peer))
        self.assertNotIn("source", self.op("peer", "status", **pin))
        self.assertEqual(self.op("other", "open", **pin), {"status": "unavailable"})
        self.assertEqual(self.op("owner", "append", session="another", id=pin["id"], expected=1, source=source),
                         {"status": "unavailable"})
        with self.caller("owner") as store, store.transaction():
            self.assertTrue(evidence_authored_by(store, *self.pair(asset), store.actor))
            self.assertTrue(evidence_visible_to(store, *self.pair(asset), "peer"))
        self.grant("owner", "peer", set())
        self.assertEqual(self.op("peer", "status", **pin), {"status": "unavailable"})
        self.grant("owner", "peer", {"knowledge"})
        revised = self.op("owner", "append", id=pin["id"], expected=1, source=source, audience=[])
        self.assertEqual((revised["id"], revised["version"]), (pin["id"], 2))
        self.assertEqual(self.op("peer", "open", **pin), {"status": "unavailable"})
        self.assertEqual(self.op("owner", "open", **pin)["status"], "stale")
        with self.assertRaisesRegex(TaskError, "version conflict"):
            self.op("owner", "append", id=pin["id"], expected=1, source=source)
        (self.projects["owner"] / "sample.txt").write_bytes(b"changed after opening\n")
        changed = self.op("owner", "open", **self.pin(revised))
        self.assertEqual(changed["verification"]["integrity"], "changed")
        self.assertNotIn("text", changed)

    def test_copied_receipts_deduplicate_and_can_relocate_under_a_revision(self):
        source = self.archive("owner", seed=3)
        checkout = self.projects["owner"]
        self.assertTrue(verify_receipt(checkout / source["path"])["integrity_verified"])
        asset = self.publish("owner", source, audience=["peer"])
        copied = {**source, "path": "archives/copied"}
        shutil.copytree(checkout / source["path"], checkout / copied["path"])
        repeated = self.publish("owner", copied)
        self.assertTrue(repeated["duplicate"])
        self.assertEqual(self.pin(repeated), self.pin(asset))
        self.assertNotIn(str(checkout), json.dumps(self.op("peer", "open", **self.pin(asset))))
        shutil.rmtree(checkout / source["path"])
        self.assertEqual(self.op("owner", "open", **self.pin(asset))["status"], "stale")
        moved = self.op("owner", "append", source=copied, id=asset["id"], expected=asset["version"])
        self.assertEqual((moved["id"], moved["version"]), (asset["id"], 2))
        (checkout / copied["path"] / "stdout.log").write_bytes(b"tampered")
        self.assertEqual(self.op("owner", "open", **self.pin(moved))["status"], "stale")
        with self.assertRaisesRegex(TaskError, "did not verify"):
            self.publish("owner", copied)

    def test_legacy_receipt_and_external_urls_do_not_claim_review_or_replication(self):
        source = self.archive("owner", seed=9)
        result_path = self.projects["owner"] / source["path"] / "result.json"
        data = json.loads(result_path.read_bytes())
        data.pop("spec_sha256")
        result_path.write_text(json.dumps(data), encoding="ascii")
        self.assertEqual(self.op("owner", "verify", source=source)["status"], "unverified")
        with self.assertRaisesRegex(TaskError, "did not verify"):
            self.publish("owner", source)
        locator = {"kind": "external", "url": "https://EXAMPLE.invalid:443/papers/17"}
        asset = self.publish("owner", locator, audience=["peer"])
        opened = self.op("peer", "open", **self.pin(asset))
        self.assertEqual(opened["source"]["url"], "https://example.invalid/papers/17")
        self.assertEqual(opened["status"], "unverified")
        other = self.publish("peer", locator, audience=["owner"])
        with self.caller("owner") as store, store.transaction():
            self.assertFalse(same_acquisition(store, self.pair(asset), self.pair(other)))
            self.assertFalse(independent_replication(store, self.pair(asset), self.pair(other)))
        for url in ("file:///tmp/paper", "https://name:secret@example.invalid/paper",
                    "https://example.invalid/paper?token=private", "https://example.invalid/paper#secret",
                    "https://example.invalid/%74oken/private", "https://example.invalid/%250a"):
            with self.subTest(url=url), self.assertRaisesRegex(TaskError, "public HTTP"):
                self.op("owner", "verify", source={"kind": "external", "url": url})

    def test_versioned_evidence_and_task_gate_use_current_ledger(self):
        self.todo("owner", "join")
        observation = self.local("owner", "witness.txt", b"bounded evidence\n")
        body = {"id": "observation", "expected": 0, "subject": "Test observation", "acquisition": "fixture", "unit": "count",
                "category": "observation", **{key: observation[key] for key in ("path", "sha256", "lines")}}
        with self.task_store("owner") as source, source.tx():
            Project(source).evidence.publish(body)
        pointer = {"kind": "evidence", "project": "owner", "id": "observation", "version": 1}
        self.assertEqual(self.op("other", "verify", source=pointer), {"status": "unavailable"})
        self.grant("owner", "peer", {"knowledge"})
        self.assertEqual(self.op("peer", "verify", source=pointer)["status"], "verified")
        self.assertEqual(self.publish("peer", pointer), {"status": "unavailable"})
        self.grant("owner", "peer", {"knowledge", "knowledge_contribute"})
        asset = self.publish("peer", pointer, audience=["owner"])
        self.assertEqual(self.op("owner", "open", **self.pin(asset))["status"], "verified")
        with self.task_store("owner") as source, source.tx():
            Project(source).evidence.publish({**body, "expected": 1, "subject": "New observation"})
        self.assertEqual(self.op("peer", "open", **self.pin(asset))["status"], "stale")
        mark = self.reviewed_task("owner", "completed")
        review = self.publish("owner", mark, audience=["peer"])
        completion = self.publish("owner", {"kind": "task", "id": "completed", "version": 1})
        self.assertEqual(completion["verification"]["review"], "unreviewed")
        self.assertEqual(self.op("peer", "open", **self.pin(review))["verification"]["review"], "accepted")
        with self.task_store("owner") as source:
            attest(source, "completed", "acceptance", None)
        self.assertEqual(self.op("peer", "open", **self.pin(review))["verification"]["review"], "stale")
        self.assertEqual(self.op("owner", "open", **self.pin(completion))["status"], "verified")

    def test_rejection_requires_a_protocol_bound_negative_review(self):
        self.todo("owner", "join")
        experiment = "negative-control"
        checkout = self.projects["owner"]
        report = checkout / "conclusion.txt"
        report.write_text("The observed direction contradicts the design.\n", encoding="utf-8")
        with self.task_store("owner") as source:
            source.submit({"schema": 1, "limits": {"cpu": 1, "ram_mib": 128}, "tasks": [{"id": experiment, "artifacts": [report.name]}]})
            with source.tx():
                discovery = Discovery(source)
                discovery.question({"id": "direction", "question": "Does the sign match?", "scope": "synthetic sign check",
                                    "hypotheses": [
                                        {"id": "positive", "mechanism": "positive sign", "conditions": "fixed input", "falsifier": "negative sign"},
                                        {"id": "negative", "mechanism": "negative sign", "conditions": "fixed input", "falsifier": "positive sign"}]})
                protocol = discovery.experiment({"id": experiment, "question": "direction", "task": experiment,
                                                 "intervention": "Measure sign", "stop": "One deterministic measurement",
                                                 "outcomes": ["positive", "negative"],
                                                 "predictions": {"positive": ["positive"], "negative": ["negative"]},
                                                 "upper": {"seconds": 5, "quota": 0, "gpu_seconds": 0},
                                                 "controls": {"positive": "positive calibration", "negative": "negative calibration"}})["protocol"]
            source.approve([experiment])
            self.assertEqual(external(source, experiment, reference="fixture-negative"), "external")
            self.assertEqual(external(source, experiment), "succeeded")
            review = checkout / "negative-review.json"
            review.write_text(json.dumps({"protocol": protocol, "checks": {
                axis: {"passed": index != 0, "witness": report.name, "observation": "Observed sign"}
                for index, axis in enumerate(AXES)}, "failure": "evaluation", "note": "The direction did not replicate."}),
                encoding="ascii")
            attest(source, experiment, "evidence", review.name)
            revision = source.gates()[(experiment, "evidence")]["revision"]
        source = {"kind": "review", "id": experiment, "version": 1, "review": revision, "gate": "evidence"}
        evidence = self.publish("owner", source, audience=["peer"])
        checked = self.op("peer", "open", **self.pin(evidence))
        self.assertEqual((checked["status"], checked["verification"]["review"]), ("verified", "rejected"))
        mistaken = self.op("owner", "verify", source={**source, "gate": "acceptance"})
        self.assertEqual(mistaken["status"], "unverified")

    def test_independence_requires_controlled_execution_and_distinct_ancestry(self):
        owner_run = self.archive("owner", seed=4)
        peer_run = self.archive("peer", seed=5)
        repeated_input = self.archive("other", seed=6, input_owner="owner")
        self.grant("owner", "other", {"knowledge"})
        owner = self.publish("owner", self.reviewed_task("owner", "baseline", owner_run))
        actual_peer = self.publish("peer", self.reviewed_task("peer", "replica", peer_run), audience=["owner"])
        shared_data = self.publish("other", self.reviewed_task("other", "same-input", repeated_input), audience=["owner"])
        copied = {"kind": "receipt", "path": "archives/re-export"}
        shutil.copytree(self.projects["owner"] / owner_run["path"], self.projects["peer"] / copied["path"])
        copied_review = self.publish("peer", self.reviewed_task("peer", "copied-run", copied), audience=["owner"])
        # Altering the exported result envelope keeps its archive valid but does not establish an independent origin.
        repacked = {"kind": "receipt", "path": "archives/repacked"}
        shutil.copytree(self.projects["peer"] / copied["path"], self.projects["peer"] / repacked["path"])
        result_file = self.projects["peer"] / repacked["path"] / "result.json"
        result_file.write_bytes(result_file.read_bytes() + b"\n")
        repacked_review = self.publish("peer", self.reviewed_task("peer", "repacked-run", repacked), audience=["owner"])
        unsupported = self.publish("peer", self.reviewed_task("peer", "unsupported"), audience=["owner"])
        with self.caller("owner") as store, store.transaction():
            self.assertTrue(independent_replication(store, self.pair(owner), self.pair(actual_peer)))
            for unqualified in (copied_review, repacked_review, unsupported, shared_data):
                self.assertFalse(independent_replication(store, self.pair(owner), self.pair(unqualified)))
            self.assertTrue(same_acquisition(store, self.pair(owner), self.pair(copied_review)))
            self.assertTrue(same_acquisition(store, self.pair(owner), self.pair(repacked_review)))
        with self.task_store("peer") as source:
            attest(source, "replica", "acceptance", None)
        with self.caller("owner") as store, store.transaction():
            self.assertFalse(independent_replication(store, self.pair(owner), self.pair(actual_peer)))

    def test_exact_custody_blocks_previously_released_originals_and_copies(self):
        receipt = self.archive("owner", seed=8)
        checkout = self.projects["owner"]
        originals = checkout / "frozen.txt"
        alias = self.local("owner", "relocated.txt", originals.read_bytes())
        asset = self.op("owner", "append", source=alias, expected=0, audience=["peer"], share_excerpt=True)
        released = self.op("peer", "open", **self.pin(asset))
        self.assertEqual(released["text"], originals.read_text(encoding="ascii"))
        self.assertNotIn("path", released["source"])
        self.assertNotIn("sha256", released["source"])
        run = self.publish("owner", receipt, audience=["peer"])
        self.todo("owner", "join")
        with self.task_store("owner") as source:
            source.submit({"schema": 1, "limits": {"cpu": 1, "ram_mib": 128}, "tasks": [
                {"id": "under-custody", "inputs": {originals.name: sha256(originals)}}]})
            with source.tx():
                discovery = Discovery(source)
                discovery.question({"id": "fixture", "question": "Does the protected fixture match?", "scope": "test custody",
                                    "hypotheses": [
                                        {"id": "match", "mechanism": "same bytes", "conditions": "fixed input", "falsifier": "new bytes"},
                                        {"id": "other", "mechanism": "different bytes", "conditions": "changed input", "falsifier": "same bytes"}]})
                discovery.experiment({"id": "under-custody", "question": "fixture", "task": "under-custody",
                                      "intervention": "Compare fixture bytes", "stop": "Check once",
                                      "outcomes": ["match", "other"], "predictions": {"match": ["match"], "other": ["other"]},
                                      "upper": {"seconds": 4, "quota": 0, "gpu_seconds": 0},
                                      "controls": {"positive": "byte copy", "negative": "different fixture"},
                                      "custodian": {"publicKey": "ssh-ed25519 " + "A" * 68, "casesSha256": sha256(originals),
                                                    "evaluatorSha256": fingerprint("fixture evaluator")}}, allow_custodian=True)
        for item in (asset, run):
            for project in ("owner", "peer"):
                self.assertEqual(self.op(project, "open", **self.pin(item)), {"status": "unavailable"})
        self.assertEqual(self.op("owner", "verify", source=alias), {"status": "unavailable"})
        self.assertEqual(self.op("owner", "verify", source=receipt), {"status": "unavailable"})
        self.assertEqual(self.op("owner", "verify", source={"kind": "task", "id": "under-custody", "version": 1}),
                         {"status": "unavailable"})

    def test_local_sources_require_safe_bounded_ranges_and_paths(self):
        source = self.local("owner", "contents.txt", b"short\n")
        self.assertEqual(self.op("owner", "verify", source={**source, "lines": [2, 2]})["status"], "unverified")
        with self.assertRaisesRegex(TaskError, "range"):
            self.op("owner", "verify", source={**source, "lines": [1, 129]})
        with self.assertRaisesRegex(TaskError, "portable|canonical"):
            self.op("owner", "verify", source={**source, "path": "../peer/nonlocal.txt"})
        oversized = self.local("owner", "oversized.txt", b"a" * (64 * 1024 + 1))
        self.assertEqual(self.op("owner", "verify", source=oversized)["status"], "unverified")
        self.assertEqual(self.op("peer", "verify", source={**source, "project": "owner"}), {"status": "unavailable"})
        try:
            (self.projects["owner"] / "alias.txt").symlink_to(self.projects["owner"] / source["path"])
        except OSError:
            return  # Link creation is restricted on some Windows test hosts.
        self.assertEqual(self.op("owner", "verify", source={**source, "path": "alias.txt"})["status"], "unverified")


if __name__ == "__main__":
    unittest.main()
