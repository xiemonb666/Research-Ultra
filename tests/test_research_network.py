"""Contract tests for scoped mail, durable identity and cross-project acceptance fences."""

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

    def local(self, name, action, status=0, **data):
        return self.command(name, "tasks.py", ("collaborate",), {"origin": self.origins[name], "action": action, "data": data}, status=status)

    def delegate(self, sender, receiver, key, deps=()):
        return self.actor(sender, "request", to=self.peers[receiver], key=key, question="Check a discrete update identity",
                          context="The reference is exact integer arithmetic.", deliverable="One counterexample",
                          acceptance="Independent rational recalculation", deps=list(deps))["request"]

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
        for project in ("alpha", "beta"):
            self.command(project, "tasks.py", ("knowledge-enroll", project))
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
        self.assertEqual(decide("alpha", message, "timeout")["state"], "approved")
        [grant] = self.network("unrelated", "inspect")["grants"]
        self.assertEqual(grant["scopes"], ["discover", "message"])
        stale = self.actor("unrelated", "access_request", session="alpha", scopes=["impact"], key="revoked")["request"]
        self.network("alpha", "revoke", "alpha", "unrelated")
        self.assertEqual(decide("alpha", stale, "timeout")["state"], "stale")
        self.assertIn("message scope", self.actor("unrelated", "send", status=2, to=self.peers["alpha"], key="still-blocked", text="Blocked"))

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
        first = self.delegate("alpha", "beta", "original")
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
        self.assertIn("prerequisite", self.local("alpha", "claim", status=2, task="follow-up", expected=1))
        (self.projects["beta"] / "independent.txt").write_text("Independent control calculated 193.\n", encoding="utf-8")
        self.command("beta", "tasks.py", ("attest", "premise", "acceptance", "independent.txt"))
        ready = self.actor("alpha", "wait", kind="request_ready", request=second)
        self.assertEqual(ready["requests"], [second])
        fence = self.local("alpha", "claim", task="follow-up", expected=1)["fence"]
        self.command("beta", "tasks.py", ("revoke", "premise", "acceptance"))
        self.assertIn("prerequisite", self.local("alpha", "finish", status=2, task="follow-up", fence=fence, result="obsolete"))
        changes = self.actor("alpha", "wait", kind="request_blocked", request=second, after=ready["event"])
        self.assertEqual(changes["requests"], [second])
        self.assertEqual(self.actor("alpha", "inbox", request=second)["request"]["blocked"], "waiting for a current collaboration prerequisite")

    def test_pinned_release_retraction_redacts_body(self):
        for name in ("alpha", "beta"):
            self.command(name, "tasks.py", ("knowledge-enroll", name))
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
        mail = self.actor("alpha", "send", to=self.peers["beta"], key="weighted", text="Apply this only to matched inputs.", evidence=[["released", 1]])["message"]
        before = self.actor("beta", "inbox", message=mail)["message"]
        self.assertEqual(before["evidence"][0]["version"], 1)
        self.assertIn("body", before)
        self.command("alpha", "research_network.py", ("--db", self.bank, "--project", self.projects["alpha"], "reconcile"))
        self.assertEqual(self.actor("beta", "inbox", message=mail)["message"], before)
        self.assertEqual(self.actor("beta", "wait", kind="message_evidence_unavailable")["status"], "waiting")
        self.command("alpha", "tasks.py", ("knowledge-withdraw", "released", "1", "Re-evaluate the applicability conditions"))
        after = self.actor("beta", "inbox", message=mail)["message"]
        self.assertEqual(after["state"], "evidence_unavailable")
        self.assertNotIn("body", after)
        self.assertEqual(self.actor("beta", "wait", kind="message_evidence_unavailable")["messages"], [mail])


if __name__ == "__main__":
    unittest.main()
