"""Local command, authorization, recovery, telemetry and matched-policy acceptance."""

import gzip
from contextlib import ExitStack, closing, nullcontext
from concurrent.futures import ThreadPoolExecutor
import hashlib
import json
import os
import sqlite3
import re
import subprocess
import sys
import tempfile
import time
from threading import Event
import unittest
from pathlib import Path
from unittest.mock import patch

SOURCE = Path(__file__).resolve().parents[1]
TOOLS = SOURCE / "assets/agent/research-ultra"
PAYLOAD = SOURCE / "tests/task_payload.py"
sys.path.insert(0, str(TOOLS))
from gpu_telemetry import admission_devices, collect_gpu, new_frame
from harness_operations import KEY as HARNESS_KEY
from task_events import Events
from task_schedule import GPU_BENCHMARK, GPU_LOAD, GPU_RESERVED, GPU_STALE, GPU_TELEMETRY, Supply, gpu_blocker
from task_protocol import EVENT_SIGNAL, Store, TaskError, bindings, fingerprint, json_text, sha256
from tasks import Attempt, Scheduler, atomic, external, publish
from training_telemetry import TrainingRecorder

from task_process import host_capacity
from workstation_queue import IO_POOLS, Workstation, change_task_queue, database, queue_status, transaction
from run import gpu_lease

class Workflow(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, {key: "" for key in ("OMP_RU_KNOWLEDGE_DB", "OMP_RU_NETWORK_DB",
                                                                      "OMP_RU_ASSETS_DB", "OMP_RU_ASSETS_NETWORK")}))
        temp = tempfile.TemporaryDirectory(prefix="ru work 测试 ")
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        self.project = self.root / "work"
        self.project.mkdir()
        self.home = self.root / "home"
        self.home.mkdir()
        self.env = {**os.environ, "HOME": str(self.home), "USERPROFILE": str(self.home), "PIXEL_API_KEY": "offline-fixture-key"}
        self.caps = {"cpu": 2, "ram_mib": 256, "io": 1, "agent": 1}
        self.plan = self.root / "plan.json"
        self.project.joinpath("input.dat").write_text("1 3 7 12", encoding="ascii")
        self.gpus = {}

    def program(self, *args, project=None):
        return [sys.executable, "-B", str(TOOLS / "tasks.py"), "--project", str(project or self.project), *args]

    def call(self, *args, code=0, request=None):
        value = subprocess.run(self.program(*args), env=self.env, capture_output=True, text=True, timeout=12,
                               input=json.dumps(request) if request is not None else None)
        self.assertEqual(value.returncode, code, value.stdout + value.stderr)
        return json.loads(value.stdout) if value.stdout else value.stderr

    def record(self, *tasks, code=0):
        self.plan.write_text(json.dumps({"schema": 1, "limits": self.caps, "gpus": self.gpus, "tasks": tasks}), encoding="utf-8")
        return self.call("submit", str(self.plan), code=code)

    def task(self, name, op, *params, **extra):
        return {"id": name, "kind": op, "argv": [sys.executable, "-B", str(PAYLOAD), op, name + ".out", *params], "timeout": 7,
                "resources": {"cpu": 1, "ram_mib": 48}, "artifacts": [name + ".out"], **extra}

    def frozen(self):
        return {"input.dat": sha256(self.project / "input.dat")}

    def rows(self):
        return {r["id"]: r for r in self.call("status")["tasks"]}

    def oracle(self):
        return 1 + 9 + 49 + 144

    def test_event_signal_only_for_committed_audit_rows(self):
        replace = os.replace
        with Store(self.project, create=True) as store:
            signal = store.base / EVENT_SIGNAL

            def publish_hint(source, destination):
                self.assertEqual(destination, signal)
                self.assertFalse(store.db.in_transaction)
                with Store(self.project, read_only=True) as reader:
                    self.assertEqual(reader.db.execute("SELECT count(*) FROM events").fetchone()[0], 2)
                replace(source, destination)

            with patch("task_protocol.os.replace", side_effect=publish_hint) as notify:
                with self.assertRaises(sqlite3.IntegrityError):
                    with store.tx():
                        store.db.execute("CREATE TABLE must_commit(event INTEGER REFERENCES events(seq) DEFERRABLE INITIALLY DEFERRED)")
                        store.event(None, "uncommittable")
                        store.db.execute("INSERT INTO must_commit VALUES(999)")
                notify.assert_not_called()
                self.assertFalse(signal.exists())
                with store.tx():
                    store.event(None, "first")
                    with self.assertRaisesRegex(TaskError, "nested"):
                        with store.tx():
                            self.fail("nested transaction started")
                    store.event(None, "second")
                    self.assertFalse(signal.exists())
                notify.assert_called_once()
                self.assertTrue(signal.is_file())
                with self.assertRaisesRegex(RuntimeError, "abort"):
                    with store.tx():
                        store.event(None, "aborted")
                        raise RuntimeError("abort")
                with store.tx():
                    store.db.execute("SAVEPOINT sample")
                    store.event(None, "discarded")
                    store.db.execute("ROLLBACK TO sample")
                    store.db.execute("RELEASE sample")
                    store.set("observation", {"at": 1})
                notify.assert_called_once()
        signal.unlink()
        self.assertEqual(self.call("status")["observation"], {"at": 1})
        self.assertFalse(signal.exists())

    def test_collaboration_send_survives_unavailable_signal(self):
        main = {"session": "main", "root": "main", "native": "Lead", "role": "main", "depth": 0}
        peer = {"session": "peer", "root": "main", "native": "Peer", "parent": "Lead", "role": "research-collaborator", "depth": 1}

        def collaborate(origin, action, **data):
            return self.call("collaborate", request={"origin": origin, "action": action, "data": data})

        collaborate(main, "join")
        member = next(row for row in collaborate(peer, "join")["members"] if row["native"] == "Peer")
        signal = self.project / ".ru-tasks" / EVENT_SIGNAL
        signal.unlink()
        signal.mkdir()  # Replacing a directory with a file fails after the ledger commits.
        command = {"to": member["id"], "key": "one-message", "text": "Review the control."}
        sent = collaborate(main, "send", **command)
        self.assertEqual(sent["notification"], "degraded")
        self.assertFalse(sent["duplicate"])
        duplicate = collaborate(main, "send", **command)
        self.assertTrue(duplicate["duplicate"])
        self.assertNotIn("notification", duplicate)
        self.assertEqual(collaborate(peer, "inbox_tip"), {"latest": sent["message"]})
        with Store(self.project, read_only=True) as store:
            self.assertEqual(store.db.execute("SELECT count(*) FROM events WHERE name='message_committed'").fetchone()[0], 1)
            self.assertEqual(list(store.base.glob(".event-signal-*")), [])

    def test_dag_parallel_science_gate_revocation_and_reuse(self):
        stage = self.task("sum", "total", "input.dat", ".38", inputs=self.frozen(), expected=2)
        independent = self.task("zip", "zip", "input.dat", ".55", inputs=self.frozen(), expected=1)
        look = self.task("branch", "scale", "sum.out", deps=[{"task": "sum", "require": "acceptance"}])
        self.record(stage, independent, look)
        self.assertEqual(self.call("run")["admitted"], 0)
        self.call("approve", "sum", "zip", "branch")
        result = self.call("run")
        self.assertEqual(result["states"], {"sum": "succeeded", "zip": "succeeded"})
        rows = self.rows()
        self.assertLess(max(rows[n]["started"] for n in ("sum", "zip")), min(rows[n]["stopped"] for n in ("sum", "zip")))
        self.assertEqual(int((self.project / "sum.out").read_text()), self.oracle())
        self.assertEqual(gzip.decompress((self.project / "zip.out").read_bytes()), (self.project / "input.dat").read_bytes())
        self.assertIn("not signed", rows["branch"]["reason"])
        self.assertEqual(rows["sum"]["telemetry"]["phases"][-1]["phase"], "reduce")
        (self.project / "review.txt").write_text("independent integer oracle: 203", encoding="ascii")
        self.call("attest", "sum", "acceptance", "review.txt")
        self.assertEqual(self.call("run", "--until", "branch")["targets"], {"branch": "succeeded"})
        self.assertEqual(int((self.project / "branch.out").read_text()), 2 * self.oracle())
        self.assertEqual(self.record(stage, independent, look), {"registered": []})
        self.assertEqual(self.call("run")["admitted"], 0)
        self.call("revoke", "sum", "acceptance")
        new = self.task("child", "scale", "branch.out", deps=[{"task": "branch", "require": "artifact", "path": "branch.out"}])
        self.record(new)
        self.call("approve", "child")
        self.assertEqual(self.call("run")["admitted"], 0)
        self.assertIn("revoked", self.rows()["child"]["reason"])
        self.call("attest", "sum", "acceptance", "review.txt")
        self.assertEqual(self.call("run")["admitted"], 0)
        self.assertIn("lineage changed", self.rows()["child"]["reason"])
        self.assertFalse((self.project / "child.out").exists())

    def test_training_mode_runs_normal_argv_and_retains_failed_progress(self):
        script = ("from training_telemetry import TrainingRecorder; "
                  "TrainingRecorder(rank=0).record(199, total=200, split='validation', "
                  "metrics={'loss': (0, 'nats/token'), 'accuracy': (0, 'ratio')}); "
                  "raise SystemExit(7)")
        self.record({"id": "training", "argv": [sys.executable, "-B", "-c", script],
                     "resources": {"cpu": 1, "ram_mib": 48}, "telemetry": "training"})
        self.call("approve", "training")
        self.call("run", "--queued", "--until", "training", code=1)
        project = self.rows()["training"]
        wave, = self.call("queue")["waves"]
        queued, = wave["data"]["tasks"]
        self.assertEqual((project["state"], project["exit_code"]), ("failed", 7))
        self.assertIsNotNone(project["started"])
        for key in ("state", "ready", "started", "stopped", "exit_code", "telemetry_source", "telemetry"):
            self.assertEqual(project[key], queued[key])
        self.assertEqual(project["telemetry_source"], "training")
        self.assertEqual(project["telemetry"]["progress"],
                         {"done": 199, "total": 200, "unit": "optimizer steps", "eta_s": None})
        self.assertEqual(project["telemetry"]["metrics"]["validation/loss"]["value"], 0)

    def test_operational_harness_validates_and_reuses_gate_advice_without_dispatch(self):
        self.assertIn("no tasks registered", self.call("status", code=2))
        self.assertFalse((self.project / ".ru-tasks").exists())
        x = self.task("left", "total", "input.dat", "0", inputs=self.frozen())
        y = self.task("right", "total", "input.dat", "0", inputs=self.frozen())
        edges = [{"task": "left", "require": "acceptance"}, {"task": "right", "require": "decision"}]
        first = self.task("first", "scale", "left.out", deps=edges)
        second = self.task("second", "scale", "left.out", deps=edges)
        negative = self.task("one-gap", "scale", "left.out", deps=edges)
        self.record(x, y, first)
        self.assertEqual(self.call("status")["harness"]["state"], "awaiting_evidence")
        self.call("approve", "left", "right", "first")
        original = self.call("run", "--until", "first")
        self.assertEqual(original["targets"], {"first": "queued"})
        self.assertNotIn("harness", original)
        audit = self.call("audit")
        trial, = audit["harness"]["trials"]
        self.assertEqual(trial["outcome"], "retained")
        self.assertEqual(trial["baseline"], ["left", "acceptance"])
        self.assertEqual(trial["candidate"], [["left", "acceptance"], ["right", "decision"]])
        self.assertEqual(trial["oracle_count"], 2)
        events = {row["seq"]: row for row in audit["events"]}
        self.assertEqual((events[trial["block"]]["task"], events[trial["block"]]["data"]["reason"]),
                         ("first", "acceptance: left not signed or revoked"))
        self.assertEqual(events[trial["wave"]]["name"], "supervisor_stopped")
        self.assertFalse((self.project / "first.out").exists())
        self.call("run", "--until", "first")
        self.assertEqual(self.call("audit")["harness"]["trials"], [trial])

        mismatch = self.task("different-kind", "scale", "left.out", kind="different-kind", deps=edges)
        self.record(second, negative, mismatch)
        self.assertEqual(self.call("status")["harness"]["actions"], [])
        self.call("approve", "second", "different-kind")
        suggested = self.call("status")["harness"]
        self.assertEqual(suggested["actions"], [{"target": "second", "from_wave": trial["wave"],
                         "from_task": "first", "review_gates": trial["candidate"]}])
        self.assertEqual(len(suggested["trials"]), 1)
        native_tasks = self.call("status")["tasks"]
        # Match the full native snapshot; only the prior receipt is absent in the control.
        with Store(self.project) as db:
            saved = db.setting(HARNESS_KEY)
            db.db.execute("DELETE FROM settings WHERE key=?", (HARNESS_KEY,))
            try:
                cold = self.call("status")
                self.assertEqual(cold["harness"]["actions"], [])
                self.assertEqual(cold["tasks"], native_tasks)
            finally:
                db.set(HARNESS_KEY, saved)
        self.assertEqual(self.call("status")["harness"]["actions"], suggested["actions"])
        self.call("run", "--until", "second")
        reused = self.call("audit")["harness"]["trials"][-1]
        self.assertEqual((reused["outcome"], reused["from_wave"], reused["target"]), ("reused", trial["wave"], "second"))
        self.assertEqual(self.rows()["second"]["state"], "queued")

        (self.project / "review.txt").write_text("Independently computed square sum: 203", encoding="ascii")
        self.call("attest", "left", "acceptance", "review.txt")
        self.call("approve", "one-gap")
        self.call("revoke", "left", "acceptance")
        self.assertEqual([action["target"] for action in self.call("status")["harness"]["actions"]], ["second", "one-gap"])
        self.call("attest", "left", "acceptance", "review.txt")
        self.assertEqual(self.call("status")["harness"]["actions"], [])
        self.call("run", "--until", "one-gap")
        no_gain = self.call("audit")["harness"]["trials"][-1]
        self.assertEqual(no_gain["outcome"], "no_gain")
        self.call("attest", "right", "decision", "review.txt")
        self.assertEqual(self.call("run", "--until", "second")["targets"], {"second": "succeeded"})
        expected = 2 * self.oracle()
        self.assertEqual(int((self.project / "second.out").read_text()), expected)
        (self.project / "second-review.txt").write_text(f"Independent result: {expected}", encoding="ascii")
        self.call("attest", "second", "acceptance", "second-review.txt")
        self.assertEqual(self.call("status")["harness"]["actions"], [])
        self.assertEqual([row["outcome"] for row in self.call("status")["harness"]["trials"]], ["retained", "reused", "no_gain"])

        copy = self.root / "other" / ".ru-tasks"
        copy.mkdir(parents=True)
        with Store(self.project) as source, closing(sqlite3.connect(copy / "state.sqlite")) as dest:
            source.db.backup(dest)
        foreign = subprocess.run(self.program("status", project=copy.parent), env=self.env, capture_output=True, text=True, check=True, timeout=6)
        self.assertEqual(json.loads(foreign.stdout)["harness"], {"state": "observer_unavailable", "trials": [], "actions": [], "discarded": 0})

    def test_input_drift_cycle_and_DAG_extension(self):
        immutable = self.task("stale", "total", "input.dat", "0", inputs=self.frozen())
        self.record(immutable)
        self.call("approve", "stale")
        (self.project / "input.dat").write_text("8 3 7 12", encoding="ascii")
        self.assertEqual(self.call("run", code=1)["states"], {"stale": "invalid_evidence"})
        self.assertFalse((self.project / "stale.out").exists())
        a = self.task("a", "env", deps=[{"task": "b", "require": "execution"}])
        b = self.task("b", "env", deps=[{"task": "a", "require": "execution"}])
        self.assertIn("cycle", self.record(a, b, code=2))
        a.pop("deps")
        self.record(a, b)
        self.call("approve", "b", "a")
        self.assertEqual(self.call("run", "--until", "b")["states"], {"a": "succeeded", "b": "succeeded"})
        self.assertEqual((self.project / "b.out").read_text(), "[]")
        self.assertIn("different work", self.record({**b, "priority": 7}, code=2))

    def test_large_plan_and_cross_batch_dependency(self):
        tasks = [{"id": f"stage-{i:03d}"} for i in range(512)]
        tasks.append(self.task("stage-512", "env", deps=[{"task": "stage-000", "require": "execution"}]))
        self.assertEqual(self.record(*tasks), {"registered": [task["id"] for task in tasks]})

        followup = self.task("followup", "env",
                             deps=[{"task": "stage-512", "require": "artifact", "path": "stage-512.out"}])
        self.assertEqual(self.record(followup), {"registered": ["followup"]})
        self.assertIn("undeclared artifact", self.record(
            {"id": "uncommitted"},
            {"id": "invalid", "deps": [{"task": "stage-512", "require": "artifact", "path": "missing.out"}]}, code=2))

        expected = {task["id"]: task.get("deps", []) for task in [*tasks, followup]}
        rows = self.call("status")["tasks"]
        self.assertEqual(len(rows), len(expected))
        self.assertEqual({row["id"]: row["deps"] for row in rows}, expected)

    def test_deep_completed_chain_keeps_lineage_checks(self):
        declarations = [{"id": "step-0"}, *(
            {"id": f"step-{i}", "deps": [{"task": f"step-{i - 1}", "require": "execution"}]}
            for i in range(1, 1101))]
        with Store(self.project, create=True) as store:
            store.submit({"schema": 1, "limits": self.caps, "tasks": declarations})
            rows = store.tasks()
            stamp = {}
            for i in range(1100):
                row = rows[f"step-{i}"]
                row.update(state="succeeded", result={"bindings": stamp})
                stamp = {json_text((row["id"], "execution", None)): fingerprint([row["digest"], row["result"], None])}
            leaf = rows["step-1100"]
            self.assertEqual(bindings(store, leaf, rows, {}), (stamp, None))
            rows["step-0"]["result"]["usage"] = {"adjusted": True}
            self.assertEqual(bindings(store, leaf, rows, {}), (None, "dependency lineage changed: step-1"))

    def test_external_evidence_and_checkpoint_failure_are_distinct(self):
        peer = {"id": "peer", "kind": "literature-review", "resources": {"agent": 1}, "artifacts": ["citations.txt"]}
        failure = self.task("fail", "crash", checkpoint="fail.out")
        analysis = self.task("after-peer", "env", deps=[{"task": "peer", "require": "decision"}])
        self.record(peer, failure, analysis)
        self.call("approve", "peer", "fail", "after-peer")
        self.call("adopt", "peer", "agent://review")
        self.assertEqual(self.call("run", code=1)["states"], {"fail": "failed"})
        self.assertEqual(self.rows()["fail"]["checkpoint"], "fail.out")
        (self.project / "citations.txt").write_text("Independent bibliography", encoding="ascii")
        self.assertEqual(self.call("finish-external", "peer")["state"], "succeeded")
        self.assertEqual(self.call("run")["admitted"], 0)
        self.call("attest", "peer", "decision", "citations.txt")
        self.assertEqual(self.call("run")["states"], {"after-peer": "succeeded"})

    @unittest.skipUnless(os.name == "nt", "Windows Job Object containment oracle")
    def test_timeout_and_crash_recovery_never_replay_or_leave_descendant(self):
        timeout = self.task("timeout", "child", timeout=1)
        self.record(timeout)
        self.call("approve", "timeout")
        self.assertEqual(self.call("run", code=1)["states"], {"timeout": "timeout"})
        self.assertFalse((self.project / "timeout.out").exists())
        crash = self.task("crash", "child", "9")
        safe = self.task("safe", "env")
        self.record(crash, safe)
        self.call("approve", "crash")
        proc = subprocess.Popen(self.program("run"), env=self.env, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        self.addCleanup(lambda: (proc.kill(), proc.wait()) if proc.poll() is None else None)
        end = time.monotonic() + 4
        with Store(self.project) as db:
            while not db.db.execute("SELECT 1 FROM events WHERE task='crash' AND name='spawned'").fetchone():
                self.assertIsNone(proc.poll(), "fixture supervisor stopped before dispatch")
                self.assertLess(time.monotonic(), end)
                time.sleep(.02)
        self.assertIn("another Research Ultra scheduler", self.call("run", code=2))
        proc.kill()
        proc.wait(timeout=4)
        self.assertIn("unconfirmed", self.call("run", code=2))
        self.assertEqual(self.call("recover", "--confirm-stopped")["interrupted_without_replay"], ["crash"])
        self.call("approve", "safe")
        self.assertEqual(self.call("run")["states"], {"safe": "succeeded"})
        self.assertFalse((self.project / "crash.out").exists())
        self.assertFalse((self.project / "timeout.out").exists())
        self.assertEqual(self.rows()["crash"]["state"], "interrupted")

    def start_wave(self, project, *tasks, priority=0, owner=None):
        targets = [value for task in tasks for value in ("--until", task)]
        env = self.env if owner is None else {**self.env, "OMP_RU_WAVE_OWNER": owner}
        proc = subprocess.Popen(self.program("run", "--queued", "--priority", str(priority), *targets, project=project),
                                env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        def stop():
            if proc.poll() is None:
                proc.kill()
            proc.communicate(timeout=4)
        self.addCleanup(stop)
        return proc

    def observe_wave(self, project, state, proc):
        end = time.monotonic() + 6
        while time.monotonic() < end:
            waves = self.call("queue")["waves"]
            matching = [wave for wave in waves if wave["project"] == str(project) and wave["state"] == state and wave["data"]["tasks"]]
            if matching:
                return matching[0]
            self.assertIsNone(proc.poll(), proc.communicate() if proc.poll() is not None else None)
            time.sleep(.04)
        self.fail(f"{project.name}: {state} not observed: {waves}")

    def completed_wave(self, proc, target, timeout=7):
        out, err = proc.communicate(timeout=timeout)
        self.assertEqual(proc.returncode, 0, out + err)
        result = json.loads(out)
        self.assertEqual(result["targets"], {target: "succeeded"})
        return result["workstation_job"]

    def work_interval(self, project, control, name, ticket):
        receipt = json.loads((control / f"{name}.interval.json").read_text(encoding="ascii"))
        self.assertEqual((receipt["task"], receipt["attempt"]), (name, f"{ticket}:{name}"))
        self.assertLess(receipt["start_ns"], receipt["stop_ns"])
        with Store(project, read_only=True) as store:
            spawned = store.db.execute("SELECT data FROM events WHERE task=? AND name='spawned'", (name,)).fetchall()
        self.assertEqual([json.loads(row[0])["attempt"] for row in spawned], [receipt["attempt"]])
        return receipt

    def test_queue_exposes_dispatching_after_reservation_and_before_process_start(self):
        self.record(self.task("next", "env"))
        self.call("approve", "next")
        entered, release = Event(), Event()
        work = Attempt.work

        def await_dispatch(attempt):
            entered.set()
            if not release.wait(5):
                raise TimeoutError("reservation was never observed")
            return work(attempt)

        def run_wave():
            with Store(self.project) as store, Workstation.join(store, ["next"], {"next"}, 0, None, None, atomic) as station:
                scheduler = Scheduler(store, None, "critical", None, ["next"])
                scheduler.station = station
                return scheduler.run()

        with (patch.dict(os.environ, HOME=str(self.home), USERPROFILE=str(self.home)),
              patch.object(Attempt, "work", await_dispatch), ThreadPoolExecutor(1) as pool):
            wave = pool.submit(run_wave)
            try:
                self.assertTrue(entered.wait(4))
                current, = queue_status()["waves"]
                pending, = current["data"]["tasks"]
                self.assertEqual(pending["admission"]["phase"], "dispatching")
                self.assertEqual(pending["admission"]["reason"]["code"], "reservation")
                self.assertIsNone(pending["started"])
                self.assertEqual(current["data"]["allocations"], [pending["allocation"]])
                ledger = self.rows()["next"]
                self.assertEqual(ledger["admission"]["phase"], "dispatching")
                self.assertIsNone(ledger["started"])
                self.assertFalse((self.project / "next.out").exists())
            finally:
                release.set()
            self.assertEqual(wave.result(timeout=5)["targets"], {"next": "succeeded"})
        self.assertEqual(sum(e["name"] == "spawned" for e in self.call("audit")["events"]), 1)

    def test_task_queue_controls_change_only_the_selected_pending_member(self):
        self.caps["cpu"] = 1
        lead, ordinary, raised, withdrawn = targets = ("lead", "ordinary", "raised", "drop")
        self.record(self.task(lead, "env", priority=40), self.task(ordinary, "env", priority=5),
                    self.task(raised, "env"), self.task(withdrawn, "env"))
        self.call("approve", *targets)
        with (patch.dict(os.environ, HOME=str(self.home), USERPROFILE=str(self.home)), Store(self.project) as store,
              Workstation.join(store, list(targets), set(targets), 40, "native-job", "session", atomic) as station,
              patch("tasks.wall", return_value=time.time())):
            scheduler = Scheduler(store, None, "critical", 0., list(targets))
            scheduler.station = station

            def admission_pass():
                rows = store.tasks()
                with transaction(station.db, reservation=True):
                    _, reasons = scheduler.admit(rows, None)
                scheduler._record_reasons(rows, reasons)
                return queue_status()["waves"][0]

            before = admission_pass()
            self.assertEqual(before["data"]["next_task"], ordinary)
            self.assertEqual(set(scheduler.pending), {lead})
            # Keep the real reservation at the pre-spawn boundary while evaluating the next offer.
            attempt = scheduler.pending.pop(lead)
            scheduler.active[lead] = (attempt, None)
            ledger = store.tasks()
            with self.assertRaisesRegex(TaskError, "no longer pending"):
                change_task_queue(station.ticket, lead, ledger[lead]["digest"])
            with self.assertRaisesRegex(TaskError, "digest changed"):
                change_task_queue(station.ticket, raised, ledger[ordinary]["digest"], priority=23)

            priority = change_task_queue(station.ticket, raised, ledger[raised]["digest"], priority=23)
            self.assertEqual(priority, {"id": station.ticket, "task": raised, "digest": ledger[raised]["digest"],
                                        "action": "priority", "state": "queued", "previous_priority": 0, "priority": 23})
            withdrawal = change_task_queue(station.ticket, withdrawn, ledger[withdrawn]["digest"])
            self.assertEqual((withdrawal["task"], withdrawal["state"]), (withdrawn, "withdrawn"))
            self.assertEqual(store.tasks(), ledger)

            # A publication using rows read before the control cannot resurrect the withdrawn member.
            station.publish(ledger, {lead: attempt})
            after = admission_pass()
            self.assertEqual(after["data"]["next_task"], raised)
            self.assertEqual(after["state"], "running")
            self.assertEqual(after["priority"], before["priority"])
            self.assertEqual(after["data"]["allocations"], before["data"]["allocations"])
            self.assertNotIn(withdrawn, after["data"]["scope"])
            rows = {row["id"]: row for row in after["data"]["tasks"]}
            self.assertEqual((rows[raised]["priority"], rows[ordinary]["priority"]), (23, 5))
            self.assertEqual(rows[withdrawn]["state"], "withdrawn")
            self.assertEqual(rows[withdrawn]["admission"]["phase"], "terminal")
            self.assertEqual(store.tasks()[lead], ledger[lead])
            self.assertEqual(store.tasks()[withdrawn], ledger[withdrawn])
            with Workstation.join(store, [withdrawn], {withdrawn}, 0, "later-job", "session", atomic) as later:
                self.assertNotEqual(later.ticket, station.ticket)
                self.assertEqual(later.data["tasks"][0]["digest"], ledger[withdrawn]["digest"])
                self.assertEqual(later.data["tasks"][0]["state"], "queued")
                with self.assertRaisesRegex(TaskError, "no longer pending"):
                    change_task_queue(station.ticket, withdrawn, ledger[withdrawn]["digest"], priority=10)

    def test_queue_reads_legacy_task_rows_and_stale_ownership_without_writing(self):
        station = self.home / ".research-ultra-workstation"
        now = time.time()
        data = json.dumps({"targets": ["a", "b"], "offer": None, "allocations": [],
                           "tasks": [{"id": "a", "state": "running", "started": now - 1},
                                     {"id": "b", "state": "queued", "reason": "awaiting task approval"}]})
        with database(station, write=True) as db:
            db.executemany("INSERT INTO waves VALUES(?,?,?,?,?,'running',0,?,?,?,?)",
                           [(ticket, str(self.project), "legacy", None, None, position, now - 15, at, data)
                            for position, (ticket, at) in enumerate((("fresh", now), ("stale", now - 7)), 1)])
            with patch.dict(os.environ, HOME=str(self.home), USERPROFILE=str(self.home)):
                fresh, expired = queue_status()["waves"]
            self.assertEqual(fresh["pending_rank"], 1)
            self.assertEqual([t["admission"]["phase"] for t in fresh["data"]["tasks"]], ["running", "blocked"])
            self.assertEqual([t["admission"]["phase"] for t in expired["data"]["tasks"]], ["reconcile", "reconcile"])
            self.assertEqual(expired["data"]["last_observed"], now - 7)
            self.assertEqual([row[0] for row in db.execute("SELECT data FROM waves ORDER BY position")], [data, data])

    def test_scheduler_survives_queue_lock_with_a_live_child(self):
        self.record(self.task("training", "barrier", timeout=8))
        self.call("approve", "training")
        locked, contended = Event(), Event()
        release = self.project / "release"
        artifact = self.project / "training.out"
        queue_db = self.home / ".research-ultra-workstation" / "queue-v1.sqlite"

        def run_wave():
            with Store(self.project) as store, Workstation.join(store, ["training"], {"training"}, 0, None, None, atomic) as station:
                scheduler = Scheduler(store, None, "critical", None, ["training"])
                scheduler.station = station
                station.db.execute("PRAGMA busy_timeout=0")
                begin_attempts = 0

                def trace(statement):
                    nonlocal begin_attempts
                    if statement == "BEGIN IMMEDIATE" and locked.is_set():
                        begin_attempts += 1
                        if begin_attempts == 2:
                            contended.set()

                station.db.set_trace_callback(trace)
                return scheduler.run()

        with (patch.dict(os.environ, HOME=str(self.home), USERPROFILE=str(self.home)),
              patch("tasks.RUN_TICK", .05), ThreadPoolExecutor(1) as pool):
            wave = pool.submit(run_wave)
            try:
                until = time.monotonic() + 4
                while not any(t["started"] and t["telemetry"] for w in queue_status()["waves"] for t in w["data"]["tasks"]):
                    if wave.done():
                        wave.result()
                        self.fail("scheduler exited before the child emitted its progress")
                    self.assertLess(time.monotonic(), until)
                    time.sleep(.02)
                with closing(sqlite3.connect(queue_db, isolation_level=None)) as writer:
                    writer.execute("BEGIN IMMEDIATE")
                    locked.set()
                    self.assertTrue(contended.wait(2), "scheduler never retried the contested writer")
                    release.touch()
                    until = time.monotonic() + 2
                    while not artifact.is_file():
                        self.assertLess(time.monotonic(), until, "owned child stopped while the queue writer was held")
                        time.sleep(.02)
            finally:
                release.touch()
            self.assertEqual(wave.result(timeout=4)["targets"], {"training": "succeeded"})
        self.assertEqual(self.call("queue")["waves"][0]["state"], "finished")
        self.assertEqual(artifact.read_text(encoding="ascii"), "released")
        events = self.call("audit")["events"]
        self.assertEqual([e["name"] for e in events if e["task"] == "training" and e["name"] in ("spawned", "succeeded", "interrupted")],
                         ["spawned", "succeeded"])

    def test_missing_workstation_queue_never_replaces_outstanding_owner(self):
        self.record(self.task("fresh", "env"))
        self.call("approve", "fresh")
        station = self.home / ".research-ultra-workstation"
        station.mkdir()
        owner = station / "owner.json"
        owner.write_bytes(b'{"queue":1}\n')
        self.assertIn("outstanding owner", self.call("queue", code=2))
        self.assertIn("outstanding owner", self.call("run", "--queued", "--until", "fresh", code=2))
        self.assertFalse((station / "queue-v1.sqlite").exists())
        self.assertEqual(owner.read_bytes(), b'{"queue":1}\n')
        self.assertEqual(self.rows()["fresh"]["state"], "queued")
        self.assertFalse((self.project / "fresh.out").exists())


    def test_workstation_priority_and_rank_control_next_cpu_dispatch(self):
        self.caps["cpu"] = host_capacity()["cpu"]
        projects = {}
        for name in ("holding", "normal", "urgent", "moved"):
            self.project = self.root / name
            self.project.mkdir()
            projects[name] = self.project
            self.record(self.task("same-id", "barrier" if name == "holding" else "env",
                                  resources={"cpu": self.caps["cpu"], "ram_mib": 48}, timeout=12))
            self.call("approve", "same-id")
        queue_db = self.home / ".research-ultra-workstation" / "queue-v1.sqlite"
        queue_db.parent.mkdir(exist_ok=True)
        sqlite3.connect(queue_db).close()
        self.assertEqual(self.call("queue")["waves"], [])
        running = self.start_wave(projects["holding"], "same-id")
        hold = self.observe_wave(projects["holding"], "running", running)
        self.assertIsNone(hold["pending_rank"])
        self.assertIn("with pending work", self.call("queue", "move", hold["id"], "down", code=2))
        workers = {}
        tickets = {}
        for name, priority in (("normal", 0), ("urgent", 90), ("moved", -50)):
            workers[name] = self.start_wave(projects[name], "same-id", priority=priority)
            tickets[name] = self.observe_wave(projects[name], "waiting", workers[name])["id"]
        def order():
            return [(wave["label"], wave["pending_rank"]) for wave in self.call("queue")["waves"] if wave["state"] == "waiting"]
        self.assertEqual(order(), [("urgent", 1), ("normal", 2), ("moved", 3)])
        changed = self.call("queue", "priority", tickets["normal"], "10", "--expected-rank", "2")
        self.assertEqual(changed, {"id": tickets["normal"], "action": "priority", "state": "waiting", "previous_rank": 2,
                                   "rank": 2, "previous_priority": 0, "priority": 10})
        moved = self.call("queue", "move", tickets["moved"], "top", "--expected-rank", "3")
        self.assertEqual((moved["action"], moved["previous_rank"], moved["rank"], moved["priority"]), ("top", 3, 1, -50))
        self.assertIn("rank changed", self.call("queue", "priority", tickets["moved"], "100", "--expected-rank", "3", code=2))
        self.assertIn("rank changed", self.call("queue", "move", tickets["moved"], "down", "--expected-rank", "3", code=2))
        self.assertEqual(self.call("queue", "move", tickets["urgent"], "bottom")["rank"], 3)
        self.assertEqual(order(), [("moved", 1), ("normal", 2), ("urgent", 3)])
        self.assertEqual({wave["label"]: wave["priority"] for wave in self.call("queue")["waves"] if wave["state"] == "waiting"},
                         {"normal": 10, "urgent": 90, "moved": -50})
        self.assertTrue(all(not (project / "same-id.out").exists() for project in projects.values()))
        (projects["holding"] / "release").touch()
        for proc in (running, *workers.values()):
            out, err = proc.communicate(timeout=9)
            self.assertEqual(proc.returncode, 0, out + err)
        intervals = {}
        for name, project in projects.items():
            with Store(project, read_only=True) as store:
                row = store.tasks()["same-id"]
                count = store.db.execute("SELECT count(*) FROM events WHERE task='same-id' AND name='spawned'").fetchone()[0]
            self.assertEqual(count, 1)
            self.assertTrue((project / "same-id.out").is_file())
            intervals[name] = (row["started"], row["stopped"])
        for previous, following in zip(("holding", "moved", "normal"), ("moved", "normal", "urgent")):
            self.assertLessEqual(intervals[previous][1], intervals[following][0])

    def test_workstation_top_precedes_running_waves_pending_task(self):
        self.caps["cpu"] = host_capacity()["cpu"]
        demand = {"cpu": self.caps["cpu"], "ram_mib": 48}
        first = self.project
        self.record(self.task("a1", "barrier", priority=1, resources=demand, timeout=15),
                    self.task("a2", "env", resources=demand))
        self.call("approve", "a1", "a2")
        self.project = self.root / "second"
        self.project.mkdir()
        self.record(self.task("b", "env", resources=demand))
        self.call("approve", "b")

        lead = self.start_wave(first, "a1", "a2")
        running = self.observe_wave(first, "running", lead)
        peer = self.start_wave(self.project, "b")
        waiting = self.observe_wave(self.project, "waiting", peer)
        moved = self.call("queue", "move", waiting["id"], "top")
        withdrawal = self.call("queue", "withdraw", running["id"], "--expected-rank", "2", code=2)
        after_move = self.observe_wave(first, "running", lead)
        self.assertEqual(after_move["data"]["allocations"], running["data"]["allocations"])
        self.assertFalse((first / "a1.out").exists())
        (first / "release").touch()
        for proc in (lead, peer):
            out, err = proc.communicate(timeout=8)
            self.assertEqual(proc.returncode, 0, out + err)

        spawned = []
        for project in (first, self.project):
            with Store(project, read_only=True) as store:
                spawned.extend((row["at"], row["task"]) for row in store.db.execute("SELECT at,task FROM events WHERE name='spawned'"))
        self.assertEqual([task for _, task in sorted(spawned)], ["a1", "b", "a2"])
        self.assertEqual((moved["previous_rank"], moved["rank"]), (2, 1))
        self.assertEqual(after_move["pending_rank"], 2)
        self.assertEqual(after_move["data"]["next_task"], "a2")
        self.assertIn("can be withdrawn", withdrawal)

    @unittest.skipUnless((os.process_cpu_count() or 1) > 1, "two logical CPU reservations required")
    def test_workstation_backfills_independent_checkout_while_watcher_is_running(self):
        self.record(self.task("hold", "barrier", timeout=12))
        self.call("approve", "hold")
        first = self.project
        worker = self.start_wave(first, "hold")
        wave = self.observe_wave(first, "running", worker)
        self.assertEqual(wave["data"]["allocations"][0]["resources"]["cpu"], 1)
        self.project = self.root / "second"
        self.project.mkdir()
        self.record(self.task("next", "env"))
        self.call("approve", "next")
        result = self.call("run", "--queued", "--until", "next")
        self.assertEqual(result["targets"], {"next": "succeeded"})
        self.assertFalse((first / "hold.out").exists())
        (first / "release").touch()
        out, err = worker.communicate(timeout=4)
        self.assertEqual(worker.returncode, 0, out + err)
        self.assertEqual(json.loads(out)["workstation_job"], wave["id"])

    @unittest.skipUnless((os.process_cpu_count() or 1) > 1, "two logical CPU reservations required")
    def test_named_workstation_io_serializes_only_the_matching_physical_pool(self):
        control = self.root / "control"
        control.mkdir()
        source = self.root / "input.txt"
        data = b"fixture work for the disk pool\n" * 1024
        source.write_bytes(data)
        station = self.home / ".research-ultra-workstation"
        station.mkdir()
        (station / IO_POOLS).write_text('{"io.nvme0":1}', encoding="ascii")
        self.caps["io.nvme0"] = 1
        projects = {}
        for name, needs, gate in (("hold", {"io": 1, "io.nvme0": 1}, ("release",)), ("same", {"io.nvme0": 1}, ()),
                                  ("local", {"io": 1}, ())):
            self.project = projects[name] = self.root / name
            self.project.mkdir()
            self.record(self.task(name, "cpu-compress", str(source), str(control), *gate, timeout=16,
                                  resources={"cpu": 1, "ram_mib": 48, **needs}))
            self.call("approve", name)
        first = self.start_wave(projects["hold"], "hold")
        try:
            live = self.observe_wave(projects["hold"], "running", first)
            started = time.monotonic() + 4
            while not (control / "hold.started").is_file():
                self.assertLess(time.monotonic(), started, "workstation reservation did not start CPU work")
                time.sleep(.02)
            second = self.start_wave(projects["same"], "same")
            deadline = time.monotonic() + 5
            while True:
                waiting = self.observe_wave(projects["same"], "waiting", second)
                task, = waiting["data"]["tasks"]
                if task["admission"]["reason"]["code"] == "resource_reserved":
                    break
                self.assertLess(time.monotonic(), deadline, waiting)
            self.assertEqual(task["admission"]["phase"], "blocked")
            self.assertEqual(task["admission"]["reason"]["pools"], ["io.nvme0"])
            self.assertIsNone(task["started"])
            local = self.completed_wave(self.start_wave(projects["local"], "local"), "local")
            self.assertFalse((projects["hold"] / "hold.out").exists())
            self.assertFalse((projects["same"] / "same.out").exists())
        finally:
            (control / "release").touch()
        main = self.completed_wave(first, "hold")
        shared = self.completed_wave(second, "same")
        self.assertEqual(main, live["id"])
        receipts = {name: self.work_interval(projects[name], control, name, ticket)
                    for name, ticket in (("hold", main), ("same", shared), ("local", local))}
        self.assertLessEqual(receipts["hold"]["stop_ns"], receipts["same"]["start_ns"])
        self.assertLess(max(receipts["hold"]["start_ns"], receipts["local"]["start_ns"]),
                        min(receipts["hold"]["stop_ns"], receipts["local"]["stop_ns"]))
        for name, receipt in receipts.items():
            self.assertGreater(receipt["compressions"], 0)
            self.assertEqual(gzip.decompress((projects[name] / f"{name}.out").read_bytes()), data)

    def test_equals_oracle_for_serial_fifo_and_critical(self):
        comparison = {}
        for policy in ("serial", "fifo", "critical"):
            self.project = self.root / policy
            self.project.mkdir()
            (self.project / "input.dat").write_text("1 3 7 12", encoding="ascii")
            tasks = (self.task("training", "train", ".12", expected=2, profile="linear-oracle"),
                     self.task("zip", "zip", "input.dat", ".42", expected=1, inputs=self.frozen()),
                     self.task("reduce", "total", "input.dat", ".17", expected=1, inputs=self.frozen(),
                               deps=[{"task": "training", "require": "artifact", "path": "training.out"}]))
            self.record(*tasks)
            self.call("approve", *(job["id"] for job in tasks))
            stats = self.call("run", "--policy", policy)
            rows = self.rows()
            self.assertEqual(stats["counts"], {"succeeded": 3})
            self.assertEqual(float((self.project / "training.out").read_text()), 2.8125)
            self.assertEqual(int((self.project / "reduce.out").read_text()), self.oracle())
            self.assertEqual(gzip.decompress((self.project / "zip.out").read_bytes()), b"1 3 7 12")
            self.assertEqual(rows["training"]["telemetry"]["metrics"]["loss"]["trend"], [9, 2.25, .5625, .140625])
            first, zipped = rows["training"], rows["zip"]
            self.assertEqual(zipped["started"] < first["stopped"], policy != "serial")
            self.assertGreaterEqual(rows["reduce"]["started"], first["stopped"])
            comparison[policy] = {"makespan_s": round(stats["wall_s"], 4), "admission_ms": round(stats["admission_s"] * 1000, 2),
                                  "projection_ms": round(stats["view_s"] * 1000, 2), "accepted": 3,
                                  "wait_s": round(sum(row["started"] - row["ready"] for row in rows.values()), 4),
                                  "cpu_s": round(sum((row["usage"] or {}).get("cpu_s", 0) for row in rows.values()), 4) if os.name == "nt" else None}
        print("RU_POLICY_COMPARISON", json.dumps(comparison))

    @staticmethod
    def observed_gpu(uuid, roster="ok", *, processes=(), free_mib=4096):
        frame = new_frame()
        frame["queries"].update(device={"state": "ok"}, compute={"state": roster}, processes={"state": "ok"})
        frame["gpus"][uuid] = {"index": 255, "busy_pct": 0, "memory_busy_pct": 0, "free_mib": free_mib, "total_mib": 4096,
                               "process_state": "ok", "processes": list(processes)}
        return frame

    def test_unknown_gpu_roster_leaves_job_queued_and_cpu_runs(self):
        uuid = "gpu-00000000-0000-0000-0000-000000000001"
        self.caps["cpu"] = 1
        self.gpus = {uuid: {"vram_mib": 512, "slots": 1}}
        self.record(self.task("gpu", "env", gpu={"vram_mib": 128}, priority=10), self.task("cpu", "env"))
        self.call("approve", "gpu", "cpu")
        reading = self.observed_gpu(uuid, "partial")
        reading["gpus"][uuid]["idle_samples"] = 2
        with patch("tasks.collect_gpu", return_value=reading), Store(self.project) as store:
            result = Scheduler(store, self.root / "owner.json", "critical", 0, []).run()
        self.assertEqual(result["counts"], {"queued": 1, "succeeded": 1})
        self.assertEqual(self.rows()["gpu"]["reason"], GPU_TELEMETRY)
        self.assertFalse((self.project / "gpu.out").exists())
        self.assertEqual((self.project / "cpu.out").read_text(), "[]")

    @unittest.skipUnless((os.process_cpu_count() or 1) > 1, "two logical CPU reservations required to prove planner compatibility")
    def test_unassessed_and_stale_gpu_waves_allow_independent_cpu_and_show_cause(self):
        uuid = "gpu-00000000-0000-0000-0000-000000000002"
        gpu_project = self.project
        self.gpus = {uuid: {"vram_mib": 512, "slots": 1}}
        self.record(self.task("gpu", "env", gpu={"vram_mib": 128}, priority=20))
        self.call("approve", "gpu")
        cpu_project = self.project = self.root / "cpu-project"
        self.project.mkdir()
        self.gpus = {}
        self.record(self.task("planning-cpu", "env"), self.task("expired-cpu", "env"))
        self.call("approve", "planning-cpu", "expired-cpu")
        with (patch.dict(os.environ, HOME=str(self.home), USERPROFILE=str(self.home)), Store(gpu_project) as store,
              Workstation.join(store, ["gpu"], {"gpu"}, 20, None, "gpu-owner", atomic) as station, ThreadPoolExecutor(1) as pool):
            # No admission pass has run on the higher-ranked wave. Its declared feeder resources fit alongside CPU.
            self.assertEqual(queue_status()["waves"][0]["data"]["planning"][0]["gpus"], [uuid])
            self.completed_wave(self.start_wave(cpu_project, "planning-cpu"), "planning-cpu")
            frame = self.observed_gpu(uuid)
            frame.update(started_mono=frame["started_mono"] - 60, started_at=frame["started_at"] - 60)
            scheduler = Scheduler(store, None, "critical", 0., ["gpu"])
            scheduler.station, scheduler.gpu_frame = station, frame
            rows = store.tasks()
            with transaction(station.db, reservation=True):
                _, reasons = scheduler.admit(rows, pool)
            scheduler._record_reasons(rows, reasons)
            snapshot = next(w for w in queue_status()["waves"] if w["id"] == station.ticket)
            task, = snapshot["data"]["tasks"]
            observed = task["admission"]
            self.assertEqual(observed["phase"], "blocked")
            self.assertEqual(observed["reason"], {"code": "gpu_telemetry", "message": GPU_TELEMETRY, "pools": [uuid]})
            self.assertEqual(observed["observation"]["gpu_state"], "stale")
            self.assertEqual(observed["observation"]["gpu_sample"], frame["id"])
            self.assertEqual(snapshot["data"]["offer"], [])
            self.completed_wave(self.start_wave(cpu_project, "expired-cpu"), "expired-cpu")
            self.assertFalse((gpu_project / "gpu.out").exists())
            self.assertEqual(store.db.execute("SELECT count(*) FROM events WHERE name='spawned'").fetchone()[0], 0)
        self.assertEqual((cpu_project / "planning-cpu.out").read_text(), "[]")
        self.assertEqual((cpu_project / "expired-cpu.out").read_text(), "[]")

    def test_repeated_gpu_blocker_preserves_the_same_observation_in_queue_and_work(self):
        uuid = "gpu-00000000-0000-0000-0000-000000000002"
        self.gpus = {uuid: {"vram_mib": 512, "slots": 1}}
        self.record(self.task("gpu", "env", gpu={"vram_mib": 128}))
        self.call("approve", "gpu")
        first, second = self.observed_gpu(uuid), self.observed_gpu(uuid)
        self.assertNotEqual(first["id"], second["id"])
        for frame in (first, second):
            frame["started_mono"] -= 60
            frame["started_at"] -= 60
        with (patch.dict(os.environ, HOME=str(self.home), USERPROFILE=str(self.home)), Store(self.project) as store,
              Workstation.join(store, ["gpu"], {"gpu"}, 0, None, None, atomic) as station):
            scheduler = Scheduler(store, None, "critical", 0., ["gpu"])
            scheduler.station = station
            now = time.time()
            observations = []
            for index, frame in enumerate((first, second, second)):
                scheduler.gpu_frame = frame
                rows = store.tasks()
                with patch("tasks.wall", return_value=now + index / 10), transaction(station.db, reservation=True):
                    _, reasons = scheduler.admit(rows, None)
                scheduler._record_reasons(rows, reasons)
                wave, = queue_status()["waves"]
                queue_task, = wave["data"]["tasks"]
                admission = queue_task["admission"]
                self.assertEqual(admission["reason"]["message"], GPU_TELEMETRY)
                self.assertEqual(admission["observation"]["gpu_state"], "stale")
                self.assertEqual(admission["observation"]["gpu_sample"], frame["id"])
                self.assertEqual(self.call("inspect", "gpu")["admission"], admission)
                publish(store, live=True)
                work_task, = json.loads((store.base / "view.json").read_bytes())["tasks"]
                self.assertEqual(work_task["admission"], admission)
                observations.append(admission["observation"])
            self.assertEqual(observations[1], observations[2])
            self.assertEqual(store.db.execute("SELECT count(*) FROM events WHERE name='blocked'").fetchone()[0], 1)

    def test_lost_roster_during_preflight_requeues_without_a_spawn(self):
        uuid = "gpu-00000000-0000-0000-0000-000000000001"
        self.gpus = {uuid: {"vram_mib": 512, "slots": 1}}
        self.record(self.task("gpu", "env", gpu={"vram_mib": 128}))
        self.call("approve", "gpu")
        frames = [self.observed_gpu(uuid, status) for status in ("ok", "timeout")]
        with (patch("tasks.collect_gpu", side_effect=frames), patch("tasks.gpu_lease", side_effect=lambda *_: nullcontext()),
              Store(self.project) as store):
            result = Scheduler(store, self.root / "owner.json", "critical", 0, []).run()
        self.assertEqual(result["counts"], {"queued": 1})
        names = [event["name"] for event in self.call("audit")["events"] if event["task"] == "gpu"]
        self.assertIn("gpu_deferred", names)
        self.assertNotIn("spawned", names)
        self.assertFalse((self.project / "gpu.out").exists())

    @unittest.skipUnless(os.name == "nt", "Windows Job Object containment oracle")
    def test_gpu_failure_drains_owned_child_and_rechecks_driver_before_next_spawn(self):
        uuid = "gpu-00000000-0000-0000-0000-000000000001"
        self.gpus = {uuid: {"vram_mib": 512, "slots": 1}}
        residual = {"pid": 42, "created": 1, "state": "stale"}
        failing = self.task("fails", "child", "0", "7", gpu={"vram_mib": 128}, priority=50)
        self.record(failing, self.task("next", "env", gpu={"vram_mib": 128}))
        self.call("approve", "fails", "next")
        after_exit = iter([{"processes": [residual]}, {"free_mib": 64}])

        def sample(*, since=0., fresh=False):
            return self.observed_gpu(uuid, **(next(after_exit, {}) if since else {}))

        with (patch.dict(os.environ, HOME=str(self.home), USERPROFILE=str(self.home)),
              patch("tasks.collect_gpu", side_effect=sample), patch("tasks.REUSE_S", .05),
              patch("tasks.gpu_lease", side_effect=lambda *_: nullcontext()), Store(self.project) as store):
            result = Scheduler(store, self.root / "owner.json", "critical", 2., ["fails", "next"]).run()
        self.assertEqual(result["targets"], {"fails": "failed", "next": "succeeded"})
        rows = self.rows()
        self.assertEqual(rows["fails"]["exit_code"], 7)
        self.assertFalse((self.project / "fails.out").exists())
        events = self.call("audit")["events"]
        stopped = next(e["seq"] for e in events if e["task"] == "fails" and e["name"] == "failed")
        spawned = next(e["seq"] for e in events if e["task"] == "next" and e["name"] == "spawned")
        self.assertEqual([e["data"]["reason"] for e in events if e["task"] == "next" and e["name"] == "blocked"
                          and stopped < e["seq"] < spawned and e["data"]["reason"] in (GPU_STALE, GPU_LOAD)], [GPU_STALE, GPU_LOAD])

    def test_concurrent_workstation_gpu_allocation_and_strict_backfill(self):
        uuid = "gpu-00000000-0000-0000-0000-000000000001"
        self.gpus = {uuid: {"vram_mib": 512, "slots": 1}}
        projects = {}
        quiet = Event()
        for name in ("benchmark", "train-a", "train-b"):
            self.project = projects[name] = self.root / name
            self.project.mkdir()
            request = {"vram_mib": 128, **({"strict": True} if name == "benchmark" else {})}
            self.record(self.task(name, "env" if name == "benchmark" else "barrier", gpu=request))
            self.call("approve", name)
        desktop = {"pid": 17, "created": 1, "state": "idle_context"}
        old_cache = []

        def sample(*, since=0., fresh=False):
            if old_cache and not since and not fresh:
                return old_cache[0]
            return self.observed_gpu(uuid, processes=[] if quiet.is_set() else [desktop])

        def run_wave(name, priority):
            with Store(projects[name]) as store:
                scheduler = Scheduler(store, None, "critical", 5., [name])
                with Workstation.join(store, [name], {name}, priority, None, None, atomic) as station:
                    scheduler.station = station
                    return scheduler.run()["targets"]

        def wait_for(predicate):
            until = time.monotonic() + 4
            while time.monotonic() < until:
                waves = {w["label"]: w for w in queue_status()["waves"] if w["data"]["tasks"]}
                if predicate(waves):
                    return waves
                time.sleep(.02)
            self.fail(str(waves))

        live_module = self.root / "fake" / "assets" / "agent" / "run.py"
        live_module.parent.mkdir(parents=True)
        with (patch.dict(os.environ, HOME=str(self.home), USERPROFILE=str(self.home)),
              patch("tasks.collect_gpu", side_effect=sample), patch("tasks.REUSE_S", .1),
              patch("run.__file__", str(live_module)), ThreadPoolExecutor(3) as pool):
            benchmark = pool.submit(run_wave, "benchmark", 100)
            def reason(waves, name):
                return waves.get(name, {}).get("data", {}).get("tasks", [{}])[0].get("reason")
            try:
                first = wait_for(lambda waves: reason(waves, "benchmark") == GPU_BENCHMARK)
                self.assertEqual(first["benchmark"]["data"]["offer"], [])
                a, b = (pool.submit(run_wave, name, 0) for name in ("train-a", "train-b"))
                waiting = wait_for(lambda waves: any(reason(waves, name) == GPU_RESERVED for name in ("train-a", "train-b")))
                active = [w for w in waiting.values() if w["state"] == "running"]
                self.assertEqual(len(active), 1)
                self.assertEqual(list(active[0]["data"]["allocations"][0]["gpus"]), [uuid])
                # A waiting wave must request a post-release observation even with cached foreign load.
                old_cache.append(self.observed_gpu(uuid, processes=[{"pid": 99, "created": 1, "state": "compute"}]))
            finally:
                for name in ("train-a", "train-b"):
                    (projects[name] / "release").touch()
            self.assertEqual(a.result(timeout=5), {"train-a": "succeeded"})
            self.assertEqual(b.result(timeout=5), {"train-b": "succeeded"})
            quiet.set()
            self.assertEqual(benchmark.result(timeout=5), {"benchmark": "succeeded"})
            with gpu_lease(uuid, 255):
                pass
        intervals = []
        for name, project in projects.items():
            with Store(project, read_only=True) as store:
                row = store.tasks()[name]
                intervals.append((row["started"], row["stopped"], name))
        intervals.sort()
        self.assertEqual(intervals[-1][2], "benchmark")
        self.assertTrue(all(a[1] <= b[0] for a, b in zip(intervals, intervals[1:])), intervals)

    def test_workstation_retires_disconnected_waiter_without_replaying_tasks(self):
        self.record(self.task("next", "env"))
        self.call("approve", "next")
        with patch.dict(os.environ, HOME=str(self.home), USERPROFILE=str(self.home)), Store(self.project) as store:
            with Workstation.join(store, ["next"], {"next"}, 0, None, None, atomic) as orphan:
                abandoned = orphan.ticket
        self.assertEqual(self.call("run", "--until", "next")["targets"], {"next": "succeeded"})
        wave = next(w for w in self.call("queue")["waves"] if w["id"] == abandoned)
        self.assertEqual(wave["state"], "withdrawn")
        self.assertEqual(sum(e["name"] == "spawned" for e in self.call("audit")["events"] if e["task"] == "next"), 1)

    def test_completed_external_handoff_cannot_leave_a_gpu_reservation(self):
        uuid = "gpu-00000000-0000-0000-0000-000000000001"
        self.gpus = {uuid: {"vram_mib": 512, "slots": 1}}
        external_project = self.project
        self.record({"id": "outside", "gpu": {"vram_mib": 128}})
        self.call("approve", "outside")
        self.call("adopt", "outside", "test-native-job", "--gpu", uuid)
        self.project = self.root / "managed"
        self.project.mkdir()
        self.record(self.task("next", "env", gpu={"vram_mib": 128}))
        self.call("approve", "next")
        with (patch.dict(os.environ, HOME=str(self.home), USERPROFILE=str(self.home)),
              patch("tasks.collect_gpu", side_effect=lambda **_: self.observed_gpu(uuid)),
              patch("tasks.gpu_lease", side_effect=lambda *_: nullcontext()), Store(self.project) as store):
            def run():
                with Workstation.join(store, ["next"], {"next"}, 0, None, None, atomic) as station:
                    scheduler = Scheduler(store, None, "critical", 0., ["next"])
                    scheduler.station = station
                    return scheduler.run()["targets"]
            self.assertEqual(run(), {"next": "queued"})
            self.assertEqual(store.tasks()["next"]["reason"], GPU_RESERVED)
            # Commit the project result at the crash boundary before deleting its global reservation.
            with Store(external_project) as outside:
                self.assertEqual(external(outside, "outside"), "succeeded")
            self.assertEqual(run(), {"next": "succeeded"})

    def native_cuda_waves(self, control, gpu_project, cpu_project, mode):
        from verify_unified_todo import Install, completion, db_rows, identity, responses, slash

        native = (Path.home() / ".bun/bin/omp.exe").resolve(strict=True)
        projects = {"gpu": gpu_project, "cpu": cpu_project}
        with responses(lambda serial, request: completion(serial, request["model"], 20)) as (url, failures), ExitStack() as stack:
            install = Install(control / "native", native, gpu_project, url, SOURCE)
            terminals = {task: stack.enter_context(install.terminal(task, cwd=project, launch_project=project))
                         for task, project in projects.items()}
            sessions = {task: identity(*term)["session"] for task, term in terminals.items()}
            self.assertNotEqual(sessions["cpu"], sessions["gpu"])
            ledger = {task: project / ".ru-tasks/state.sqlite" for task, project in projects.items()}
            jobs = {}
            for task, (terminal, _) in terminals.items():
                slash(terminal, f"/research run {task}", "registered with OMP")
                matches = re.findall(r"Workflow (ru-wave-[a-f0-9]{12}) registered with OMP", terminal.visible)
                self.assertEqual(len(matches), 1, terminal.visible)
                jobs[task] = matches[0]
                if task == "gpu" and mode == "serial":
                    terminal.wait(lambda: (control / "gpu.interval.json").is_file(), "CUDA work and synchronization completed", timeout=16)
            receipts = {}
            queue = Path(install.env["HOME"]) / ".research-ultra-workstation/queue-v1.sqlite"
            for task, (terminal, _) in terminals.items():
                terminal.wait(lambda: db_rows(ledger[task], "SELECT state FROM tasks WHERE id=?", (task,)) == [{"state": "succeeded"}],
                              f"native {task} wave completed", timeout=18)
                [row] = db_rows(ledger[task], "SELECT data FROM events WHERE task=? AND name='admitted'", (task,))
                admitted = json.loads(row["data"])
                [wave] = db_rows(queue, "SELECT owner,native_job,project FROM waves WHERE id=?", (admitted["workstation_job"],))
                self.assertEqual((wave["owner"], wave["native_job"], Path(wave["project"])), (sessions[task], jobs[task], projects[task]))
                self.assertEqual(admitted["native_job"], jobs[task])
                receipts[task] = {"session": sessions[task], "native_job": jobs[task], "wave": admitted["workstation_job"]}
            self.assertFalse(failures, failures)
        return receipts

    def test_cuda_operation_only_when_existing_work_is_idle(self):
        if os.environ.get("RU_CHECK_CUDA") != "1":
            self.skipTest("explicit GPU workload validation is disabled")
        sample = admission_devices(collect_gpu(trace=[]))
        uuid = next((u for u, g in sample.items() if gpu_blocker(g) is None and g["free_mib"] >= 1024), None)
        if uuid is None:
            self.skipTest("no NVIDIA device with known idle compute roster and sufficient free memory; existing work left untouched")
        native_owners = os.environ.get("RU_CHECK_CUDA_NATIVE") == "1"
        if native_owners and os.name != "nt":
            self.skipTest("native owner verification uses Windows ConPTY")
        self.gpus = {uuid: {"vram_mib": 512, "slots": 1}}
        if host_capacity()["cpu"] < 2:
            self.skipTest("two logical CPU reservations are needed for a CUDA feeder plus independent CPU work")
        report = {"device_uuid": uuid, "device_index": sample[uuid]["index"]}
        for mode in ("serial", "overlap"):
            control = self.root / mode
            control.mkdir()
            data = (b"1 3 7 12\n" * 4096)
            (control / "input.dat").write_bytes(data)
            gpu_project, cpu_project = control / "cuda-wave", control / "cpu-wave"
            for project in (gpu_project, cpu_project):
                project.mkdir()
            self.project = gpu_project
            self.record(self.task("gpu", "gpu", str(control), mode, timeout=18, gpu={"vram_mib": 256}))
            self.call("approve", "gpu")
            self.project = cpu_project
            until = ("gpu.interval.json",) if mode == "overlap" else ()
            self.record(self.task("cpu", "cpu-compress", str(control / "input.dat"), str(control), *until, timeout=18))
            self.call("approve", "cpu")

            owners = self.native_cuda_waves(control, gpu_project, cpu_project, mode) if native_owners else None
            if owners:
                gpu_ticket, cpu_ticket = (owners[task]["wave"] for task in ("gpu", "cpu"))
            else:
                gpu_worker = self.start_wave(gpu_project, "gpu", owner=f"{mode}-cuda")
                if mode == "overlap":
                    cpu_worker = self.start_wave(cpu_project, "cpu", owner=f"{mode}-cpu")
                gpu_ticket = self.completed_wave(gpu_worker, "gpu", timeout=20)
                if mode == "serial":
                    cpu_worker = self.start_wave(cpu_project, "cpu", owner=f"{mode}-cpu")
                cpu_ticket = self.completed_wave(cpu_worker, "cpu", timeout=8)
            gpu = self.work_interval(gpu_project, control, "gpu", gpu_ticket)
            cpu = self.work_interval(cpu_project, control, "cpu", cpu_ticket)
            self.assertNotEqual(gpu["pid"], cpu["pid"])
            self.assertNotEqual(gpu_ticket, cpu_ticket)
            self.assertEqual(gpu["gpu_uuid"], uuid)
            self.assertIs(gpu["synchronized"], True)
            self.assertGreater(cpu["compressions"], 0)
            self.assertGreater(cpu["cpu_ns"], 0)
            self.assertEqual(int((gpu_project / "gpu.out").read_text()), 137 * 1024)
            self.assertEqual(gzip.decompress((cpu_project / "cpu.out").read_bytes()), data)
            with Store(gpu_project, read_only=True) as store:
                self.assertEqual(list(store.tasks()["gpu"]["allocation"]["gpus"]), [uuid])
            overlap = max(cpu["start_ns"], gpu["start_ns"]) < min(cpu["stop_ns"], gpu["stop_ns"])
            self.assertEqual(overlap, mode == "overlap", {"cpu": cpu, "gpu": gpu})
            if mode == "serial":
                self.assertLessEqual(gpu["stop_ns"], cpu["start_ns"])
            report[mode] = {"cpu": cpu, "gpu": gpu, "overlapped": overlap}
            if owners:
                report[mode]["native_owners"] = owners
        print("RU_CUDA_ORACLE", json.dumps(report))


class Invariants(unittest.TestCase):
    def test_strict_backfill_prefers_unrelated_capacity_without_delaying_drain(self):
        caps = {"limits": {"cpu": 4, "ram_mib": 256, "io": 1, "agent": 1}, "gpus": {}}
        host = {"cpu": 4, "ram_total_mib": 4096, "ram_available_mib": 1024}
        supply = Supply(caps, host, {}, [{"resources": {"cpu": 2, "io": 1}, "gpus": {}}])
        head = {"resources": {"cpu": 3, "io": 1}, "gpu": None}
        self.assertTrue(supply.choose(head)[2])
        keep = (*supply.protected(head), "head")
        runner = {"resources": {"cpu": 1}, "gpu": None}
        peer = {"resources": {"agent": 1}, "gpu": None}
        self.assertIsNotNone(supply.choose(runner)[0])  # FIFO would admit this, delaying the protected job.
        self.assertIn("reserved for head", supply.choose(runner, protect=keep)[1])
        self.assertIsNotNone(supply.choose(peer, protect=keep)[0])

    def test_gang_reservation_and_owner_checked_compute_sharing(self):
        a, b = "gpu-a", "gpu-b"
        cap = {"limits": {"cpu": 4, "ram_mib": 2048}, "gpus": {u: {"vram_mib": 8192, "slots": 2} for u in [a, b]}}
        host = {"cpu": 4, "ram_total_mib": 4096, "ram_available_mib": 2048}
        def device(pids, idx):
            return {"index": idx, "processes": [{"pid": p, "created": 123, "state": "compute"} for p in pids],
                    "busy_pct": 0, "memory_busy_pct": 0, "free_mib": 8000}
        job = {"resources": {"cpu": 1}, "gpu": {"count": 2, "vram_mib": 512, "slots": 1, "devices": [a, b], "shared": True}}
        self.assertIsNone(Supply(cap, host, {a: device([], 0), b: device([99], 1)}, []).choose(job)[0])
        ledger = Supply(cap, host, {a: device([], 0), b: device([], 1)}, [])
        allocation = ledger.choose(job)[0]
        self.assertEqual(set(allocation["gpus"]), {a, b})
        ledger.add(allocation)
        self.assertIsNone(ledger.choose(job)[0], "no same-sample GPU overcommit")
        observed = {a: device([12], 0), b: device([12], 1)}
        self.assertIsNone(Supply(cap, host, observed, [allocation], lambda _u, pid, created: (pid, created) == (12, 456), [a, b]).choose(job)[0])
        self.assertIsNotNone(Supply(cap, host, observed, [allocation], lambda _u, pid, created: (pid, created) == (12, 123), [a, b]).choose(job)[0])

    def test_zero_utilization_never_substitutes_for_verified_process_identity(self):
        uuid = "gpu-test"
        caps = {"limits": {"cpu": 2, "ram_mib": 512}, "gpus": {uuid: {"vram_mib": 4096, "slots": 1}}}
        host = {"cpu": 2, "ram_total_mib": 4096, "ram_available_mib": 4096}
        ask = {"resources": {"cpu": 1, "ram_mib": 128},
               "gpu": {"count": 1, "slots": 1, "vram_mib": 128, "devices": [uuid], "shared": False}}
        sample = {"index": 0, "busy_pct": 0, "memory_busy_pct": 0, "free_mib": 4096, "processes": None}
        for roster in (None, [{"pid": 317, "created": 1, "state": "compute"}], [{"pid": 317, "state": "unknown"}]):
            sample["processes"] = roster
            with self.subTest(roster=roster):
                self.assertIsNone(Supply(caps, host, {uuid: sample}, []).choose(ask)[0])
        sample["processes"] = []
        self.assertEqual(list(Supply(caps, host, {uuid: sample}, []).choose(ask)[0]["gpus"]), [uuid])

    def test_events_unknown_progress_and_eta_only_with_measured_advance(self):
        source = Events(None, True)
        def feed(value, elapsed):
            source.feed(b"RU_EVENT " + json.dumps({"v": 1, **value}).encode(), at=time.time(), stamp=elapsed)
        with patch("task_events.time.monotonic", return_value=3):
            feed({"phase": "warmup", "progress": {"done": 3, "unit": "batches"}}, 1)
            self.assertEqual(source.snapshot()["progress"], {"done": 3, "total": None, "unit": "batches", "eta_s": None})
            feed({"phase": "train", "progress": {"done": 2, "total": 10, "unit": "steps"}}, 2)
            self.assertIsNone(source.snapshot()["progress"]["eta_s"])
            feed({"progress": {"done": 4, "total": 10, "unit": "steps"}}, 3)
            self.assertEqual(source.snapshot()["progress"]["eta_s"], 3)
            self.assertIsNone(source.snapshot(final=True)["progress"]["eta_s"])

    def test_training_recorder_heartbeat_cannot_refresh_eta_or_replace_real_zeros(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "events.jsonl"
            with patch.dict(os.environ, {"RU_TASK_EVENTS": str(path)}):
                TrainingRecorder(rank=1).record(0)
                self.assertFalse(path.exists())
                recorder = TrainingRecorder(rank=0)
            source = Events(path, False, training=True)
            with patch("task_events.time.monotonic") as mono, patch("task_events.time.time") as wall_clock:
                def sample(step, stamp, **fields):
                    mono.return_value, wall_clock.return_value = stamp, 1000 + stamp
                    recorder.record(step, total=10, **fields)
                    source.read()
                    return source.snapshot()

                sample(0, 1, phase="train", split="train", metrics={"loss": (0, "nats/token")})
                self.assertEqual(sample(2, 3)["progress"]["eta_s"], 8)
                self.assertEqual(sample(2, 8, phase="validation")["progress"]["eta_s"], 8)
                stalled = sample(2, 18, split="validation", metrics={"loss": (0, "nats/token"), "accuracy": (0, "ratio")})
                self.assertEqual((stalled["last_event"], stalled["last_step"]), (1018, 1003))
                self.assertIsNone(stalled["progress"]["eta_s"])
                self.assertEqual(stalled["metrics"]["train/loss"],
                                 {"value": 0, "split": "train", "name": "loss", "unit": "nats/token", "trend": [0]})
                self.assertEqual(stalled["metrics"]["validation/accuracy"]["value"], 0)
                self.assertIsNone(sample(4, 19)["progress"]["eta_s"])
                self.assertEqual(sample(6, 21)["progress"]["eta_s"], 4)
                source.feed(b'{"v":1,"rank":1}', at=1022, stamp=22)
                source.feed(b'{"v":1,"rank":0,"progress":{"done":6,"unit":"batches"}}', at=1022, stamp=22)
                self.assertEqual((source.snapshot()["invalid"], source.snapshot()["last_event"]), (2, 1021))

    def test_training_windows_keep_split_and_unit_and_fold_final_metric_at_eof(self):
        with tempfile.TemporaryDirectory() as temp:
            path = Path(temp) / "events.jsonl"
            with patch.dict(os.environ, {"RU_TASK_EVENTS": str(path)}):
                recorder = TrainingRecorder(rank=0)
            recorder.record(0, total=20, split="train", metrics={"loss": (-99, "nats/token")})
            for step in range(1, 20):
                recorder.record(step, total=20, split="train", metrics={"loss": (step, "nats/token")})
            recorder.record(19, total=20, split="validation", metrics={"loss": (3, "nats/token"), "top1": (.75, "ratio")})
            recorder.record(19, total=20, split="validation", metrics={"top1": (75, "%")})
            recorder.record(20, total=20, split="validation", metrics={"top1": (100, "%")})
            path.write_bytes(path.read_bytes().rstrip(b"\n"))
            source = Events(path, False, training=True)
            source.read()
            self.assertEqual(source.snapshot()["metrics"]["validation/top1 [%]"]["trend"], [75])
            source.read(final=True)
            snapshot = source.snapshot(final=True)
            self.assertEqual(snapshot["progress"]["done"], 20)
            metrics = snapshot["metrics"]
            self.assertEqual(metrics["train/loss"]["trend"], list(range(4, 20)))
            self.assertEqual(metrics["validation/loss"]["trend"], [3])
            self.assertEqual(metrics["validation/top1"],
                             {"value": .75, "name": "top1", "split": "validation", "unit": "ratio", "trend": [.75]})
            self.assertEqual(metrics["validation/top1 [%]"],
                             {"value": 100, "name": "top1", "split": "validation", "unit": "%", "trend": [75, 100]})


if __name__ == "__main__":
    unittest.main()
