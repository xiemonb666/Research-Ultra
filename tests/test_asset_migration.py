"""Contracts for operator-approved migration and independently restorable snapshots."""

from contextlib import closing
from hashlib import sha256
import json
import os
from pathlib import Path
import sqlite3
import sys
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "assets/agent/research-ultra"))

import research_asset_migration as migration
from release_health import knowledge_state, probe
from research_assets import Assets
from research_knowledge import COLLECTION_BINDING, SCHEMA as SKB_SCHEMA, Knowledge
from research_network import Network
from research_project import Project
from scientific_discovery import Discovery
from task_protocol import COLLAB_SCOPE, KNOWLEDGE_ENV, Store, TaskError


class AssetMigrationTests(unittest.TestCase):
    def setUp(self):
        temporary = TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.bank = self.root / "network.sqlite"
        self.database = self.root / "assets.sqlite"
        self.alpha = self.root / "alpha"
        self.beta = self.root / "beta"
        self.alpha.mkdir()
        self.beta.mkdir()
        with Network(self.bank, self.alpha, create=True) as network:
            self.alpha_id = network.enroll()["project"]
            network.enroll("alpha")
        with Network(self.bank, self.beta) as network:
            network.enroll("beta")
        with self.store(create=True):
            pass

    def store(self, project=None, *, create=False, operator=True, database=None):
        origin = None if operator else {"root": "native", "session": "native", "native": "Main", "role": "main", "depth": 0}
        return Assets(database or self.database, self.bank, project or self.alpha, create=create,
                      operator=operator, origin=origin)

    def source(self, path="STATE.md", raw=b"# Research state\r\nDistinct selected observation.\r\nOther section.\r\n",
               *, project=None, domain="rkg", anchor="observation", **extra):
        project = project or self.alpha
        target = project / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(raw)
        return {"project": self.alpha_id if project == self.alpha else "beta", "path": path,
                "sha256": sha256(raw).hexdigest(), "ranges": [{"start": 2, "end": 2}],
                "anchor": anchor, "domain": domain, "kind": "principle" if domain == "rpg" else "idea",
                "title": "Selected observation", "sensitivity": "private", **extra}

    def preview(self, store, *sources):
        return store.execute("common", "import_preview", {"sources": list(sources)})

    def apply(self, store, *sources, digest=None, key=None):
        return store.execute("common", "import_apply", {"sources": list(sources),
                             "digest": digest or self.preview(store, *sources)["digest"]}, key)

    def test_import_preserves_exact_source_and_owner_without_publication(self):
        source = self.source(project=self.beta, tags=["method"], category=["design"], sensitivity="public",
                             ranges=[{"start": 1, "end": 1}, {"start": 3, "end": 3}])
        rule = self.source("METHOD.md", domain="rpg", tags=["method"], category="procedure")
        with self.store() as store:
            store.execute("common", "category", {"domain": "rpg", "id": "procedure", "expected": 0, "label": "Procedure"})
            plan = self.preview(store, source, rule)
            first, second = plan["candidates"]
            self.assertEqual((first["classification"], second["classification"]), ("draft", "proposal"))
            self.assertEqual(first["excerpts"], ["# Research state\r\n", "Other section.\r\n"])
            self.assertEqual(store.db.execute("SELECT count(*) FROM asset_import_batches").fetchone()[0], 0)
            receipt = self.apply(store, source, rule, digest=plan["digest"], key="selected-import")
            self.assertEqual(self.apply(store, source, rule, digest=plan["digest"], key="selected-import")["state"], "already_applied")
            self.assertEqual(store.project, self.alpha_id)
            self.assertEqual([item["version"] for item in receipt["results"]], [1, 1])
            row = store.db.execute("SELECT project,actor,authority FROM asset_events WHERE domain='rkg' AND asset=? AND action='create'",
                                   (first["id"],)).fetchone()
            self.assertEqual(tuple(row), ("beta", store.actor, "operator"))
            origin = store.db.execute("SELECT manifest,excerpts FROM asset_import_origins WHERE domain='rkg' AND asset=?",
                                      (first["id"],)).fetchone()
            self.assertEqual(json.loads(origin["manifest"])["source"], first["source"])
            self.assertEqual(json.loads(origin["excerpts"]), first["excerpts"])
            principle = store.execute("rpg", "get", {"id": second["id"], "version": 1})
            self.assertEqual((principle["state"], principle["level"], principle["category"], principle["tags"]),
                             ("proposed", "DEFAULT", "procedure", ["method"]))
            self.assertIsNone(principle["current"])
            with self.assertRaisesRegex(TaskError, "unavailable"):
                store.execute("rkg", "get", {"id": first["id"], "version": 1})
            exported = store.execute("common", "export", {"batch": receipt["batch"], "format": "json"})
            self.assertEqual(json.loads(exported["content"])["references"], exported["references"])
            self.assertEqual(exported["references"][0]["source"]["sha256"], source["sha256"])
            self.assertNotIn("Distinct selected observation.", exported["content"])
            md = store.execute("common", "export", {"batch": receipt["batch"], "format": "markdown"})
            self.assertIn("beta/STATE.md", md["content"])
            self.assertIn(source["sha256"], md["content"])
        self.assertEqual(sha256((self.beta / source["path"]).read_bytes()).hexdigest(), source["sha256"])
        with self.store(self.beta) as owner:
            draft = owner.execute("rkg", "get", {"id": first["id"], "version": 1})
            self.assertEqual((draft["status"], draft["visibility"], draft["tags"]), ("draft", "private", ["method"]))
            exact = owner.execute("common", "export", {"domain": "rkg", "references": [{"id": first["id"], "version": 1}],
                                                       "format": "json"})
            self.assertEqual(exact["references"][0], exported["references"][0])
            with self.assertRaisesRegex(TaskError, "batch unavailable"):
                owner.execute("common", "export", {"batch": receipt["batch"], "format": "json"})

    def test_global_candidate_keeps_operator_source_and_remains_inactive(self):
        source = self.source("CANDIDATES.md", domain="rpg", scope="global", level="GUIDANCE", category="method")
        with self.store() as store:
            receipt = self.apply(store, source)
            [reference] = receipt["results"]
            exact = store.execute("rpg", "get", {"id": reference["id"], "version": 1})
            self.assertEqual((exact["state"], exact["scope"], exact["level"], exact["projects"]),
                             ("proposed", "global", "GUIDANCE", []))
            self.assertEqual(exact["body"], "Distinct selected observation.\r\n")
            self.assertIn(source["sha256"], exact["reason"])
            report = store.execute("common", "export", {"batch": receipt["batch"], "format": "json"})
            self.assertEqual(report["references"][0]["scope"], "global")
            self.assertEqual(store.execute("rpg", "effective", {})["principles"], [])

    def test_approval_binds_operator_project_source_contents_and_manifest(self):
        source = self.source()
        with self.store() as store:
            plan = self.preview(store, source)
            with self.assertRaisesRegex(TaskError, "preview is stale"):
                self.apply(store, dict(source, title="Different title"), digest=plan["digest"])
            with self.assertRaisesRegex(TaskError, "preview is stale"):
                self.apply(store, source, digest="a" * 64)
        with self.store(self.beta) as other:
            self.assertNotEqual(self.preview(other, source)["digest"], plan["digest"])
            with self.assertRaisesRegex(TaskError, "different operator project"):
                self.apply(other, source, digest=plan["digest"])
        with self.store(operator=False) as agent:
            with self.assertRaisesRegex(TaskError, "operator authorization"):
                self.preview(agent, source)
            with self.assertRaisesRegex(TaskError, "operator authorization"):
                self.apply(agent, source, digest=plan["digest"], key="cannot-import")
        (self.alpha / source["path"]).write_text("# Updated\nChanged source line.\n", encoding="utf-8")
        with self.store() as store:
            with self.assertRaisesRegex(TaskError, "SHA-256 changed"):
                self.apply(store, source, digest=plan["digest"])
            self.assertEqual(store.db.execute("SELECT count(*) FROM rkg_nodes").fetchone()[0], 0)

    def test_reimport_deduplicates_and_changed_anchor_conflicts_atomically(self):
        source = self.source()
        with self.store() as store:
            first = self.apply(store, source)
            other = self.source("NOTE.md", anchor="other")
            mixed = self.apply(store, source, other)
            self.assertEqual([item["action"] for item in mixed["results"]], ["unchanged", "created"])
            receipt = self.apply(store, source)
            self.assertEqual((receipt["state"], receipt["batch"], receipt["results"][0]["id"]),
                             ("unchanged", None, first["results"][0]["id"]))
            changed = self.source(raw=b"# Revised\nNew observation.\n")
            new = self.source("FRESH.md", anchor="fresh")
            plan = self.preview(store, changed, new)
            self.assertEqual(plan["candidates"][0]["id"], first["results"][0]["id"])
            self.assertEqual(plan["candidates"][0]["action"], "conflict")
            with self.assertRaisesRegex(TaskError, "resolve migration conflicts"):
                self.apply(store, changed, new, digest=plan["digest"])
            with self.assertRaisesRegex(TaskError, "expected revision is stale"):
                self.preview(store, dict(changed, expected=0))
            self.assertEqual(store.db.execute("SELECT count(*) FROM rkg_nodes").fetchone()[0], 2)
            report = store.execute("common", "import_revert", {"batch": mixed["batch"], "apply": True})
            self.assertEqual(store.execute("rkg", "get", {"id": mixed["results"][1]["id"]})["status"], "archived")
            self.assertEqual([item["reason"] for item in report["results"]], ["reused", "untouched"])
            self.assertEqual(store.execute("rkg", "get", {"id": first["results"][0]["id"]})["status"], "draft")

    def test_preview_refuses_protected_unregistered_invalid_or_redirected_sources(self):
        source = self.source()
        protected = [self.source(path) for path in ("private/NOTES.md", "work/HOLDOUT-cases.md", "bank.sqlite", ".local/FINDINGS.md")]
        protected.append(self.source("marker.md", raw=b"---\nsensitivity: sealed\n---\nProtected body\n"))
        protected.append(self.source("binary.md", raw=b"SQLite format 3\x00"))
        with self.store() as store:
            for value in protected:
                with self.subTest(path=value["path"]), self.assertRaisesRegex(TaskError, "protected"):
                    self.preview(store, value)
            for value in (dict(source, path="../STATE.md"), dict(source, project="unregistered"), dict(source, project="alpha"),
                          dict(source, ranges=[{"start": 1, "end": 4}]), dict(source, ranges=[{"start": 2, "end": 1}]),
                          dict(source, body="client supplied excerpt"), dict(source, sensitivity="sealed")):
                with self.subTest(value=value), self.assertRaises(TaskError):
                    self.preview(store, value)
            with self.assertRaisesRegex(TaskError, "duplicate migration source anchor"):
                self.preview(store, source, source)
            outside = self.root / "OTHER.md"
            outside.write_bytes((self.alpha / source["path"]).read_bytes())
            os.link(outside, self.alpha / "ALIAS.md")
            with self.assertRaisesRegex(TaskError, "hardlinked"):
                self.preview(store, dict(source, path="ALIAS.md"))
            try:
                (self.alpha / "JUMP.md").symlink_to(outside)
            except OSError:
                pass  # Symlink creation may be unavailable to regular Windows users.
            else:
                with self.assertRaisesRegex(TaskError, "regular file"):
                    self.preview(store, dict(source, path="JUMP.md"))

    def test_transaction_rolls_back_assets_audit_and_origin_together(self):
        draft = self.source()
        principle = self.source("METHOD.md", domain="rpg")
        with self.store() as store:
            plan = self.preview(store, draft, principle)
            with store.transaction(write=True):
                store.db.execute("""CREATE TRIGGER reject_import_origin BEFORE INSERT ON asset_import_origins
                    BEGIN SELECT RAISE(ABORT,'blocked origin'); END""")
            with self.assertRaisesRegex(sqlite3.IntegrityError, "blocked origin"):
                self.apply(store, draft, principle, digest=plan["digest"])
            for table in ("rkg_nodes", "rpg_principles", "asset_events", "asset_import_batches", "asset_import_origins"):
                self.assertEqual(store.db.execute(f"SELECT count(*) FROM {table}").fetchone()[0], 0, table)

    def test_rollback_archives_untouched_revisions_and_keeps_evidence_and_edits(self):
        rule = self.source(domain="rpg")
        draft = self.source(anchor="editable")
        linked = self.source(anchor="linked")
        with self.store() as store:
            applied = self.apply(store, rule, draft, linked)
            rule_ref, draft_ref, linked_ref = applied["results"]
            batch = applied["batch"]
            before = store.execute("common", "import_revert", {"batch": batch})
            self.assertEqual([item["action"] for item in before["results"]], ["archive", "archive", "archive"])
            self.assertNotIn("event", before)
            store.execute("rkg", "revise", {"id": draft_ref["id"], "expected": 1, "title": "Edited after import"})
            store.execute("rkg", "contribute", {"id": linked_ref["id"], "expected": 1, "kind": "comment", "body": "Independent note"})
            after = store.execute("common", "import_revert", {"batch": batch, "apply": True})
            self.assertEqual([(item["action"], item["reason"]) for item in after["results"]],
                             [("archived", "untouched"), ("skip", "changed"), ("skip", "linked")])
            self.assertEqual(after["results"][0]["archived_version"], 2)
            for version, state in [(1, "proposed"), (2, "archived")]:
                self.assertEqual(store.execute("rpg", "get", {"id": rule_ref["id"], "version": version})["state"], state)
            self.assertEqual(store.execute("rkg", "get", {"id": draft_ref["id"]})["title"], "Edited after import")
            repeat = store.execute("common", "import_revert", {"batch": batch, "apply": True})
            self.assertEqual(repeat["results"][0]["reason"], "already_archived")
            self.assertNotIn("event", repeat)

    def test_backup_and_restore_copy_committed_wal_to_a_new_checked_database(self):
        source = self.source()
        snapshot = self.root / "snapshot.sqlite"
        recovered = self.root / "recovered.sqlite"
        with self.store() as store:
            applied = self.apply(store, source)
            self.assertTrue(migration.check(self.database)["ok"])
            with store.transaction(write=True):
                store.dispatch("rkg", "create", {"id": "later", "kind": "idea", "title": "Uncommitted during backup"})
                self.assertTrue(migration.backup(self.database, snapshot)["ok"])
            with self.assertRaisesRegex(TaskError, "destination.*must be new"):
                migration.restore(snapshot, self.database)
        with closing(sqlite3.connect(snapshot.as_uri() + "?mode=ro", uri=True)) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM rkg_nodes WHERE id='later'").fetchone()[0], 0)
        self.assertTrue(migration.restore(snapshot, recovered)["ok"])
        self.assertTrue(migration.check(recovered)["ok"])
        with self.store(database=recovered) as restored:
            exported = restored.execute("common", "export", {"batch": applied["batch"], "format": "json"})
            self.assertEqual(exported["references"][0]["source"]["sha256"], source["sha256"])
        sidecar = self.root / "new.sqlite-wal"
        sidecar.write_bytes(b"already there")
        with self.assertRaisesRegex(TaskError, "sidecars must be new"):
            migration.backup(snapshot, sidecar.with_name("new.sqlite"))
        self.assertEqual(sidecar.read_bytes(), b"already there")
        foreign = self.root / "foreign.sqlite"
        with closing(sqlite3.connect(foreign)) as db:
            db.execute("CREATE TABLE ordinary(name TEXT)")
        with self.assertRaisesRegex(TaskError, "unsupported research asset database"):
            migration.check(foreign)
        with closing(sqlite3.connect(recovered)) as db:
            db.execute("PRAGMA foreign_keys=OFF")
            db.execute("UPDATE asset_import_batches SET event=2147483647")
            db.commit()
        with self.assertRaisesRegex(TaskError, "invalid foreign keys"):
            migration.check(recovered)
        rejected = self.root / "rejected.sqlite"
        with self.assertRaisesRegex(TaskError, "invalid foreign keys"):
            migration.backup(recovered, rejected)
        self.assertFalse(rejected.exists())


    def test_copied_legacy_knowledge_bank_retains_enrollment_without_inspection_writes(self):
        original = self.root / "legacy-knowledge.sqlite"
        installed = self.root / "knowledge.sqlite"
        collection = "a1" * 16
        source = self.alpha / "measure.txt"
        source.write_bytes(b"The integer comparison changed from 5 to 9.\n")
        with closing(sqlite3.connect(original)) as legacy, legacy:
            for ddl in SKB_SCHEMA:
                legacy.execute(ddl)
            legacy.execute("INSERT INTO collection VALUES(?)", (collection,))
            legacy.execute("PRAGMA user_version=1")
            for name, checkout in (("alpha", self.alpha), ("beta", self.beta)):
                with Store(checkout, create=True) as store, store.tx():
                    project = Project(store, setup=True)
                    legacy.execute("INSERT INTO projects VALUES(?,?,?)", (name, store.setting(COLLAB_SCOPE), str(checkout)))
                    if name == "alpha":
                        project.evidence.publish({"id": "measurement", "expected": 0, "category": "observation",
                            "subject": "Integer comparison", "acquisition": "Frozen inputs", "unit": "integer", "path": source.name,
                            "sha256": sha256(source.read_bytes()).hexdigest(), "lines": [1, 1]})
                    else:
                        Discovery(store).question({"id": "legacy", "question": "What does the current catalog support?", "scope": "Exact integers",
                            "hypotheses": [{"id": "same", "mechanism": "One term", "conditions": "Single nonzero", "falsifier": "Results differ"},
                                {"id": "different", "mechanism": "Cross terms", "conditions": "Two positive terms", "falsifier": "Results match"}]})
        selection = {"id": "older-comparison", "version": 1}
        with patch.dict(os.environ, {KNOWLEDGE_ENV: str(original)}), Store(self.alpha) as store:
            released = Knowledge(store).publish({"id": selection["id"], "expected": 0, "kind": "counterexample", "title": "Integer comparison",
                "statement": "5 differs from 9", "conditions": "Two positive terms", "falsifier": "Observe equal totals",
                "evidence": [["measurement", 1]], "audience": ["beta"]})
        original_bytes = original.read_bytes()

        data = {"question": "legacy", "remaining": {"seconds": 1, "quota": 0, "gpu_seconds": 0}}
        with patch.dict(os.environ, {KNOWLEDGE_ENV: str(installed)}):
            with Store(self.beta) as store:
                with self.assertRaisesRegex(TaskError, "restore it or use --initialize"):
                    Knowledge(store).enroll("beta")
                self.assertFalse(installed.exists())
            with closing(sqlite3.connect(original.as_uri() + "?mode=ro", uri=True)) as legacy, closing(sqlite3.connect(installed)) as copied:
                legacy.backup(copied)
            installed_bytes = installed.read_bytes()
            self.assertEqual(knowledge_state(installed, self.beta), "ready")
            with Store(self.beta, read_only=True) as store:
                self.assertIsNone(store.setting(COLLECTION_BINDING))
                self.assertFalse(store.shared_tasks)
                self.assertEqual(Knowledge(store).open(selection)["digest"], released["digest"])
                report = Discovery(store).status(data, public_only=True)
                self.assertEqual((report["knowledge_status"], report["knowledgeScope"], report["knowledge_matches"]), ("catalog", None, []))
                self.assertIsNone(store.setting(COLLECTION_BINDING))
            self.assertEqual(installed.read_bytes(), installed_bytes)

            with Store(self.beta) as store:
                with self.assertRaisesRegex(TaskError, "already bound"):
                    Knowledge(store).enroll("wrong-alias")
                self.assertEqual(Knowledge(store).enroll("beta"), {"project": "beta", "collection": collection})
                self.assertEqual(store.setting(COLLECTION_BINDING), collection)
                self.assertFalse(store.shared_tasks)
            saved = installed.rename(self.root / "retained-bank.sqlite")
            self.assertEqual(probe(lambda: knowledge_state(installed, self.beta)), "unavailable")
            with Store(self.beta) as store:
                self.assertEqual(Discovery(store).status(data, public_only=True)["knowledge_status"], "unavailable")
                for initialize in (False, True):
                    with self.assertRaisesRegex(TaskError, "bound RU-SKB bank is missing"):
                        Knowledge(store).enroll("beta", initialize=initialize)
                self.assertFalse(installed.exists())
            with closing(sqlite3.connect(installed)) as replacement, replacement:
                for ddl in SKB_SCHEMA:
                    replacement.execute(ddl)
                replacement.execute("INSERT INTO collection VALUES(?)", ("b2" * 16,))
                replacement.execute("PRAGMA user_version=1")
                with Store(self.beta, read_only=True) as store:
                    replacement.execute("INSERT INTO projects VALUES('beta',?,?)", (store.setting(COLLAB_SCOPE), str(self.beta)))
            self.assertEqual(probe(lambda: knowledge_state(installed, self.beta)), "unavailable")
            with Store(self.beta) as store, self.assertRaisesRegex(TaskError, "bank identity changed"):
                Knowledge(store).enroll("beta", initialize=True)
            saved.replace(installed)
            self.assertEqual(knowledge_state(installed, self.beta), "ready")
            with Store(self.alpha) as store:
                self.assertTrue(Knowledge(store).withdraw(selection["id"], selection["version"], "Exercise the original release gate")["withdrawn"])
            with Store(self.beta, read_only=True) as store, self.assertRaisesRegex(TaskError, "withdrawn"):
                Knowledge(store).open(selection)
        self.assertEqual(original.read_bytes(), original_bytes)


if __name__ == "__main__":
    unittest.main()
