import json
from contextlib import closing, redirect_stderr
from io import StringIO
import os
from pathlib import Path
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

import research_ultra as ru


class ReleaseContract(unittest.TestCase):
    def test_install_projects_guides_and_repairs_missing_without_overwriting_edits(self):
        with tempfile.TemporaryDirectory() as td, patch.object(ru, "omp_binary", return_value="native-omp"):
            root = Path(td).resolve() / "isolated"
            state = ru.install(root, ru.SOURCE)
            skill = ru.profile(root) / ru.GUIDE_PREFIX
            guide = skill / "RU-SKB.zh-CN.md"
            original = (ru.SOURCE / guide.name).read_bytes()
            self.assertEqual(guide.read_bytes(), original)
            image = "assets/docs/control-center-network.png"
            self.assertEqual((skill / image).read_bytes(), (ru.SOURCE / image).read_bytes())
            guide.unlink()
            with self.assertRaisesRegex(ru.ResourceError, "RU-SKB.zh-CN.md"):
                ru.invocation(root, state, ["--no-tools"])
            self.assertEqual(ru.install(root, ru.SOURCE), state)
            self.assertEqual(guide.read_bytes(), original)
            guide.write_bytes(b"operator note")
            with self.assertRaisesRegex(ru.ResourceError, "drift"):
                ru.install(root, ru.SOURCE)
            self.assertEqual(guide.read_bytes(), b"operator note")

    def test_omitted_guide_bad_anchor_and_missing_runtime_import_fail_pack(self):
        metadata = ru.release(ru.SOURCE)
        with self.assertRaisesRegex(ru.ResourceError, "RU-SKB.zh-CN.md"):
            ru.bundle(ru.SOURCE, {**metadata, "extras": [name for name in metadata["extras"] if name != "RU-SKB.zh-CN.md"]})
        files = ru.bundle(ru.SOURCE, metadata)
        files["README.md"] += b"\n[broken](TASKS.zh-CN.md#unpublished-heading)\n"
        with self.assertRaisesRegex(ru.ResourceError, "missing heading"):
            ru.guide_projection(files, strict=True)
        with self.assertRaisesRegex(ru.ResourceError, "missing runtime import: ./research_network_runtime"):
            ru.bundle(ru.SOURCE, {**metadata, "assets": [name for name in metadata["assets"]
                                                       if name != "research-ultra/research_network_runtime.ts"]})

    def test_readonly_service_probe_distinguishes_empty_and_corrupt_knowledge(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td).resolve()
            runtime = ru.SOURCE / ru.AGENT_PREFIX / ru.RUNNER
            release = ru.release(ru.SOURCE)["id"]
            kwargs = {"prepare": False}
            self.assertEqual(ru.service_preflight(root, runtime, release, root, {"knowledge"}, **kwargs)["knowledge"],
                             "uninitialized")
            bank = root / "knowledge.sqlite"
            self.assertFalse(bank.exists())
            bank.write_bytes(b"existing corrupt knowledge authority")
            self.assertEqual(ru.service_preflight(root, runtime, release, root, {"knowledge"}, **kwargs)["knowledge"],
                             "unavailable")
            self.assertEqual(bank.read_bytes(), b"existing corrupt knowledge authority")
            [event] = (root / ru.HEALTH_LOG).read_text().splitlines()
            observed = json.loads(event)
            self.assertEqual((observed["component"], observed["phase"]), ("knowledge", "detected"))
            self.assertTrue(observed["code"].startswith("backend-unavailable-"))

    def test_governed_checkout_does_not_seed_replacement_authorities(self):
        with tempfile.TemporaryDirectory() as td, patch.object(ru, "omp_binary", return_value="native-omp"):
            base = Path(td).resolve()
            root, project = base / "profile", base / "checkout"
            project.mkdir()
            state = ru.install(root, ru.SOURCE)
            plan = project / "plan.json"
            plan.write_text('{"schema":1,"limits":{"cpu":1,"ram_mib":128,"agent":1},"tasks":[{"id":"bound"}]}')
            runtime = ru.SOURCE / ru.AGENT_PREFIX / ru.RUNNER
            subprocess.run([sys.executable, "-B", str(runtime / "tasks.py"), "--project", str(project), "submit", str(plan)],
                           check=True, capture_output=True, timeout=5)
            with closing(sqlite3.connect(project / ".ru-tasks" / "state.sqlite")) as db, db:
                db.execute("INSERT INTO settings VALUES('rpg_catalog',?)", (json.dumps("a" * 64),))
            with patch.object(Path, "cwd", return_value=project):
                _, env = ru.invocation(root, state, [])
            services = json.loads(env["OMP_RU_SERVICE_HEALTH"])
            self.assertEqual((services["network"], services["assets"]), ("unavailable", "unavailable"))
            self.assertFalse((root / "collaboration.sqlite").exists())
            self.assertFalse((root / "research-assets.sqlite").exists())

    def test_unenrolled_checkout_cannot_reseed_registry_for_existing_catalog(self):
        with tempfile.TemporaryDirectory() as td, patch.object(ru, "omp_binary", return_value="native-omp"):
            base = Path(td).resolve()
            root, owner, newcomer = base / "profile", base / "project-a", base / "project-b"
            owner.mkdir()
            newcomer.mkdir()
            state = ru.install(root, ru.SOURCE)
            runtime = root / "versions" / state["active"] / ru.AGENT_PREFIX / ru.RUNNER
            registry, catalog = root / "collaboration.sqlite", root / "research-assets.sqlite"
            scopes = {"network"}
            prepared = ru.service_preflight(root, runtime, state["active"], owner, scopes, prepare=True)
            self.assertEqual((prepared["network"], prepared["assets"]), ("ready", "ready"))
            original = catalog.read_bytes()
            saved_registry = registry.rename(root / "saved-registry.sqlite")
            diagnostic = ru.service_preflight(root, runtime, state["active"], newcomer, scopes, prepare=False)
            self.assertEqual((diagnostic["network"], diagnostic["assets"]), ("unavailable", "unavailable"))
            with patch.object(Path, "cwd", return_value=newcomer):
                _, env = ru.invocation(root, state, [])
            self.assertEqual(env["OMP_RU_NETWORK_STATUS"], "unavailable")
            self.assertNotIn("OMP_RU_NETWORK_DB", env)
            enroll = subprocess.run([sys.executable, "-B", str(runtime / "research_network.py"), "--db", str(registry),
                                     "--project", str(newcomer), "enroll", "beta"], capture_output=True, timeout=5)
            self.assertEqual(enroll.returncode, 2)
            self.assertIn(b"research asset catalog exists", enroll.stderr)
            self.assertFalse(registry.exists())
            self.assertEqual(catalog.read_bytes(), original)
            saved_registry.rename(registry)
            restored = ru.service_preflight(root, runtime, state["active"], newcomer, scopes, prepare=True)
            self.assertEqual((restored["network"], restored["assets"]), ("ready", "ready"))

    def test_version_switch_rollback_uninstall_never_import_private_state(self):
        with tempfile.TemporaryDirectory(prefix="Research Ultra 测试 ") as td:
            root = Path(td).resolve() / "private"
            later = Path(td).resolve() / "candidate"
            old = ru.release(ru.SOURCE)
            tag = old["id"]
            with patch.object(ru, "omp_binary", return_value="approved-native-binary"):
                self.assertEqual(ru.install(root, ru.SOURCE)["active"], tag)
                personal = ru.profile(root)
                (personal / "models.yml").write_text("local-only-catalog\n", encoding="utf-8")
                (personal / "config.yml").write_text("operator-only\n", encoding="utf-8")
                (personal / "private-notes.txt").write_text("private observation\n", encoding="utf-8")
                for name, data in ru.bundle(ru.SOURCE, old).items():
                    dest = later / name
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    dest.write_bytes(data)
                new = {**old, "id": "99.0.0"}
                (later / "release.json").write_text(json.dumps(new), encoding="utf-8")
                (later / "assets" / "agent" / "WATCHDOG.yml").write_text("advisors: []\n", encoding="utf-8")
                state = ru.install(root, later)
                self.assertEqual(state, {"active": "99.0.0", "previous": tag})
                self.assertEqual((personal / "WATCHDOG.yml").read_text(), "advisors: []\n")
                self.assertEqual((personal / "models.yml").read_text(), "local-only-catalog\n")
                state = ru.switch(root, state, state["previous"])
                self.assertEqual(state["active"], tag)
                self.assertIn("Research Reviewer", (personal / "WATCHDOG.yml").read_text())
                (personal / "WATCHDOG.yml").write_text("unsaved customization note\n")
                with self.assertRaisesRegex(ru.ReleaseError, "drift"):
                    ru.switch(root, state, None)
                self.assertEqual((personal / "WATCHDOG.yml").read_text(), "unsaved customization note\n")
                (personal / "WATCHDOG.yml").write_bytes((ru.SOURCE / "assets" / "agent" / "WATCHDOG.yml").read_bytes())
                self.assertIsNone(ru.switch(root, state, None)["active"])
                self.assertFalse((personal / "WATCHDOG.yml").exists())
                self.assertEqual((personal / "config.yml").read_text(), "operator-only\n")
                self.assertEqual((personal / "private-notes.txt").read_text(), "private observation\n")
                self.assertNotIn("private-notes.txt", str(ru.export_names(old)))

    def test_no_ambient_profile_or_broker_is_selected(self):
        with tempfile.TemporaryDirectory() as td, patch.dict(os.environ, {
            "PI_CONFIG_FILES": "foreign.yml", "OMP_AUTH_BROKER_TOKEN": "foreign-token", "OMP_PROFILE": "other",
            "PIXEL_API_KEY": "personal-env-only", "OMP_CLM_MANIFEST": "unexpected.json",
            "OMP_RESEARCH_CARRY_PLAN": "ambient.json",
        }):
            root = Path(td).resolve()
            env = ru.environment(root)
            self.assertEqual(env["OMP_PROFILE"], "default")
            self.assertEqual(Path(env["PI_CODING_AGENT_DIR"]), ru.profile(root))
            self.assertNotIn("PI_CONFIG_FILES", env)
            self.assertNotIn("OMP_AUTH_BROKER_TOKEN", env)
            self.assertNotIn("OMP_CLM_MANIFEST", env)
            self.assertNotIn("OMP_RESEARCH_CARRY_PLAN", env)
            self.assertEqual(env["PIXEL_API_KEY"], "personal-env-only")

    def test_dashboard_respects_native_launch_modes(self):
        with tempfile.TemporaryDirectory() as directory, patch.object(ru, "omp_binary", return_value="native-omp"):
            root = Path(directory).resolve()
            state = ru.install(root, ru.SOURCE)
            center = str(root / "versions" / state["active"] / "assets/agent/research-ultra/control_center.ts")
            collaboration = str(root / "versions" / state["active"] / "assets/agent/research-ultra/research_collaboration.ts")
            todo = str(root / "versions" / state["active"] / "assets/agent/research-ultra/ru_todo.yml")
            impact = str(root / "versions" / state["active"] / "assets/agent/research-ultra/research_impact_runtime.ts")
            bank = root / "collaboration.sqlite"
            _, env = ru.invocation(root, state, [], network=False)
            self.assertNotIn("OMP_RU_NETWORK_DB", env)
            self.assertFalse(bank.exists())
            for args in (["--no-tools"], ["--no-extensions"], ["--trusted-extension", "observer.ts"],
                         ["--trusted-extension=observer.ts"], ["-p", "--mode=json"], ["--print"], ["--mode", "rpc"],
                         ["--mode=rpc-ui"], [], ["--no-skills", "--no-session"]):
                with self.subTest(args=args):
                    call, env = ru.invocation(root, state, args)
                    enabled = not args or args[0] == "--no-skills"
                    self.assertEqual(center in call, enabled)
                    self.assertEqual("--ru-shared-todo-dock" in call, enabled)
                    self.assertEqual(collaboration in call, enabled)
                    self.assertEqual(todo in call, enabled)
                    self.assertEqual(env.get("OMP_RU_EXCLUSIVE_TODO"), "1" if enabled else None)
                    self.assertEqual(impact in call, enabled)
                    self.assertEqual("OMP_RU_IMPACT_DB" in env, enabled)
                    self.assertEqual("OMP_RU_NETWORK_DB" in env, enabled)
                    self.assertEqual(bank.is_file(), enabled)
                    self.assertEqual(env.get("OMP_RU_RELEASE"), state["active"] if enabled else None)
            call, env = ru.invocation(root, state, [], control_center=False)
            self.assertIn(center, call)
            self.assertIn(todo, call)
            self.assertIn("--ru-shared-todo-dock", call)
            self.assertEqual(env["OMP_RU_TODO_ONLY"], "1")
            self.assertIn(impact, call)
            index = Path(env["OMP_RU_IMPACT_DB"])
            self.assertFalse(index.exists())
            sqlite3.connect(index).close()
            call, env = ru.invocation(root, state, [], observatory=False)
            self.assertNotIn(impact, call)
            self.assertNotIn("OMP_RU_IMPACT_DB", env)
            call, env = ru.invocation(root, state, [], project_tools=False)
            self.assertNotIn(collaboration, call)
            self.assertNotIn(todo, call)
            self.assertNotIn("OMP_RU_NETWORK_DB", env)
            self.assertNotIn("OMP_RU_PROJECT_ROOT", env)

    def test_launcher_binds_subdirectories_to_nearest_checkout_without_creating_tasks(self):
        with tempfile.TemporaryDirectory() as directory, patch.object(ru, "omp_binary", return_value="native-omp"):
            base = Path(directory).resolve()
            installed, checkout = base / "profile", base / "checkout"
            child = checkout / "src" / "notebooks"
            child.mkdir(parents=True)
            (checkout / ".git").mkdir()
            state = ru.install(installed, ru.SOURCE)
            with patch.object(Path, "cwd", return_value=child):
                _, env = ru.invocation(installed, state, [])
            self.assertEqual(Path(env["OMP_RU_PROJECT_ROOT"]), checkout)
            self.assertEqual(Path(env["OMP_RU_CENTER_ROOT"]), checkout)
            self.assertEqual(Path(env["OMP_RU_PROJECT_CWD"]), child)
            self.assertFalse((checkout / ".ru-tasks").exists())

    def test_installed_tasks_resources_reports_cpu_capacity(self):
        with tempfile.TemporaryDirectory() as td:
            home = Path(td).resolve()
            root = home / "profile"
            with patch.object(ru, "omp_binary", return_value="native-omp"):
                ru.install(root, ru.SOURCE)
            command = [sys.executable, "-B", str(ru.SOURCE / "research_ultra.py"), "--root", str(root),
                       "tasks", "resources", "--gpu-diagnostics"]
            env = {**os.environ, "HOME": str(home), "USERPROFILE": str(home)}
            result = subprocess.run(command, cwd=home, env=env, capture_output=True, text=True, timeout=10)
            self.assertEqual(result.returncode, 0, result.stderr)
            self.assertGreaterEqual(json.loads(result.stdout)["host"]["cpu"], 1)

    def test_audit_reads_selected_profile_never_legacy_by_accident(self):
        with tempfile.TemporaryDirectory(prefix="Research Ultra 统计 ") as directory:
            home = Path(directory).resolve()
            root = home / "portable"
            selected = root / "omp" / "stats.db"
            legacy = home / ".omp" / "stats.db"
            for file, count in ((selected, 2), (legacy, 7)):
                file.parent.mkdir(parents=True)
                with sqlite3.connect(file) as db:
                    db.executescript("""
                        CREATE TABLE messages(id INTEGER,session_file TEXT,entry_id TEXT,provider TEXT,model TEXT,
                          agent_type TEXT,purpose TEXT,timestamp INTEGER,stop_reason TEXT,input_tokens INTEGER,
                          cache_read_tokens INTEGER,cache_write_tokens INTEGER,output_tokens INTEGER,cost_total REAL,
                          cost_unpriced INTEGER,service_tier TEXT);
                        CREATE TABLE tool_calls(session_file TEXT,entry_id TEXT,provider TEXT,model TEXT,
                          agent_type TEXT,timestamp INTEGER,tool_name TEXT,args_chars INTEGER,result_chars INTEGER,is_error INTEGER);
                    """)
                    db.executemany("INSERT INTO messages VALUES (?, 'test', 'x', 'pixel', 'gpt-6.2-sol', 'main', NULL, ?,"
                                   " 'stop', 100, 0, 0, 5, 0, 0, NULL)", [(i, i) for i in range(1, count + 1)])
                    if file == selected:
                        db.execute("UPDATE messages SET model='gpt-6.2-astra' WHERE id=2")
                db.close()

            current = ru.store_release(root, ru.SOURCE)
            state = ru.switch(root, ru.state_at(root), current["id"])
            prior_tree = home / "older-bundle"
            for name, data in ru.bundle(ru.SOURCE, current).items():
                dest = prior_tree / name
                dest.parent.mkdir(parents=True, exist_ok=True)
                dest.write_bytes(data)
            # Model a previous auditor that only supported Sol and did not ship extra files.
            prior = {k: v for k, v in current.items() if k not in {"extras", "skill_resources"}} | {"id": "0.0.1"}
            (prior_tree / "release.json").write_text(json.dumps(prior), encoding="utf-8")
            old_script = prior_tree / "assets" / "agent" / "research-ultra" / "cache_audit.py"
            old_text = old_script.read_text(encoding="utf-8").replace(
                "models = \"provider='pixel' AND model IN ('gpt-6.2-sol','gpt-6.2-astra')\"",
                "models = \"provider='pixel' AND model='gpt-6.2-sol'\"")
            old_script.write_text(old_text, encoding="utf-8")
            ru.store_release(root, prior_tree)
            state = ru.switch(root, state, prior["id"])
            state = ru.switch(root, state, current["id"])

            env = {**os.environ, "HOME": str(home), "USERPROFILE": str(home)}
            env.pop("OMP_RESEARCH_STATS_DB", None)
            python = [sys.executable, "-B"]
            direct = [*python, str(ru.SOURCE / "assets" / "agent" / "research-ultra" / "cache_audit.py"), "lifecycle"]
            manager = [*python, str(ru.SOURCE / "research_ultra.py"), "--root"]
            scoped = [*manager, str(root), "audit", "lifecycle"]
            for command, count in ((scoped, 2), ([*scoped, "--db", str(legacy)], 7)):
                result = subprocess.run(command, capture_output=True, text=True, timeout=5, check=True,
                                        env={**env, "OMP_RESEARCH_STATS_DB": str(legacy)})
                self.assertEqual(sum(row["records"] for row in json.loads(result.stdout)["request_groups"]), count)
            ru.switch(root, state, state["previous"])
            rolled_back = subprocess.run(scoped, capture_output=True, text=True, timeout=5, check=True, env=env)
            [row] = json.loads(rolled_back.stdout)["request_groups"]
            self.assertEqual((row["model"], row["records"]), ("gpt-6.2-sol", 1))
            unresolved = subprocess.run(direct, capture_output=True, text=True, timeout=5, env=env)
            self.assertEqual(unresolved.returncode, 2)
            self.assertIn("supply --db", unresolved.stderr)
            selected.unlink()
            absent = subprocess.run(scoped, capture_output=True, text=True, timeout=5, env=env)
            self.assertEqual(absent.returncode, 2)
            self.assertIn("no indexed stats.db", absent.stderr)
            self.assertFalse(selected.exists())
            inactive = subprocess.run([*manager, str(home / "empty"), "audit", "lifecycle"],
                                      capture_output=True, text=True, timeout=5, env=env)
            self.assertEqual(inactive.returncode, 2)
            self.assertIn("No active release", inactive.stderr)
            self.assertFalse((home / "empty").exists())

    def test_unsupported_interpreter_does_not_create_an_installation(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td) / "must-not-be-created"
            stderr = StringIO()
            with patch.object(ru.sys, "version_info", (3, 11)), redirect_stderr(stderr):
                self.assertEqual(ru.main(["--root", str(root), "install"]), 2)
            self.assertIn("Python 3.12", stderr.getvalue())
            self.assertFalse(root.exists())
