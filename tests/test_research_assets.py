"""Exercise the integrated authority, immutable experiment and maintenance boundaries."""

from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from pathlib import Path
from tempfile import TemporaryDirectory
from unittest import TestCase, main
from unittest.mock import patch
import json
import os
import sqlite3
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "assets/agent/research-ultra"))
from research_assets import Assets, verify_knowledge
from research_asset_migration import backup, restore
from research_network import Network
from research_project import Project
from scientific_discovery import Discovery
from task_protocol import Store, TaskError
from tasks import Scheduler
from verify_knowledge_science import verify_reviewed_chain


def origin(tag):
    return {"session": tag, "root": tag, "native": tag, "role": "main", "depth": 0}


class AssetContract(TestCase):
    def setUp(self):
        temp = TemporaryDirectory(prefix="ru-rpg-rkg-")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.registry = self.root / "collaboration.sqlite"
        self.ledger = self.root / "research-assets.sqlite"
        self.projects = {}
        for name in ("alpha", "beta", "outside"):
            project = self.root / name
            project.mkdir()
            self.projects[name] = project
            with Network(self.registry, project, create=True) as network:
                network.enroll(name)
                actor, fields = network.identity(origin(f"{name}-session"))
                network.touch(actor, fields, {"status": "idle"})
        with self.store(create=True):
            pass
        env = {"OMP_RU_ASSETS_DB": str(self.ledger), "OMP_RU_ASSETS_NETWORK": str(self.registry)}
        self.addCleanup(patch.stopall)
        patch.dict(os.environ, env).start()

    def store(self, project="alpha", *, agent=False, create=False):
        return Assets(self.ledger, self.registry, self.projects[project], create=create, operator=not agent,
                      origin=origin(f"{project}-session") if agent else None)

    def call(self, domain, action, data=None, *, project="alpha", agent=False, key=None):
        with self.store(project, agent=agent) as store:
            return store.execute(domain, action, data or {}, key)

    def propose(self, item, scope="global", **fields):
        return self.call("rpg", "propose", {"id": item, "expected": 0, "title": f"Control {item}", "summary": f"Honor {item}",
                                            "body": "Preserve paired units in formal trials.", "level": "HARD", "scope": scope, **fields},
                         agent=True, key=f"proposal-{item}")

    def approve(self, draft):
        return self.call("rpg", "approve", {"id": draft["id"], "expected": draft["head"], "version": draft["version"], "reason": "Explicit approval"})

    def test_prompt_policy_and_terminal_counts_share_scoped_authority(self):
        with patch("research_principles.wall", return_value=100) as clock:
            policy = self.call("common", "policy", agent=True)
            self.assertEqual((policy["policy"]["principles"], policy["policy"]["conflicts"], policy["checked_at"]), ([], [], 100))
            draft = self.propose("timed", starts_at=110, expires_at=120, effect={"key": "data.control", "value": True})
            status = self.call("common", "principle_status", agent=True)
            self.assertEqual((status["effective_count"], status["pending_count"], status["project_label"]), (0, 1, "alpha"))
            outside = self.call("common", "principle_status", project="outside", agent=True)
            self.assertEqual((outside["effective_count"], outside["pending_count"]), (0, 0))
            active = self.approve(draft)
            policy = self.call("common", "policy", agent=True)["policy"]
            self.assertEqual((policy["principles"], policy["recheck_at"]), ([], 110))
            clock.return_value = 111
            with Network(self.registry, self.projects["alpha"]) as network:
                network.grant("alpha", "beta", {"governance"})
            self.propose("cross-project-draft", "project", projects=["beta"])
            local = self.approve(self.propose("mixed", "project", projects=["beta"], effect={"key": "data.control", "value": False}))
            status = self.call("common", "principle_status", project="beta", agent=True)
            self.assertEqual((status["effective_count"], status["pending_count"], status["blocked"], status["recheck_at"]), (2, 1, True, 120))
            self.assertEqual({tuple(pin) for pin in status["pins"]}, {("timed", active["version"]), ("mixed", local["version"])})
            with Network(self.registry, self.projects["alpha"]) as network:
                network.grant("alpha", "beta", set(), revoke=True)
            self.assertEqual(self.call("common", "principle_status", project="beta", agent=True)["pending_count"], 0)
            self.assertEqual(self.call("common", "policy", project="beta", agent=True)["policy"]["pins"], [["timed", active["version"]]])
            clock.return_value = 120
            self.assertEqual(self.call("common", "policy", agent=True)["policy"]["principles"], [])

    def test_proposal_idempotency_scope_and_stale_revision(self):
        draft = self.propose("paired")
        self.assertEqual(self.propose("paired")["state"], "already_applied")
        self.assertEqual(self.call("rpg", "effective", project="beta", agent=True)["principles"], [])
        with self.assertRaisesRegex(TaskError, "operator"):
            self.call("rpg", "approve", {"id": "paired", "expected": 1, "reason": "Agent"}, agent=True, key="own-approval")
        approved = self.approve(draft)
        local = self.approve(self.propose("alpha-only", "project"))
        self.assertEqual({(p["id"], p["version"]) for p in self.call("rpg", "effective", agent=True)["principles"]},
                         {("paired", approved["version"]), ("alpha-only", local["version"])})
        self.assertEqual([p["id"] for p in self.call("rpg", "effective", project="beta", agent=True)["principles"]], ["paired"])
        with self.assertRaisesRegex(TaskError, "version conflict"):
            self.approve(draft)
        self.call("rpg", "state", {"id": "paired", "expected": approved["head"], "state": "deleted", "reason": "Withdraw this policy."})
        self.assertEqual(self.call("rpg", "effective", project="beta", agent=True)["principles"], [])

    def test_partial_batch_never_creates_the_first_record(self):
        good = {"id": "not-committed", "kind": "idea", "title": "Retain the mechanism", "body": "Bounded observation"}
        with self.assertRaises(TaskError):
            self.call("common", "batch", {"operations": [
                {"domain": "rkg", "operation": "create", "data": good},
                {"domain": "rkg", "operation": "create", "data": {**good, "kind": "bad-kind"}},
            ]}, agent=True, key="draft-batch")
        self.assertEqual(self.call("rkg", "search", {"query": "Retain the mechanism"}, agent=True)["records"], [])
        created = self.call("rkg", "create", good, agent=True, key="draft-batch")
        self.assertEqual(created["version"], 1)
        self.assertEqual(self.call("rkg", "create", good, agent=True, key="draft-batch")["state"], "already_applied")

    def test_frozen_authority_and_execution_derived_draft(self):
        approved = self.approve(self.propose("protocol-rules"))
        project = self.projects["alpha"]
        with Store(project, create=True) as tasks:
            tasks.submit({"schema": 1, "limits": {"cpu": 1, "ram_mib": 96}, "tasks": [
                {"id": "frozen-task", "argv": [sys.executable, "-B", "-c", "raise SystemExit(7)"],
                 "timeout": 2, "resources": {"cpu": 1, "ram_mib": 48}},
                {"id": "successor"},
                {"id": "unrelated", "argv": [sys.executable, "-B", "-c", "print(17)"],
                 "timeout": 2, "resources": {"cpu": 1, "ram_mib": 48}},
                {"id": "success-proof", "argv": [sys.executable, "-B", "-c", "from pathlib import Path; Path('result.txt').write_text('10')"],
                 "timeout": 2, "artifacts": ["result.txt"], "resources": {"cpu": 1, "ram_mib": 48}},
            ]})
            with tasks.tx():
                Project(tasks, setup=True)
                explorer = Discovery(tasks)
                explorer.question({"id": "calibration", "question": "Does the fixed control distinguish the alternatives?",
                                   "scope": "Deterministic CPU observation", "hypotheses": [
                    {"id": "equal", "mechanism": "Both controls agree.", "conditions": "Equal weights", "falsifier": "Positive difference"},
                    {"id": "unequal", "mechanism": "Controls disagree.", "conditions": "Unequal weights", "falsifier": "Zero difference"},
                ]})
                declaration = {"id": "calibration-exp", "question": "calibration", "task": "frozen-task",
                    "intervention": "Measure the paired controls", "controls": {"positive": "Deliberate change", "negative": "Matched control"},
                    "stop": "One fixed CPU execution", "outcomes": ["agrees", "disagrees"],
                    "predictions": {"equal": ["agrees"], "unequal": ["disagrees"]}, "upper": {"seconds": 3, "quota": 0, "gpu_seconds": 0}}
                registered = explorer.experiment(declaration, origin=origin("alpha-session"))
            self.assertEqual(registered["rpg"]["versions"], [["protocol-rules", approved["version"]]])
            self.call("rpg", "state", {"id": approved["id"], "expected": approved["head"], "state": "paused", "reason": "Freeze subsequent decisions separately."})
            snapshot = json.loads(tasks.db.execute("SELECT body FROM ru_experiments WHERE id='calibration-exp'").fetchone()[0])["rpg"]
            self.assertEqual(snapshot, registered["rpg"])
            self.assertEqual(self.call("rpg", "effective", agent=True)["principles"], [])
            legacy = json.dumps({"science_protocol": registered["protocol"]})
            with self.assertRaisesRegex(sqlite3.IntegrityError, "current RPG driver"), tasks.tx():
                tasks.db.execute("UPDATE tasks SET state='running',allocation=? WHERE id='frozen-task'", (legacy,))
            with self.assertRaisesRegex(sqlite3.IntegrityError, "governed successor"), tasks.tx():
                tasks.db.execute("INSERT INTO ru_experiments VALUES(?,?,?,?,?,?,?)",
                                 ("legacy-exp", "{}", "legacy", "calibration", "successor", "calibration-exp", 0))
            with self.assertRaisesRegex(sqlite3.IntegrityError, "governed registration"), tasks.tx():
                tasks.db.execute("INSERT INTO ru_experiments VALUES(?,?,?,?,?,?,?)",
                                 ("legacy-independent", "{}", "legacy", "calibration", "successor", None, 0))
            saved = self.ledger.with_name("saved-catalog.sqlite")
            self.ledger.rename(saved)
            try:
                _, blocker = explorer.admission(tasks.tasks()["frozen-task"], verify_governance=True)
                self.assertEqual(blocker, "previously initialized research assets are unavailable")
                successor = dict(declaration, id="new-experiment", task="successor")
                with self.assertRaisesRegex(TaskError, "initialized research assets are unavailable"), tasks.tx():
                    explorer.experiment(successor)
                with patch.dict(os.environ, {"OMP_RU_ASSETS_DB": ""}):
                    with self.assertRaisesRegex(TaskError, "RPG authority unavailable"), tasks.tx():
                        explorer.experiment(successor)
                tasks.approve(["unrelated"])
                independent = Scheduler(tasks, self.root / "owner.json", "critical", 0, ["unrelated"]).run()
                self.assertEqual(independent["states"], {"unrelated": "succeeded"})
            finally:
                saved.rename(self.ledger)
            tasks.approve(["frozen-task"])
            result = Scheduler(tasks, self.root / "owner.json", "critical", 0, ["frozen-task"]).run()
            self.assertEqual(result["states"], {"frozen-task": "failed"})
            seq = tasks.db.execute("SELECT seq FROM events WHERE task='frozen-task' AND name='failed'").fetchone()[0]
            self.call("common", "maintenance_catch_up", agent=True)
            pending = self.call("common", "maintenance", agent=True)["items"]
            event = next(row for row in pending if row["event"] == seq)
            draft = self.call("rkg", "get", {"id": event["draft"]}, agent=True)
            self.assertEqual((draft["kind"], draft["status"], draft["visibility"]), ("experiment_result", "draft", "private"))
            self.assertEqual((event["draft_version"], event["draft_visibility"], event["draft_status"]),
                             (draft["version"], "private", "draft"))
            self.assertIn("recorded failed", draft["summary"])
            self.call("common", "maintenance_catch_up", agent=True)
            self.assertEqual(len(self.call("rkg", "search", {"kind": "experiment_result"})["records"]), 1)
            acknowledgement = self.call("common", "maintenance_resolve", {"event": seq, "node": draft["id"]}, agent=True, key="record-fault")
            self.assertEqual(acknowledgement["resolution"]["node"], draft["id"])
            self.assertNotIn(seq, {row["event"] for row in self.call("common", "maintenance", agent=True)["items"]})
            with tasks.tx():
                proof_protocol = explorer.experiment(dict(declaration, id="success-proof-exp", task="success-proof"))
            tasks.approve(["success-proof"])
            run = Scheduler(tasks, self.root / "owner.json", "critical", 0, ["success-proof"]).run()
            self.assertEqual(run["states"], {"success-proof": "succeeded"})
            self.call("common", "maintenance_catch_up", agent=True)
            maintenance = self.call("common", "maintenance", agent=True)["items"]
            success = next(row for row in maintenance if row["task"] == "success-proof" and row["kind"] == "succeeded")
            record = self.call("rkg", "get", {"id": success["draft"]}, agent=True)
            self.assertIn(proof_protocol["protocol"], record["body"])
            self.assertEqual(record["validation"], "unverified")
            self.assertEqual(success["draft_version"], record["version"])
            self.assertEqual(success["draft_visibility"], "private")
            [pin] = record["evidence"]
            proof = self.call("evidence", "open", {"id": pin["id"], "version": pin["version"]}, agent=True)
            self.assertEqual((proof["source"]["id"], proof["source"]["version"], proof["verification"]["review"]),
                             ("success-proof", 1, "unreviewed"))
            self.assertEqual(proof["text"], "10")
            (project / "result.txt").write_text("11", encoding="ascii")
            self.assertEqual(self.call("evidence", "open", {"id": pin["id"], "version": pin["version"]}, agent=True)["status"], "stale")


    def test_restored_old_catalog_and_missing_catalog_cannot_drop_current_policy(self):
        approved = self.approve(self.propose("recovery-rule", scope="Global", level="hard"))
        older = self.root / "older.sqlite"
        backup(self.ledger, older)
        self.call("rpg", "state", {"id": approved["id"], "expected": approved["head"], "state": "paused", "reason": "Pause before recovery."})
        relocated = self.root / "restored-old.sqlite"
        restore(older, relocated)
        with self.assertRaisesRegex(TaskError, "backup predates current authority"), Assets(
            relocated, self.registry, self.projects["alpha"], operator=True, create=True,
        ):
            self.fail("older restored database opened")
        current = self.root / "current.sqlite"
        backup(self.ledger, current)
        preserved = self.root / "preserved.sqlite"
        self.ledger.rename(preserved)
        for suffix in ("-wal", "-shm", "-journal"):
            sidecar = self.ledger.with_name(self.ledger.name + suffix)
            if sidecar.exists():
                sidecar.rename(preserved.with_name(preserved.name + suffix))
        with self.assertRaisesRegex(TaskError, "initialized research assets are unavailable"), self.store(create=True):
            self.fail("missing database reopened as an empty store")
        restore(current, self.ledger)
        self.assertEqual(self.call("rpg", "effective")["principles"], [])

    def test_concurrent_revision_has_one_committed_successor(self):
        self.call("rkg", "create", {"id": "shared-edit", "kind": "idea", "title": "Original proposal"})
        ready = Barrier(2)

        def edit(title):
            with self.store() as store:
                ready.wait(timeout=4)
                try:
                    return store.execute("rkg", "revise", {"id": "shared-edit", "expected": 1, "title": title, "reason": "Reviewed edit"})
                except TaskError as error:
                    return str(error)

        with ThreadPoolExecutor(max_workers=2) as workers:
            first, second = workers.map(edit, ("First verified edit", "Second verified edit"))
        committed = [value for value in (first, second) if isinstance(value, dict)]
        self.assertEqual(len(committed), 1)
        self.assertEqual(committed[0]["version"], 2)
        self.assertEqual(self.call("rkg", "get", {"id": "shared-edit"})["title"], committed[0]["title"])
        self.assertTrue(any(isinstance(value, str) and "stale" in value for value in (first, second)))

    def test_experiment_pin_checks_released_evidence_and_current_revision(self):
        from hashlib import sha256

        with Network(self.registry) as network:
            network.grant("alpha", "beta", {"knowledge"})
        fixture = self.projects["alpha"] / "measurement.txt"
        fixture.write_bytes(b"one measured observation\n")
        source = {"kind": "local", "path": fixture.name, "sha256": sha256(fixture.read_bytes()).hexdigest()}
        item = self.call("evidence", "append", {"source": source, "expected": 0, "audience": ["beta"]})
        pin = {"id": "measurement", "version": 1}
        self.call("rkg", "create", {"id": pin["id"], "title": "An observed value", "kind": "experiment_result",
                                    "evidence": [[item["id"], 1]]}, project="beta")
        with self.store("beta") as store, store.transaction():
            verify_knowledge(store, pin)
        snapshot = self.root / "before-withdrawal.sqlite"
        backup(self.ledger, snapshot)
        with Network(self.registry) as network:
            network.grant("alpha", "beta", set(), revoke=True)
        self.assertEqual(self.call("rkg", "get", pin, project="beta")["evidence"], [])
        with self.store("beta") as store, store.transaction(), self.assertRaisesRegex(TaskError, "evidence is unavailable"):
            verify_knowledge(store, pin)
        self.ledger.rename(self.root / "catalog-original.sqlite")
        restore(snapshot, self.ledger)
        with self.store("beta") as store, store.transaction(), self.assertRaisesRegex(TaskError, "evidence is unavailable"):
            verify_knowledge(store, pin)
        self.call("rkg", "revise", {"id": pin["id"], "expected": 1, "title": "Corrected record", "evidence": [],
                                  "reason": "Retired the old evidence"}, project="beta")
        self.assertEqual(self.call("rkg", "get", pin, project="beta")["title"], "An observed value")
        with self.store("beta") as store, store.transaction(), self.assertRaisesRegex(TaskError, "version.*no longer current"):
            verify_knowledge(store, pin)

    def test_reviewed_release_drives_a_recipient_task_and_revocation_blocks_it(self):
        directory = self.root / "reviewed-transfer"
        directory.mkdir()
        report = verify_reviewed_chain(directory)
        self.assertLess(report["source"]["completion_event"], report["source"]["review_event"])
        self.assertEqual(report["reviewed_rkg"]["id"], report["private_draft"][0])
        self.assertEqual((report["rule"][1], report["reviewed_rkg"]["version"]), (4, 2))
        self.assertLess(report["link_event"], report["first_recipient_action"])
        self.assertLess(report["first_recipient_action"], report["downstream"]["review_event"])
        self.assertTrue(report["downstream_gate_blocked"])
        self.assertEqual(report["provider_requests"], 0)


if __name__ == "__main__":
    main()
