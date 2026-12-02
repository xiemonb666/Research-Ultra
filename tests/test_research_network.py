"""Contract tests for scoped mail, durable identity and cross-project acceptance fences."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from hashlib import sha256
import json
import os
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
from unittest.mock import patch
from uuid import uuid4
import unittest

CORE = Path(__file__).resolve().parents[1] / "assets/agent/research-ultra"
SCOPE = "discover,message,delegation,team,knowledge"


class NetworkContracts(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name).resolve()
        self.bank = self.root / "network.sqlite"
        self.knowledge = self.root / "knowledge.sqlite"
        self.projects = {}
        self.origins = {}
        self.peers = {}
        for name in ("alpha", "beta", "unrelated"):
            self.projects[name] = self.root / name
            self.projects[name].mkdir()
            self.origins[name] = {"root": name, "session": name, "native": "Main", "role": "main", "depth": 0}
            self.network(name, "enroll", name)
            self.local(name, "join")
            self.peers[name] = self.actor(name, "touch")["actor"]
        self.network("alpha", "grant", "alpha", "beta", "--scopes", SCOPE)

    def command(self, name, script, args, raw=None, *, status=0, environment=None):
        process = subprocess.run([sys.executable, "-B", str(CORE / script), *map(str, args)], cwd=self.projects[name],
                                 input=json.dumps(raw).encode() if raw is not None else None, capture_output=True, timeout=8,
                                 env={**os.environ, "OMP_RU_NETWORK_DB": str(self.bank), "OMP_RU_KNOWLEDGE_DB": str(self.knowledge),
                                      "PYTHONIOENCODING": "utf-8", **(environment or {})})
        self.assertEqual(process.returncode, status, (script, args, process.stderr.decode()))
        return process.stderr.decode() if status else json.loads(process.stdout)

    def network(self, name, *args, raw=None, status=0):
        return self.command(name, "research_network.py", ("--db", self.bank, "--project", self.projects[name],
                            "--knowledge", self.knowledge, *args), raw, status=status)

    def actor(self, name, action, status=0, **data):
        return self.network(name, "actor", raw={"origin": self.origins[name], "action": action, "data": data}, status=status)

    def local(self, name, operation, status=0, **data):
        return self.command(name, "tasks.py", ("collaborate",), {"origin": self.origins[name], "action": operation, "data": data}, status=status)

    def delegate(self, sender, receiver, key, deps=()):
        return self.actor(sender, "request", to=self.peers[receiver], key=key, question="Check a discrete update identity",
                          context="The reference is exact integer arithmetic.", deliverable="One counterexample",
                          acceptance="Independent rational recalculation", deps=list(deps))["request"]

    def shareable_goal(self):
        created = self.command("alpha", "tasks.py", ("goal", "create"), {
            "id": "quality", "key": "new-goal", "title": "Validation accuracy", "target": "0.900",
            "protocol": {"metric": "accuracy", "cohort": "a" * 64, "artifact": "private-validation.json"},
            "nextAction": "Private validation plan",
        })
        ref = {"id": created["id"], "revision": created["revision"]}
        shared = self.local("alpha", "goal", **ref, share=True)
        self.assertEqual(set(shared), {"id", "revision", "title", "criterion"})
        self.assertEqual((shared["id"], shared["revision"], shared["title"]), ("quality", 1, "Validation accuracy"))
        self.assertIsInstance(shared["criterion"], str)
        self.assertTrue(shared["criterion"])
        self.assertNotIn("private", json.dumps(shared).lower())
        return ref, shared

    def revise_shared_goal(self, goal):
        result = self.command("alpha", "tasks.py", ("goal", "patch"), {
            "id": goal["id"], "expected": goal["revision"], "key": "revise-goal",
            "changes": {"title": "Revised validation accuracy"},
        })
        return result["revision"]

    def wake(self, name, runtime, action, *, status=0, **data):
        return self.network(name, "continuation-native", raw={"origin": self.origins[name], "action": action,
                            "data": {"runtime": runtime, **data}}, status=status)

    def test_exact_receiver_opt_in_coalesces_only_new_actionable_requests(self):
        old = self.delegate("alpha", "beta", "before-opt-in")
        runtime, source = uuid4().hex, {"leaf": "main-branch", "model": "pixel/fixture", "effort": "max"}
        initial = self.wake("beta", runtime, "attach", source=source)
        self.assertEqual((initial["enabled"], initial["online"]), (False, "unproven"))
        self.assertEqual(self.wake("beta", runtime, "candidate")["status"], "disabled")
        for peer in self.actor("alpha", "discover")["actors"]:
            self.assertEqual(peer["online"], "unproven")
        self.assertIn("unknown network operation", self.actor("beta", "enable", status=2, enabled=True))
        self.assertTrue(self.wake("beta", runtime, "enable", enabled=True, source=source)["enabled"])
        ordinary = self.actor("alpha", "send", to=self.peers["beta"], key="ordinary", text="A regular note")["message"]
        sent = self.actor("beta", "send", to=self.peers["alpha"], key="root-reply", text="No wake concerns")["message"]
        self.actor("alpha", "send", to=self.peers["beta"], key="reply", text="A reply", replyTo=sent)
        unrelated = {"session": "alpha-other", "root": "alpha-other", "native": "Main", "role": "main", "depth": 0}
        group = self.network("alpha", "actor", raw={"origin": unrelated, "action": "touch"})["actor"]
        self.actor("alpha", "send", to=[self.peers["beta"], group], key="group-note", text="Broadcast to two")
        self.actor("beta", "respond", request=old, revision=1, response="refuse")
        self.actor("alpha", "reopen", request=old, revision=1, reason="Existing request was revised")
        self.assertEqual(self.wake("beta", runtime, "candidate")["status"], "no_new_actionable_request")
        first = self.delegate("alpha", "beta", "coalesced")
        second = self.delegate("alpha", "beta", "newest")
        self.assertEqual(self.delegate("alpha", "beta", "newest"), second)
        self.assertEqual(self.wake("beta", runtime, "candidate"), {"status": "ready", "request": second})
        wrong = self.delegate("beta", "alpha", "wrong-recipient")
        self.assertIn("exact request recipient", self.wake("beta", runtime, "reserve", mode="manual", request=wrong,
                                                           source=source, status=2))

        def compete(mode):
            return self.wake("beta", runtime, "reserve", mode=mode, request=second, source=source)

        with ThreadPoolExecutor(max_workers=2) as pool:
            online, manual = pool.map(compete, ("online", "manual"))
        self.assertEqual(sorted((online["status"], manual["status"])), ["duplicate_step", "reserved"])
        run = (online if online["status"] == "reserved" else manual)["run"]
        self.assertEqual(self.wake("beta", runtime, "confirm", run=run, source=source)["status"], "admitted")
        self.assertIn("already used", self.wake("beta", runtime, "confirm", run=run, source=source, status=2))
        self.wake("beta", runtime, "settle", run=run)
        self.assertEqual(self.wake("beta", runtime, "candidate")["status"], "no_new_actionable_request")
        unread = {item["event"] for item in self.actor("beta", "inbox")["items"]}
        self.assertTrue({ordinary, first, second} <= unread)
        self.wake("beta", runtime, "detach", source=source)
        new_runtime = uuid4().hex
        self.wake("beta", new_runtime, "attach", source=source)
        self.assertEqual(self.wake("beta", new_runtime, "reserve", mode="manual", request=second, source=source)["status"], "duplicate_step")
        self.assertIn("attachment changed", self.wake("beta", runtime, "candidate", status=2))

    def test_receiver_rechecks_exact_branch_checkpoint_acknowledgment_and_grant(self):
        runtime, source = uuid4().hex, {"leaf": "original", "goal": {"id": "goal", "digest": "a"*64, "state": "active"}}
        self.local("beta", "define", tasks=[{"id": "comparison", "work": "Independently compare matched arithmetic."}])
        fence = self.local("beta", "claim", task="comparison", expected=1)["fence"]
        checkpoint = {"task": "comparison", "fence": fence, "action": "retain", "focus": "control", "next": "first step",
                      "obligations": ["Retain the separately verified observation."]}
        self.local("beta", "checkpoint", expected=0, **checkpoint)
        self.wake("beta", runtime, "attach", source=source)
        self.wake("beta", runtime, "enable", enabled=True, source=source)
        one = self.delegate("alpha", "beta", "branch")
        reserved = self.wake("beta", runtime, "reserve", mode="online", request=one, source=source)
        run = reserved["run"]
        moved = self.wake("beta", runtime, "confirm", run=run, source=source | {"leaf": "sibling"}, status=2)
        self.assertIn("branch, goal or model changed", moved)
        self.local("beta", "checkpoint", expected=1, **(checkpoint | {"next": "changed while waiting"}))
        self.assertIn("checkpoint changed", self.wake("beta", runtime, "confirm", run=run, source=source, status=2))
        self.assertEqual(self.wake("beta", runtime, "settle", run=run, reason="checkpoint changed")["status"], "declined")
        two = self.delegate("alpha", "beta", "acknowledged")
        run = self.wake("beta", runtime, "reserve", mode="online", request=two, source=source)["run"]
        self.actor("beta", "ack", events=[two])
        self.assertIn("already acknowledged", self.wake("beta", runtime, "confirm", run=run, source=source, status=2))
        self.wake("beta", runtime, "settle", run=run)
        three = self.delegate("alpha", "beta", "withdrawn")
        run = self.wake("beta", runtime, "reserve", mode="online", request=three, source=source)["run"]
        self.network("alpha", "revoke", "alpha", "beta")
        self.assertIn("delegation unavailable", self.wake("beta", runtime, "confirm", run=run, source=source, status=2))
        self.network("alpha", "grant", "alpha", "beta", "--scopes", SCOPE)
        self.assertIn("delegation unavailable", self.wake("beta", runtime, "confirm", run=run, source=source, status=2))

    def test_detached_worker_reuses_fence_and_publishes_one_exact_reply(self):
        # Exercise the one-shot fence and publication without contacting a model provider.
        with patch.object(sys, "path", [str(CORE), *sys.path]):
            from research_continuation import Continuations, journal_stamp
            from research_network import Network
        runtime = uuid4().hex
        journal = self.root / "beta.jsonl"
        content = "\n".join(json.dumps(row) for row in (
            {"type": "title", "title": "Bounded receiver"},
            {"type": "session", "id": "beta", "cwd": str(self.projects["beta"])}, {"type": "custom", "id": "branch"})) + "\n"
        journal.write_text(content, encoding="utf-8")
        source = {"leaf": "branch", "journal": str(journal), "model": "pixel/fixture", "effort": "max"}
        self.wake("beta", runtime, "attach", source=source)
        request = self.delegate("alpha", "beta", "detached-first")
        args = ("resume", "--session", "beta", "--request", request, "--max-cost", "1.25", "--max-time", "10")
        self.assertIn("clean session exit", self.network("beta", *args, status=2))
        self.assertIn("max-cost", self.network("beta", *args[:-3], "NaN", *args[-2:], status=2))
        self.wake("beta", runtime, "detach", source=source)
        self.assertIn("verified installed", self.network("beta", *args, status=2))

        def detached(op, name="beta", status=0, **data):
            return self.network(name, "continuation-worker", raw={"action": op, "data": data}, status=status)

        with Network(self.bank, self.projects["beta"], self.knowledge) as network:
            service = Continuations(network)
            peer = network.actor(self.peers["beta"])

            def reserve(request):
                with network.transaction(write=True):
                    policy = service.policy(peer["id"])
                    saved = json.loads(policy["source"])
                    return service.reserve(peer, policy, "detached", request, saved, max_cost="1.25", seconds=10,
                                           journal=journal_stamp(saved, peer, network.project))["run"]

            run = reserve(request)
            self.assertIn("another checkout", detached("prepare", "alpha", status=2, run=run))
            prepared = detached("prepare", run=run)
            self.assertEqual(prepared["source"], {"session": "beta", "model": "pixel/fixture", "effort": "max"})
            self.assertEqual(prepared["request"]["id"], request)
            self.assertEqual(detached("confirm", run=run)["status"], "admitted")
            self.assertIn("already used", detached("confirm", run=run, status=2))
            reply = service.finish_worker(run, answer="Verified deterministic result.")["reply"]
            self.assertEqual(self.actor("alpha", "inbox", message=reply)["message"]["recipients"], [self.peers["alpha"]])
            self.assertEqual(self.actor("alpha", "inbox", message=reply)["message"]["request"], request)
            self.assertIn("message unavailable", self.actor("unrelated", "inbox", message=reply, status=2))
            self.assertEqual(content, journal.read_text(encoding="utf-8"))
            renewed = uuid4().hex
            self.wake("beta", renewed, "attach", source=source)
            self.assertEqual(self.wake("beta", renewed, "reserve", mode="manual", request=request, source=source)["status"], "duplicate_step")
            self.wake("beta", renewed, "detach", source=source)
            withdrawn = reserve(self.delegate("alpha", "beta", "detached-withdrawn"))
            detached("confirm", run=withdrawn)
            self.network("alpha", "revoke", "alpha", "beta")
            self.assertEqual(service.finish_worker(withdrawn, answer="Cannot be released.")["status"], "unconfirmed")
            self.assertEqual(network.db.execute("SELECT COUNT(*) FROM messages").fetchone()[0], 1)

    def test_exit_preparation_and_released_lease_do_not_dispatch_without_native_exit_record(self):
        with patch.object(sys, "path", [str(CORE), *sys.path]):
            import research_continuation as continuation
            from research_network import Network
            from task_protocol import TaskError
        profile = self.root / "profile"
        journal = profile / "sessions" / "beta.jsonl"
        journal.parent.mkdir(parents=True)
        prefix = [{"type": "session", "version": 3, "id": "beta", "cwd": str(self.projects["beta"])},
                  {"type": "message", "id": "branch"}]
        runtime = uuid4().hex
        source = {"leaf": "branch", "journal": str(journal), "model": "pixel/fixture", "effort": "max"}
        self.wake("beta", runtime, "attach", source=source)
        self.wake("beta", runtime, "prepare_exit", source=source)
        request = self.delegate("alpha", "beta", "exit-prepared-only")
        with (Network(self.bank, self.projects["beta"], self.knowledge) as network,
              patch.object(continuation, "launch_environment", return_value=(["fixture-omp"], {}, profile)),
              patch.object(continuation, "lease_report", return_value={"held": [], "unknown": []}) as lease,
              patch.object(continuation, "bounded_worker") as dispatch):
            service = continuation.Continuations(network)
            before = dict(service.policy(self.peers["beta"]))
            self.assertTrue(before["runtime"] and json.loads(before["source"])["exitPrepared"])
            ordinary = "\n".join(json.dumps(row) for row in prefix) + "\n"
            for tail in ({}, {"type": "custom", "customType": "session_exit", "id": "exit", "parentId": "other"},
                         {"type": "custom", "customType": "session_exit", "parentId": "branch"}):
                with self.subTest(tail=tail):
                    journal.write_text(ordinary + (json.dumps(tail) + "\n" if tail else ""), encoding="utf-8")
                    with self.assertRaisesRegex(TaskError, "exact native session_exit record is required"):
                        continuation.resume(network, "beta", request, "1", 10)
            self.assertEqual(lease.call_count, 3)

            def release_after_replacing_journal(*_):
                if lease.call_count == 5:
                    journal.write_text(ordinary, encoding="utf-8")
                return {"held": [], "unknown": []}

            marker = {"type": "custom", "customType": "session_exit", "id": "exit", "parentId": "branch"}
            journal.write_text(ordinary + json.dumps(marker) + "\n", encoding="utf-8")
            lease.side_effect = release_after_replacing_journal
            with self.assertRaisesRegex(TaskError, "exact native session_exit record is required"):
                continuation.resume(network, "beta", request, "1", 10)
            self.assertEqual(lease.call_count, 5)
            dispatch.assert_not_called()
            self.assertEqual(dict(service.policy(self.peers["beta"])), before)
            self.assertEqual(network.db.execute("SELECT COUNT(*) FROM receiver_runs").fetchone()[0], 0)

    @unittest.skipUnless(os.name == "nt" and os.environ.get("OMP_RU_VERIFY_CONTINUATION") == "1", "opt-in native loopback fixture")
    def test_native_receiver_wakes_once_and_detached_transport_is_bounded(self):
        from threading import Event
        from verify_carry import completion
        from verify_unified_todo import Install, db_rows, identity, recorded_answer, responses, root_journal, slash, write_json

        source = CORE.parents[2]
        native = Path(shutil.which("omp")).resolve(strict=True)
        sent, busy, unblock = [], Event(), Event()

        def route(serial, body):
            raw = json.dumps(body)
            sent.append(raw)
            if serial == 1 and "RU_LIVE_BUSY_FIXTURE" in raw:
                busy.set()
                assert unblock.wait(8), "fixture did not release the busy receiver"
            if "RU_DETACHED_" in raw:
                assert not body.get("tools"), "detached response exposed a tool"
            frame = completion(serial, body["model"], 20)
            if "RU_DETACHED_RETRY_FIXTURE" in raw:
                return b""
            return frame

        with responses(route) as (url, failures):
            install = Install(self.root / "native", native, self.projects["beta"], url, source)
            bank = install.profile / "collaboration.sqlite"
            models = install.agent / "models.yml"
            config = json.loads(models.read_bytes())
            for model in config["providers"]["pixel"]["models"]:
                model["cost"] = {"input": 0.1, "output": 0.1, "cacheRead": 0.01, "cacheWrite": 0.1}
            write_json(models, config)
            sender = {"session": "fixture-sender", "root": "fixture-sender", "native": "FixtureSender", "role": "main", "depth": 0}

            def send(origin, action, **data):
                return install.command("network", "actor", request={"origin": origin, "action": action, "data": data})

            with install.terminal("native-receiver", center=False) as (receiver, receipt):
                current = identity(receiver, receipt)
                session = current["session"]
                receiver.wait(lambda: bool(db_rows(bank, "SELECT 1 FROM actors WHERE session=?", (session,))), "exact receiver attached")
                [actor] = db_rows(bank, "SELECT id FROM actors WHERE session=?", (session,))
                target = actor["id"]
                sender_id = send(sender, "touch")["actor"]

                def offer(key, question):
                    return send(sender, "request", key=key, to=target, question=question, context="Released arithmetic only.",
                                deliverable="A bounded reply.", acceptance="Independent recalculation.")["request"]

                offer("before-opt-in", "Historical offer")
                slash(receiver, "/network-wake on", "on in this terminal")
                send(sender, "send", key="ordinary-note", to=target, text="Ordinary mail stays in inbox")
                slash(receiver, "RU_LIVE_BUSY_FIXTURE")
                self.assertTrue(busy.wait(5), "native ordinary turn did not start")
                try:
                    offer("queued-first", "The first coalesced comparison")
                    latest = offer("queued-latest", "The second coalesced comparison")
                    self.assertEqual(offer("queued-latest", "The second coalesced comparison"), latest)
                    self.assertEqual(len(sent), 1)
                finally:
                    unblock.set()
                receiver.wait(lambda: bool(db_rows(bank, "SELECT 1 FROM receiver_runs WHERE request=? AND state='completed'", (latest,))),
                              "the exact native pointer joined a fresh idle turn", timeout=8)
                self.assertEqual(sum(f"Research Ultra request #{latest}." in raw for raw in sent), 1)
                self.assertFalse(any("The second coalesced comparison" in raw for raw in sent))
                self.assertTrue(recorded_answer(install, session, "Fixture acknowledged."))
                slash(receiver, "/exit")
                receiver.reader.join(timeout=8)
                self.assertFalse(receiver.reader.is_alive(), "the native receiver did not exit")
                [saved] = db_rows(bank, "SELECT runtime,source FROM receiver_policy WHERE actor=?", (target,))
                saved_source = json.loads(saved["source"])
                self.assertTrue(saved["runtime"] is None or saved_source.get("exitPrepared") is True, saved_source)
                self.assertEqual(Path(saved_source["journal"]), root_journal(install, session))
                self.assertTrue(saved_source["leaf"])
            journal = root_journal(install, session)
            original = sha256(journal.read_bytes()).hexdigest()
            journal_entries = [json.loads(line) for line in journal.read_bytes().splitlines()]
            tip = journal_entries[-1]
            if tip.get("activeLeafId", tip.get("id")) != saved_source["leaf"]:
                self.assertEqual((tip["type"], tip["customType"], tip["parentId"]), ("custom", "session_exit", saved_source["leaf"]))

            def resume_native(request, cost="1"):
                return install.command("network", "resume", "--session", session, "--request", str(request), "--max-cost", cost,
                                       "--max-time", "18", timeout=24)

            detached = offer("detached-ok", "RU_DETACHED_SUCCESS_FIXTURE")
            count = len(sent)
            refused = resume_native(detached, cost="0.01")
            self.assertEqual(refused["status"], "declined", refused)
            self.assertIn("budget", refused["reason"])
            self.assertEqual(len(sent), count)
            result = resume_native(detached)
            self.assertEqual(result["status"], "completed", result)
            item = send(sender, "inbox", message=result["reply"])["message"]
            self.assertEqual((item["request"], item["recipients"]), (detached, [sender_id]))
            self.assertIn("Fixture acknowledged.", item["body"])
            self.assertEqual(len(sent), count + 1)
            retry = offer("detached-retry", "RU_DETACHED_RETRY_FIXTURE")
            resume_native(retry)
            self.assertEqual(sum("RU_DETACHED_RETRY_FIXTURE" in raw for raw in sent), 1)
            self.assertEqual(sha256(journal.read_bytes()).hexdigest(), original)
            self.assertFalse(failures, failures)

    def test_verified_checkout_rebind_preserves_authority_and_recovers_interruption(self):
        original = self.projects["alpha"]
        moved = self.root / "renamed-alpha"
        catalog = self.root / "assets.sqlite"
        fixture_home = self.root / "fixture-home"
        fixture_home.mkdir()
        environment = {"HOME": str(fixture_home), "USERPROFILE": str(fixture_home),
                       "OMP_RU_ASSETS_DB": str(catalog), "OMP_RU_ASSETS_NETWORK": str(self.bank)}

        def assets(name, domain, operation, payload=None):
            args = ["--db", catalog, "--network", self.bank, "--project", self.projects[name], domain, operation]
            if payload is not None:
                declaration = self.root / "asset-input.json"
                declaration.write_text(json.dumps(payload), encoding="utf-8")
                args.append(declaration)
            return self.command(name, "research_assets.py", args)

        def rebind(name, *, status=0):
            return self.command(name, "research_network.py", ("--db", self.bank, "--project", self.projects[name],
                 "--knowledge", self.knowledge, "rebind", "alpha", "--from", original), status=status, environment=environment)

        draft = assets("alpha", "rpg", "propose", {"id": "paired-units", "expected": 0, "title": "Use paired units",
                      "summary": "Compare the recorded pairs.", "body": "Retain paired units in the experiment.", "scope": "project"})
        assets("alpha", "rpg", "approve", {"id": draft["id"], "version": draft["version"], "expected": draft["head"], "reason": "Approved."})
        policy = assets("alpha", "rpg", "effective")["pins"]
        self.assertEqual(policy, [[draft["id"], 2]])
        self.assertEqual(assets("beta", "rpg", "effective")["pins"], [])
        self.command("alpha", "tasks.py", ("knowledge-enroll", "alpha", "--initialize"))
        self.command("beta", "tasks.py", ("knowledge-enroll", "beta"))
        data = b"The paired observation is 193 mm.\n"
        (original / "source.txt").write_bytes(data)
        digest = sha256(data).hexdigest()
        observed = self.root / "observation.json"
        observed.write_text(json.dumps({"id": "control", "expected": 0, "subject": "Paired observation", "acquisition": "procedure-v1",
            "unit": "mm", "category": "result", "path": "source.txt", "lines": [1, 1], "sha256": digest}), encoding="utf-8")
        self.command("alpha", "tasks.py", ("evidence-publish", observed))
        published = self.root / "publish.json"
        published.write_text(json.dumps({"id": "paired-release", "expected": 0, "kind": "diagnostic", "title": "Paired observation",
            "statement": "The observed difference is 193 mm.", "conditions": "Compare the same paired units.",
            "falsifier": "Repeat with the frozen control.", "audience": ["beta"], "evidence": [["control", 1]]}), encoding="utf-8")
        self.command("alpha", "tasks.py", ("knowledge-publish", published))
        mail = self.actor("alpha", "send", to=self.peers["beta"], key="before-move", text="Open the paired result.",
                          evidence=[["paired-release", 1]])["message"]
        publication = self.actor("beta", "inbox", message=mail)["message"]
        evidence = assets("alpha", "evidence", "append", {"source": {"kind": "local", "path": "source.txt", "sha256": digest},
                          "expected": 0, "audience": ["beta"]})
        reference = {"id": evidence["id"], "version": 1}
        assets("alpha", "rkg", "create", {"id": "paired-result", "title": "Paired result", "kind": "experiment_result",
                                          "evidence": [[evidence["id"], 1]]})
        actor = self.local("alpha", "join")["actor"]
        self.local("alpha", "define", tasks=[{"id": "protocol-task", "work": "Compare the frozen paired observation."}])
        self.local("alpha", "science_question", id="paired-question", question="Is the observation within the bound?",
                   scope="Paired measurement", hypotheses=[
                       {"id": "within", "mechanism": "Bounded response", "conditions": "Fixed pair", "falsifier": "Above 200 mm"},
                       {"id": "above", "mechanism": "Unbounded response", "conditions": "Fixed pair", "falsifier": "At most 200 mm"}])
        protocol = self.command("alpha", "tasks.py", ("collaborate",), {"origin": self.origins["alpha"], "action": "science_experiment", "data": {
            "id": "paired-protocol", "question": "paired-question", "task": "protocol-task", "intervention": "Compare the paired control",
            "controls": {"positive": "200 mm", "negative": "201 mm"}, "stop": "Read the pair once", "outcomes": ["pass", "fail"],
            "predictions": {"within": ["pass"], "above": ["fail"]}, "upper": {"seconds": 5, "quota": 0, "gpu_seconds": 0}}}, environment=environment)
        self.assertEqual(protocol["rpg"]["versions"], policy)

        def frozen(path):
            with closing(sqlite3.connect(path / ".ru-tasks/state.sqlite")) as db:
                return (db.execute("SELECT body,digest FROM ru_experiments WHERE id='paired-protocol'").fetchone(),
                        db.execute("SELECT spec,digest FROM tasks WHERE id='protocol-task'").fetchone())

        snapshot = frozen(original)
        grants = self.network("alpha", "inspect")["grants"]
        self.projects["wrong"] = self.root / "wrong-ledger"
        shutil.copytree(self.projects["beta"], self.projects["wrong"])
        self.assertIn("different checkout", rebind("wrong", status=2))
        self.assertIn("already registered", rebind("beta", status=2))
        original.rename(moved)
        self.projects["alpha"] = moved
        self.assertIn("different checkout", self.local("alpha", "board", status=2))
        ledger = moved / ".ru-tasks/state.sqlite"
        moved.rename(original)
        self.projects["alpha"] = original
        self.local("alpha", "define", tasks=[{"id": "active-claim", "work": "Hold actual local collaboration work."}])
        claim = self.local("alpha", "claim", task="active-claim")
        original.rename(moved)
        self.projects["alpha"] = moved
        self.assertIn("claimed", rebind("alpha", status=2))
        moved.rename(original)
        self.projects["alpha"] = original
        self.local("alpha", "release", task="active-claim", fence=claim["fence"])
        original.rename(moved)
        self.projects["alpha"] = moved
        with closing(sqlite3.connect(ledger)) as db, db:
            db.execute("""CREATE TRIGGER interrupt_rebind BEFORE INSERT ON settings WHEN new.key='collaboration_path_v1'
                       BEGIN SELECT RAISE(ABORT,'interrupted'); END""")
        self.assertIn("could not be verified", rebind("alpha", status=2))
        self.assertFalse(self.network("alpha", "eligible")["eligible"])
        self.network("alpha", "prepare-local", status=2)
        with closing(sqlite3.connect(ledger)) as db, db:
            db.execute("DROP TRIGGER interrupt_rebind")
        self.assertEqual(rebind("alpha"), {"project_id": "alpha", "state": "rebound"})
        self.assertEqual(rebind("alpha"), {"project_id": "alpha", "state": "already_rebound"})
        self.assertEqual(frozen(moved), snapshot)
        self.assertEqual(self.network("alpha", "inspect")["grants"], grants)
        self.assertEqual(self.actor("alpha", "touch")["actor"], self.peers["alpha"])
        self.assertEqual(self.local("alpha", "join")["actor"], actor)
        self.assertEqual(assets("alpha", "rpg", "effective")["pins"], policy)
        self.assertEqual(assets("alpha", "rkg", "get", {"id": "paired-result"})["kind"], "experiment_result")
        self.assertEqual(assets("beta", "evidence", "open", reference)["status"], "verified")
        self.assertEqual(self.actor("beta", "inbox", message=mail)["message"], publication)
        original.mkdir()
        self.projects["retired"] = original
        self.assertFalse(self.network("retired", "eligible")["eligible"])
        self.network("retired", "prepare-local", status=2)

    def test_terminal_access_decisions_are_exact_additive_and_fenced(self):
        def decide(name, request, answer, expected=0):
            return self.network(name, "access-ui", raw={"origin": self.origins[name], "action": "decide",
                                "data": {"request": request, "answer": answer}}, status=expected)

        denied = self.actor("unrelated", "access_request", session="alpha", scopes=["message"], key="decline")["request"]
        self.assertIn("unavailable", self.actor("beta", "access_status", status=2, request=denied))
        self.assertIn("unavailable", decide("beta", denied, "yes", expected=2))
        self.assertIn("unknown", self.actor("alpha", "decide", status=2, request=denied, answer="yes"))
        self.assertEqual(decide("alpha", denied, "no")["state"], "denied")
        self.assertEqual(decide("alpha", denied, "yes")["state"], "denied")
        self.assertIn("message scope", self.actor("unrelated", "send", status=2, to=self.peers["alpha"], key="blocked", text="Blocked"))

        payload = {"session": "beta", "scopes": ["message", "impact"], "key": "add-impact"}
        pending = self.actor("alpha", "access_request", **payload)
        self.assertEqual(pending["scopes"], ["impact"])
        self.assertEqual(self.actor("alpha", "access_request", **(payload | {"scopes": ["impact", "message"]})), pending)
        self.assertEqual(self.actor("unrelated", "discover")["projects"], ["unrelated"])
        approved = decide("beta", pending["request"], "yes")
        self.assertEqual(self.actor("alpha", "access_status", request=pending["request"]), approved)
        [grant] = self.network("alpha", "inspect")["grants"]
        self.assertEqual(set(grant["scopes"]), set(SCOPE.split(",")) | {"impact"})

        discover = self.actor("unrelated", "access_request", session="alpha", scopes=["discover"], key="discover")["request"]
        message = self.actor("unrelated", "access_request", session="alpha", scopes=["message"], key="message")["request"]
        self.assertEqual(decide("alpha", discover, "yes")["state"], "approved")
        self.assertEqual(decide("alpha", message, "timeout")["state"], "pending")
        self.assertEqual(self.network("unrelated", "inspect")["grants"][0]["scopes"], ["discover"])
        self.assertEqual(self.actor("unrelated", "access_status", request=message)["state"], "pending")
        self.assertEqual(decide("alpha", message, "yes")["state"], "approved")
        [grant] = self.network("unrelated", "inspect")["grants"]
        self.assertEqual(grant["scopes"], ["discover", "message"])
        stale = self.actor("unrelated", "access_request", session="alpha", scopes=["impact"], key="revoked")["request"]
        self.network("alpha", "revoke", "alpha", "unrelated")
        self.assertEqual(decide("alpha", stale, "timeout")["state"], "pending")
        self.assertEqual(decide("alpha", stale, "yes")["state"], "stale")
        self.assertIn("message scope", self.actor("unrelated", "send", status=2, to=self.peers["alpha"], key="still-blocked", text="Blocked"))

    def test_historical_implicit_grants_are_audited_without_rewriting_authorization(self):
        self.network("alpha", "grant", "alpha", "unrelated", "--scopes", "discover")
        request = self.actor("unrelated", "access_request", session="alpha", scopes=["message"], key="legacy-timeout")["request"]
        with closing(sqlite3.connect(self.bank)) as db, db:
            for trigger in ("network_explicit_access_decision", "network_complete_goal_read", "network_complete_goal_ack"):
                db.execute(f"DROP TRIGGER {trigger}")
            (original,) = db.execute("SELECT since FROM grants WHERE a='alpha' AND b='unrelated'").fetchone()
            implicit = db.execute("INSERT INTO events(at,kind,actor,subject,data) VALUES(1,'grant_changed',?,?,?)",
                                  (self.peers["alpha"], request, '{"projects":["alpha","unrelated"],"scopes":["discover","message"]}')).lastrowid
            db.execute("UPDATE grants SET scopes='[\"discover\",\"message\"]',since=? WHERE a='alpha' AND b='unrelated'", (implicit,))
            db.execute("UPDATE grant_epochs SET rev=?,epochs=? WHERE a='alpha' AND b='unrelated'",
                       (implicit, json.dumps({"discover": original, "message": implicit})))
            decision = db.execute("INSERT INTO events(at,kind,actor,subject,data) VALUES(1,'access_decided',?,?,?)",
                                  (self.peers["alpha"], request, '{"answer":"timeout","state":"approved"}')).lastrowid
            db.execute("UPDATE access_requests SET state='approved',decision=? WHERE id=?", (decision, request))
        self.network("unrelated", "inspect")
        self.actor("unrelated", "discover")
        with closing(sqlite3.connect(self.bank)) as db:
            self.assertIsNone(db.execute("SELECT 1 FROM sqlite_schema WHERE name='network_explicit_access_decision'").fetchone())
        self.network("alpha", "prepare-local")
        report = self.network("unrelated", "inspect")
        [audit] = report["implicit_approvals"]
        self.assertEqual((audit["request"], audit["decision"], audit["scopes"], audit["grant_epoch"]), (request, decision, ["message"], implicit))
        self.assertEqual(report["grants"][0]["scopes"], ["discover", "message"])
        self.assertEqual(self.actor("unrelated", "access_status", request=request)["state"], "review_required")
        sent = self.actor("unrelated", "send", to=self.peers["alpha"], key="prior-grant", text="Previously granted scope")
        self.assertIsInstance(sent["message"], int)
        self.assertEqual(self.actor("unrelated", "discover")["projects"], ["alpha", "unrelated"])

    def test_pending_session_launch_is_exact_directional_and_forbids_prompts(self):
        pending = self.actor("alpha", "start_session", project="beta", key="native-start")
        self.assertEqual((pending["state"], pending["scope"], pending["project"]), ("pending", "session_start", "beta"))
        self.assertEqual(self.actor("alpha", "session_status", receipt=pending["receipt"]), pending)
        self.assertEqual(self.actor("beta", "session_status", receipt=pending["receipt"]), pending)
        self.assertIn("unavailable", self.actor("unrelated", "session_status", status=2, receipt=pending["receipt"]))
        self.assertIn("another operation", self.actor("alpha", "start_session", status=2, project="unrelated", key="native-start"))
        self.assertIn("unknown field", self.actor("alpha", "start_session", status=2, project="beta", key="argv", argv=["--prompt"]))
        self.assertIn("unknown field", self.actor("alpha", "start_session", status=2, project="beta", key="prompt", prompt="Do work."))
        self.assertIn("exact native", self.actor("alpha", "resume_session", status=2, project="beta", session="../beta", branch=None, key="branch"))
        self.network("alpha", "session-grant", "beta", "--scope", "session_start")
        self.assertEqual(self.actor("alpha", "start_session", project="beta", key="native-start"), pending)
        self.network("beta", "session-grant", "alpha", "--scope", "session_resume")
        self.assertEqual(self.actor("alpha", "start_session", project="beta", key="native-start"), pending)
        self.network("beta", "session-grant", "alpha", "--scope", "session_start")
        self.assertIn("verified installed", self.actor("alpha", "start_session", status=2, project="beta", key="native-start"))
        self.network("beta", "session-revoke", "alpha", "--scope", "session_start")
        self.assertEqual(self.actor("alpha", "start_session", project="beta", key="native-start"), pending)
        for ident in ("first-standby", "second-standby"):
            self.projects[ident] = self.root / ident
            self.projects[ident].mkdir()
            self.network(ident, "enroll", ident)
        self.assertEqual(self.actor("alpha", "start_session", project="standby", key="ambiguous")["state"], "ambiguous_project")

    def test_native_subtree_freezes_real_leaf_revisions_and_limits(self):
        self.local("alpha", "define", tasks=[
            {"id": "source-root", "work": "Delegate the chosen branch.", "group": True},
            {"id": "empty-group", "work": "A phase with no executable work.", "group": True, "parent": "source-root"},
            {"id": "nested-group", "work": "A phase with bounded work.", "group": True, "parent": "source-root"},
            {"id": "source-leaf", "work": "Calculate the stratified control.", "parent": "nested-group"},
        ])
        self.local("alpha", "revise", task="source-leaf", expected=1, reason="Fix the matched cells.",
                   changes={"work": "Calculate the control from the exact four cells."})
        spec = {"task": "source-root", "revision": 1, "question": "Is the control reproducible?",
                "context": "Use the exact released cells.", "deliverable": "A rational difference",
                "acceptance": "Independent recomputation", "resources": {"agent": 1, "cpu": 2}}
        attempt = {"project": "beta", "key": "freeze-actual-leaves"}
        self.assertIn("executable leaves", self.actor("alpha", "start_session", status=2, **attempt, delegation=spec | {"task": "empty-group"}))
        self.assertIn("resource envelope", self.actor("alpha", "start_session", status=2, **attempt,
                      delegation=spec | {"resources": {"agent": 1, "cpu": 2**31}}))
        self.assertIn("resource envelope", self.actor("alpha", "start_session", status=2, **attempt,
                      delegation=spec | {"resources": {"cpu": 2}}))
        pending = self.actor("alpha", "start_session", **attempt, delegation=spec)
        self.assertEqual(pending["state"], "pending")
        self.assertEqual(self.actor("alpha", "start_session", **attempt, delegation=spec), pending)
        self.assertIn("another operation", self.actor("alpha", "start_session", status=2, **attempt,
                      delegation=spec | {"resources": {"agent": 2, "cpu": 2}}))
        with closing(sqlite3.connect(self.bank)) as db:
            [(envelope,)] = db.execute("SELECT delegation FROM session_launches")
        self.assertEqual(json.loads(envelope)["subtree"], {"project": "alpha", "task": "source-root", "revision": 1,
                         "leaves": [{"task": "source-leaf", "revision": 2}], "resources": spec["resources"]})

    def test_incoming_bind_cannot_write_outside_receiving_todo_scope(self):
        self.projects["beta-secondary"] = self.projects["beta"]
        self.origins["beta-secondary"] = self.origins["beta"] | {"root": "beta-secondary", "session": "beta-secondary", "native": "Second"}
        self.peers["beta-secondary"] = self.actor("beta-secondary", "touch")["actor"]
        secondary = self.local("beta-secondary", "join")["actor"]
        self.local("beta", "define", tasks=[
            {"id": "local-plan", "work": "Receiving project plan.", "group": True},
            {"id": "theirs", "work": "Secondary receives this branch.", "parent": "local-plan", "group": True},
            {"id": "owned", "work": "Recompute the accepted control.", "parent": "theirs"},
            {"id": "sibling", "work": "Check a separate control.", "parent": "local-plan"},
        ])
        self.local("beta", "assign", task="theirs", expected=1, fence=0, to=secondary)
        request = self.delegate("alpha", "beta-secondary", "scoped-target")
        self.actor("beta-secondary", "respond", request=request, revision=1, response="accept")
        bind = {"request": request, "revision": 1, "taskRevision": 1}
        self.assertIn("outside your Todo scope", self.actor("beta-secondary", "bind", status=2, task="sibling", **bind))
        self.assertIn("executable local research Todo leaf", self.actor("beta-secondary", "bind", status=2, task="theirs", **bind))
        with closing(sqlite3.connect(self.projects["beta"] / ".ru-tasks/state.sqlite")) as db:
            self.assertIsNone(db.execute("SELECT 1 FROM sqlite_schema WHERE name='ru_network_tasks'").fetchone())
            self.assertIsNone(db.execute("SELECT 1 FROM events WHERE name='research_network_bound'").fetchone())
        unchanged = self.actor("beta-secondary", "inbox", request=request)["request"]
        self.assertEqual(unchanged["state"], "accepted")
        self.assertIsNone(unchanged["binding"])
        self.assertEqual(self.actor("beta-secondary", "bind", task="owned", **bind)["state"], "in_progress")
        self.assertTrue(self.actor("beta-secondary", "bind", task="owned", **bind)["duplicate"])

    def test_unconfirmed_native_launch_does_not_repeat_popen(self):
        with patch.object(sys, "path", [str(CORE), *sys.path]):
            import research_continuation
            from research_network import Network, SessionLaunches, fingerprint

        self.network("beta", "session-grant", "alpha", "--scope", "session_start")
        action = {"project": "beta", "key": "one-ambiguous-spawn"}
        with Network(self.bank, self.projects["alpha"]) as network, patch.object(
                research_continuation, "launch_environment", return_value=(["verified-omp"], {}, self.root)), patch.object(
                research_continuation, "bounded_worker", side_effect=subprocess.TimeoutExpired("verified-omp", 1)) as launch:
            receipt = network.run(self.origins["alpha"], "start_session", action)
            self.assertEqual(receipt["state"], "unconfirmed")
            self.assertEqual(network.run(self.origins["alpha"], "start_session", action), receipt)
            self.assertEqual(network.run(self.origins["alpha"], "session_status", {"receipt": receipt["receipt"]}), receipt)
            blocked = network.run(self.origins["alpha"], "start_session", action | {"key": "different-key"})
            self.assertEqual((blocked["state"], blocked["blocking_receipt"]), ("unconfirmed", receipt["receipt"]))
            launch.assert_called_once()
            command, checkout, env, _seconds = launch.call_args.args
            self.assertEqual(checkout, self.projects["beta"])
            self.assertIn("--mode=rpc", command)
            self.assertNotIn("--no-session", command)
            self.assertEqual(env["OMP_RU_PROJECT_ROOT"], str(checkout))
            self.assertNotIn("one-ambiguous-spawn", command)
            session = "original-native-beta"
            bucket = self.root / "sessions" / f"ru-{fingerprint('beta')[:32]}"
            bucket.mkdir(parents=True)
            journal = bucket / f"2026-01-01_{session}.jsonl"
            journal.write_text(json.dumps({"type": "session", "version": 3, "id": session, "cwd": str(checkout)}) + "\n", encoding="utf-8")
            with network.transaction(write=True):
                network.db.execute("UPDATE session_launches SET native=?,journal=?,context=? WHERE id=?",
                                   (session, str(journal), json.dumps({"native": "Main", "model": "test/model", "effort": "low"}), receipt["receipt"]))
            with self.assertRaisesRegex(ValueError, "target checkout"):
                SessionLaunches(network).recover(receipt["receipt"])
            with Network(self.bank, checkout) as receiver, patch.object(research_continuation, "lease_report") as lease:
                recovery = SessionLaunches(receiver)
                lease.return_value = {"held": [session], "unknown": []}
                with self.assertRaisesRegex(ValueError, "held or its ownership"):
                    recovery.recover(receipt["receipt"])
                lease.return_value = {"held": [], "unknown": []}
                ready = recovery.recover(receipt["receipt"])
                self.assertEqual((ready["state"], ready["session"], ready["branch"]), ("ready", session, None))
                self.assertEqual(recovery.recover(receipt["receipt"]), ready)
            self.assertEqual(network.run(self.origins["alpha"], "start_session", action), ready)
            launch.assert_called_once()

    def test_project_contact_holds_question_until_recipient_approval(self):
        target = "lvcn"
        self.projects[target] = self.root / "DS-LVCN"
        self.projects[target].mkdir()
        self.origins[target] = {"root": target, "session": target, "native": "Main", "role": "main", "depth": 0}
        self.network(target, "prepare-local")
        payload = {"project": "LVCN", "text": "Verify the discrete update.", "key": "check-update"}
        self.assertEqual(self.actor("alpha", "contact", **payload)["state"], "session_unavailable")
        recipient = self.actor(target, "touch")["actor"]
        offer = self.actor("alpha", "contact", **payload)
        self.assertEqual(offer["state"], "pending")
        self.assertEqual(self.actor(target, "inbox")["items"], [])
        self.assertEqual(self.actor("alpha", "contact", **payload), offer)

        def decide(request, answer):
            return self.network(target, "access-ui", raw={"origin": self.origins[target], "action": "decide",
                                "data": {"request": request, "answer": answer}})

        self.assertEqual(decide(offer["request"], "no")["state"], "denied")
        self.assertEqual(self.actor(target, "inbox")["items"], [])
        project_id = self.network(target, "inspect")["project"]
        self.network("alpha", "grant", "alpha", project_id, "--scopes", "message")
        payload["key"] = "approved-update"
        offer = self.actor("alpha", "contact", **payload)
        self.assertEqual(offer, {"request": offer["request"], "state": "pending", "scopes": ["discover"], "decision": None})
        self.assertEqual(self.actor("alpha", "access_status", request=offer["request"]), offer)
        self.assertEqual(self.actor(target, "inbox")["items"], [])
        self.assertEqual(decide(offer["request"], "yes")["state"], "approved")
        sent = self.actor("alpha", "contact", **payload)
        self.assertEqual((sent["state"], sent["recipients"]), ("sent", [recipient]))
        self.assertEqual(self.actor(target, "inbox", message=sent["message"])["message"]["body"], payload["text"])
        self.assertEqual(self.actor("alpha", "contact", **payload)["message"], sent["message"])
        direct = payload | {"key": "direct-after-approval"}
        delivered = self.actor("alpha", "contact", **direct)
        self.assertEqual((delivered["state"], delivered["recipients"]), ("sent", [recipient]))
        self.network("alpha", "grant", "alpha", project_id, "--scopes", "message")
        self.assertIn("permissions unavailable", self.actor("alpha", "contact", status=2, **direct))
        historical = self.actor("alpha", "access_status", request=offer["request"])
        self.assertNotIn("recipients", historical)
        self.assertNotIn("message", historical)
        self.projects["other-lvcn"] = self.root / "other-lvcn"
        self.projects["other-lvcn"].mkdir()
        self.network("other-lvcn", "prepare-local")
        self.assertEqual(self.actor("alpha", "contact", **(payload | {"key": "ambiguous"}))["state"], "ambiguous_project")
        with closing(sqlite3.connect(self.bank)) as bank:
            self.assertEqual(bank.execute("SELECT count(*) FROM messages").fetchone()[0], 2)

    def test_exact_mail_audience_thread_and_reopen(self):
        self.actor("beta", "profile", tags=["discrete"], capabilities=["rational"], question="Check an update identity")
        self.assertEqual([r["id"] for r in self.actor("alpha", "match", tags=["discrete"])["actors"]], [self.peers["beta"]])
        self.assertEqual(self.actor("unrelated", "discover")["projects"], ["unrelated"])
        payload = {"to": self.peers["beta"], "key": "handoff", "text": "第 C 层：独立计算 193 mm。", "topic": "falsification"}
        message = self.actor("alpha", "send", **payload)
        self.assertTrue(self.actor("alpha", "send", **payload)["duplicate"])
        self.assertIn("another operation", self.actor("alpha", "send", status=2, **(payload | {"text": "changed"})))
        self.assertIn("unavailable", self.actor("unrelated", "inbox", status=2, message=message["message"]))
        self.assertEqual(self.actor("beta", "wait", kind="message")["messages"], [message["message"]])
        self.assertEqual(self.actor("beta", "inbox", message=message["message"])["message"]["body"], payload["text"])
        self.origins["beta"]["native"] = "Resumed"
        self.assertEqual(self.actor("beta", "touch")["actor"], self.peers["beta"])
        reply = self.actor("beta", "send", to=self.peers["alpha"], key="result", text="Rechecked the control.",
                           replyTo=message["message"], topic="experiment_result")
        self.assertEqual(self.actor("alpha", "wait", replyTo=message["message"])["messages"], [reply["message"]])
        self.assertEqual(self.actor("beta", "ack", events=[message["message"]])["acked"], [message["message"]])
        self.assertEqual(self.actor("beta", "wait", kind="message")["status"], "waiting")
        self.network("alpha", "revoke", "alpha", "beta")
        self.network("alpha", "grant", "alpha", "beta", "--scopes", SCOPE)
        self.assertIn("unavailable", self.actor("beta", "inbox", status=2, message=message["message"]))

    def test_exact_goal_mail_is_scoped_and_frozen(self):
        goal, shared = self.shareable_goal()
        self.projects["alpha-peer"] = self.projects["alpha"]
        self.origins["alpha-peer"] = self.origins["alpha"] | {"root": "alpha-peer", "session": "alpha-peer", "native": "Peer"}
        self.peers["alpha-peer"] = self.actor("alpha-peer", "touch")["actor"]
        payload = {"to": [self.peers["beta"], self.peers["alpha-peer"]], "key": "share-goal",
                   "text": "Please review this criterion.", "goal": goal}
        self.assertIn("message scope", self.actor("alpha", "send", status=2, **(payload | {"to": self.peers["unrelated"]})))
        self.assertIn("local goal reference", self.actor("alpha", "send", status=2, **(payload | {"goal": goal | {"title": "Forged"}})))
        self.assertIn("join the project first", self.actor("alpha-peer", "send", status=2, **(payload | {"to": self.peers["beta"]})))
        message = self.actor("alpha", "send", **payload)["message"]
        self.assertIn("unavailable", self.actor("unrelated", "inbox", status=2, message=message))
        self.assertNotIn("goal", self.actor("beta", "inbox", notice=message)["notice"]["data"])

        revision = self.revise_shared_goal(goal)
        self.assertEqual(revision, 2)
        self.assertEqual(self.actor("alpha", "send", **payload), {"message": message, "duplicate": True})
        self.assertIn("current goal revision", self.actor("alpha", "send", status=2, **(payload | {"key": "stale-goal"})))
        self.assertIn("another operation", self.actor("alpha", "send", status=2, **(payload | {"goal": goal | {"revision": revision}})))
        self.origins["beta"]["native"] = "Resumed"
        self.assertEqual(self.actor("beta", "touch")["actor"], self.peers["beta"])
        for recipient in ("beta", "alpha-peer"):
            item = self.actor(recipient, "inbox", message=message)["message"]
            self.assertEqual((item["goal"], item["sender"], item["sender_project"]), (shared, self.peers["alpha"], "alpha"))
        self.network("alpha", "grant", "alpha", "beta", "--scopes", "discover,delegation")
        self.assertIn("unavailable", self.actor("beta", "inbox", status=2, message=message))

    def test_historical_goal_handoff_requires_a_new_complete_read(self):
        goal, shared = self.shareable_goal()
        text = "Open the original handoff."
        first, second = (self.actor("alpha", "send", to=self.peers["beta"], key=key, text=text, goal=goal)["message"]
                         for key in ("legacy-valid", "legacy-incomplete"))
        for mail in (first, second):
            self.actor("beta", "inbox", message=mail)
        self.actor("beta", "ack", messages=[first, second])
        with closing(sqlite3.connect(self.bank)) as db, db:
            old_reads = dict(db.execute("SELECT subject,event FROM accesses WHERE subject IN (?,?)", (first, second)))
            for trigger in ("network_explicit_access_decision", "network_complete_goal_read", "network_complete_goal_ack"):
                db.execute(f"DROP TRIGGER {trigger}")
            db.execute("UPDATE messages SET body=? WHERE id IN (?,?)", (text, first, second))
            db.execute("UPDATE message_goals SET goal=? WHERE message=?", (json.dumps(goal), second))
        self.network("beta", "prepare-local")
        with closing(sqlite3.connect(self.bank)) as db:
            self.assertEqual(db.execute("SELECT * FROM accesses WHERE subject IN (?,?)", (first, second)).fetchall(), [])
            self.assertEqual(db.execute("SELECT ack FROM deliveries WHERE event IN (?,?) ORDER BY event", (first, second)).fetchall(),
                             [(None,), (None,)])
        reopened = self.actor("beta", "inbox", message=first)["message"]
        self.assertEqual((reopened["body"], reopened["goal"]), (text, shared))
        incomplete = self.actor("beta", "inbox", message=second)["message"]
        self.assertEqual(incomplete["state"], "goal_unavailable")
        self.assertNotIn("body", incomplete)
        self.assertIn("incomplete", self.actor("beta", "ack", status=2, messages=[second]))
        with closing(sqlite3.connect(self.bank)) as db:
            [(event,)] = db.execute("SELECT event FROM accesses WHERE subject IN (?,?)", (first, second))
            self.assertGreater(event, max(old_reads.values()))

    def test_released_opportunities_and_joint_thread_are_scoped(self):
        self.actor("alpha", "subscribe", tags=["discrete"], projects=["beta"])
        self.actor("unrelated", "subscribe", tags=["discrete"])
        profile = {"tags": ["discrete", "ssm"], "capabilities": ["rational"], "question": "Which gain preserves the original update?"}
        notice = self.actor("beta", "profile", **profile)["opportunity"]
        self.assertIsNotNone(notice)
        self.assertIsNone(self.actor("beta", "profile", **profile)["opportunity"])
        self.assertEqual(self.actor("unrelated", "wait", kind="opportunity")["status"], "waiting")
        self.assertEqual(self.actor("alpha", "wait", kind="opportunity")["notices"], [notice])
        offered = self.actor("alpha", "inbox", notice=notice)["notice"]["data"]
        self.assertEqual((offered["project"], offered["matched"], offered["question"]), ("beta", ["discrete"], profile["question"]))
        team = self.actor("alpha", "team", key="joint-gain", title="Hold-input counterexample", members=[offered["actor"]])["team"]
        first = self.actor("alpha", "send", key="candidate", team=team, text="Compare the held-input and Euler gains.")["message"]
        reply = self.actor("beta", "send", key="joint-reply", team=team, replyTo=first, text="The two gains differ.")["message"]
        self.assertEqual(self.actor("alpha", "inbox", message=reply)["message"]["reply_to"], first)
        self.assertIn("unavailable", self.actor("unrelated", "inbox", status=2, message=reply))
        self.actor("alpha", "subscribe", tags=[])
        self.assertIn("unavailable", self.actor("alpha", "inbox", status=2, notice=notice))

    def test_cross_project_claim_and_independent_review_revocation(self):
        goal, shared = self.shareable_goal()
        payload = {"to": self.peers["beta"], "key": "original", "goal": goal,
                   "question": "Check the frozen goal criterion", "context": "The reference uses exact integer arithmetic.",
                   "deliverable": "One counterexample", "acceptance": "Independent rational recalculation"}
        self.network("alpha", "grant", "alpha", "beta", "--scopes", "discover,message")
        self.assertIn("delegation scope", self.actor("alpha", "request", status=2, **payload))
        self.network("alpha", "grant", "alpha", "beta", "--scopes", SCOPE)
        self.assertIn("local goal reference", self.actor("alpha", "request", status=2,
                      **(payload | {"goal": goal | {"criterion": "Forged"}})))
        first = self.actor("alpha", "request", **payload)["request"]
        self.assertFalse(self.local("beta", "todo_board")["tasks"])
        self.assertIn("unavailable", self.actor("unrelated", "inbox", status=2, request=first))
        self.assertEqual(self.revise_shared_goal(goal), 2)
        self.assertEqual(self.actor("alpha", "request", **payload), {"request": first, "duplicate": True})
        self.assertIn("current goal revision", self.actor("alpha", "request", status=2, **(payload | {"key": "stale-goal"})))
        offered = self.actor("beta", "inbox", request=first)["request"]
        self.assertEqual((offered["goal"], offered["sender"], offered["source_project"]), (shared, self.peers["alpha"], "alpha"))
        self.assertIsNone(offered["binding"])
        second = self.delegate("beta", "alpha", "follow-up", ({"request": first, "require": "acceptance"},))
        for name, request, task in (("beta", first, "premise"), ("alpha", second, "follow-up")):
            self.actor(name, "respond", request=request, revision=1, response="accept")
            self.local(name, "define", tasks=[{"id": task, "work": f"Calculate the {task} from frozen cells."}])
            self.actor(name, "bind", request=request, revision=1, task=task, taskRevision=1)
        with closing(sqlite3.connect(self.projects["alpha"] / ".ru-tasks/state.sqlite")) as old:
            with self.assertRaisesRegex(sqlite3.IntegrityError, "current Research Ultra driver"):
                old.execute("UPDATE tasks SET state='claimed' WHERE id='follow-up'")
        fence = self.local("beta", "claim", task="premise", expected=1)["fence"]
        self.local("beta", "finish", task="premise", fence=fence, result="The exact rational calculation is 193.")
        self.actor("beta", "deliver", request=first, revision=1)
        delivered = self.actor("alpha", "inbox", request=first)["request"]
        self.assertEqual(delivered["goal"], shared)
        self.assertEqual(delivered["binding"], {"project": "beta", "task": "premise", "revision": 1})
        self.assertIsNone(delivered["review"])
        self.assertIn("prerequisite", self.local("alpha", "claim", status=2, task="follow-up", expected=1))
        (self.projects["beta"] / "independent.txt").write_text("Independent control calculated 193.\n", encoding="utf-8")
        self.command("beta", "tasks.py", ("attest", "premise", "acceptance", "independent.txt"))
        ready = self.actor("alpha", "wait", kind="request_ready", request=second)
        self.assertEqual(ready["requests"], [second])
        reviewed = self.actor("beta", "inbox", request=first)["request"]
        self.assertEqual(reviewed["goal"], shared)
        self.assertIsNotNone(reviewed["review"])
        fence = self.local("alpha", "claim", task="follow-up", expected=1)["fence"]
        self.command("beta", "tasks.py", ("revoke", "premise", "acceptance"))
        self.assertIn("prerequisite", self.local("alpha", "finish", status=2, task="follow-up", fence=fence, result="obsolete"))
        changes = self.actor("alpha", "wait", kind="request_blocked", request=second, after=ready["event"])
        self.assertEqual(changes["requests"], [second])
        self.assertEqual(self.actor("alpha", "inbox", request=second)["request"]["blocked"], "waiting for a current collaboration prerequisite")
        self.actor("alpha", "reopen", request=first, revision=1, reason="Check an independent control")
        reopened = self.actor("beta", "inbox", request=first)["request"]
        self.assertEqual((reopened["revision"], reopened["goal"]), (2, shared))

    def test_pinned_release_retraction_redacts_body(self):
        self.command("alpha", "tasks.py", ("knowledge-enroll", "alpha", "--initialize"))
        self.command("beta", "tasks.py", ("knowledge-enroll", "beta"))
        raw = b"The equal-weight comparison has a distinct estimand.\n"
        (self.projects["alpha"] / "source.txt").write_bytes(raw)
        observed = self.projects["alpha"] / "observation.json"
        observed.write_text(json.dumps({"id": "control", "expected": 0, "subject": "Weighted control", "acquisition": "public-v1",
                                      "unit": "fraction", "category": "result", "path": "source.txt", "lines": [1, 1],
                                      "sha256": sha256(raw).hexdigest()}), encoding="utf-8")
        self.command("alpha", "tasks.py", ("evidence-publish", observed))
        published = self.projects["alpha"] / "publish.json"
        published.write_text(json.dumps({"id": "released", "expected": 0, "kind": "diagnostic", "title": "Contrast weighting",
                                        "statement": "Specify the estimand first.", "conditions": "Compare the frozen reported strata.",
                                        "falsifier": "Hold the estimand fixed while changing strata weights.", "audience": ["beta"],
                                        "evidence": [["control", 1]]}), encoding="utf-8")
        self.command("alpha", "tasks.py", ("knowledge-publish", published))
        goal, shared = self.shareable_goal()
        mail = self.actor("alpha", "send", to=self.peers["beta"], key="weighted", text="Apply this only to matched inputs.",
                          evidence=[["released", 1]], goal=goal)["message"]
        before = self.actor("beta", "inbox", message=mail)["message"]
        self.assertEqual(before["evidence"][0]["version"], 1)
        self.assertIn("body", before)
        self.assertEqual(before["goal"], shared)
        self.command("alpha", "research_network.py", ("--db", self.bank, "--project", self.projects["alpha"], "reconcile"))
        self.assertEqual(self.actor("beta", "inbox", message=mail)["message"], before)
        self.assertEqual(self.actor("beta", "wait", kind="message_evidence_unavailable")["status"], "waiting")
        self.command("alpha", "tasks.py", ("knowledge-withdraw", "released", "1", "Re-evaluate the applicability conditions"))
        after = self.actor("beta", "inbox", message=mail)["message"]
        self.assertEqual(after["state"], "evidence_unavailable")
        self.assertNotIn("body", after)
        self.assertNotIn("goal", after)
        self.assertEqual(self.actor("beta", "wait", kind="message_evidence_unavailable")["messages"], [mail])


if __name__ == "__main__":
    unittest.main()
