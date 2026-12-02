"""Mailbox regressions exercised through the project and scheduler entry points."""

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from test_tasks import Store
from harness_operations import read_snapshot
from research_mail import record_notice
from research_project import Project
from scientific_discovery import AXES, Discovery
from task_protocol import TaskError, attest, fingerprint, sha256
from tasks import external


class ResearchMail(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, {key: "" for key in ("OMP_RU_KNOWLEDGE_DB", "OMP_RU_NETWORK_DB",
                                                                      "OMP_RU_ASSETS_DB", "OMP_RU_ASSETS_NETWORK")}))
        directory = tempfile.TemporaryDirectory(prefix="ru-mail-")
        self.addCleanup(directory.cleanup)
        self.project = Path(directory.name).resolve()
        self.origins = [
            {"session": "main", "root": "main", "native": "Lead", "role": "main", "depth": 0},
            {"session": "sol", "root": "main", "native": "Sol", "parent": "Lead", "role": "research-collaborator", "depth": 1},
            {"session": "astra", "root": "main", "native": "Astra", "parent": "Lead", "role": "research-challenger", "depth": 1},
            {"session": "other", "root": "other", "native": "Other", "role": "main", "depth": 0},
        ]
        with Store(self.project, create=True):
            pass
        self.actor = [self.op(index, "join")["actor"] for index in range(len(self.origins))]

    def op(self, index, action, **data):
        read = action in ("inbox", "inbox_tip", "mail_wait", "board")
        with Store(self.project, read_only=read) as store, (read_snapshot(store) if read else store.tx()):
            project = Project(store, setup=action == "join")
            actor, main = project.participant(self.origins[index], join=action == "join")
            return project.execute(actor, main, action, data)

    def notices(self, index):
        return self.op(index, "inbox").get("notices", [])

    def publish(self, record, file, *, expected=0, requires=()):
        with Store(self.project) as store, store.tx():
            item = Project(store).evidence.publish({"id": record, "expected": expected, "category": "observation",
                "subject": "Recorded signal", "acquisition": "series-a", "unit": "mm", "path": file.name,
                "sha256": sha256(file), "lines": [1, 1], "requires": list(requires)})
        return [item["id"], item["version"]]

    def question(self):
        self.op(0, "science_question", id="signal", question="Which mechanism changes the signal?", scope="Instrument trial",
                hypotheses=[{"id": "drift", "mechanism": "Calibration changes", "conditions": "Warm fixture", "falsifier": "Stable control"},
                            {"id": "gain", "mechanism": "Gain changes", "conditions": "Cold fixture", "falsifier": "Stable sensitivity"}])

    def experiment(self, task, *, custodian=None):
        data = {"id": "trial", "task": task, "question": "signal", "intervention": "Compare both fixtures",
                "controls": {"positive": "Known shift", "negative": "Unchanged fixture"}, "stop": "One observation",
                "outcomes": ["change", "stable"], "predictions": {"drift": ["change"], "gain": ["stable"]},
                "upper": {"seconds": 5, "quota": 0, "gpu_seconds": 0}}
        if custodian is None:
            return self.op(0, "science_experiment", **data)["protocol"]
        with Store(self.project) as store, store.tx():
            return Discovery(store).experiment(data | {"custodian": custodian}, allow_custodian=True)["protocol"]

    def test_exact_citations_and_recorded_reply_audience(self):
        self.op(0, "define", tasks=[{"id": "study", "work": "Compare the fixtures."}])
        self.question()
        protocol = self.experiment("study")
        file = self.project / "calibration.txt"
        file.write_text("signal 4\n", encoding="ascii")
        initial = self.publish("calibration", file)
        science = {"question": "signal", "hypothesis": "drift", "experiment": "trial", "protocol": protocol}
        request = {"to": self.actor[2], "key": "first", "task": "study", "text": "Compare the original calibration.",
                   "evidence": [initial], "science": science}
        first = self.op(1, "send", **request)["message"]
        file.write_text("signal 7\n", encoding="ascii")
        updated = self.publish("calibration", file, expected=1)
        duplicate = self.op(1, "send", **request)
        self.assertEqual((duplicate["message"], duplicate["duplicate"]), (first, True))
        with self.assertRaisesRegex(TaskError, "different content"):
            self.op(1, "send", **(request | {"evidence": [updated]}))
        with self.assertRaisesRegex(TaskError, "references are unavailable"):
            self.op(1, "send", **(request | {"key": "bad-protocol", "science": science | {"protocol": fingerprint("other")}}))
        message, = self.op(2, "inbox")["messages"]
        self.assertEqual((message["evidence"], message["science"]), ([initial], science))
        reply = {"task": "study", "replyTo": first, "key": "reply", "text": "Keep the negative control."}
        with self.assertRaisesRegex(TaskError, "original message audience"):
            self.op(2, "send", to=self.actor[0], **reply)
        with self.assertRaisesRegex(TaskError, "operator visibility"):
            self.op(2, "send", to=self.actor[1], visibility="operator", **reply)
        with self.assertRaisesRegex(TaskError, "conversation"):
            self.op(3, "send", to=self.actor[1], **reply)
        accepted = self.op(2, "send", to=self.actor[1], priority=2, **reply)
        self.assertNotIn("live_target", accepted)
        message, = self.op(1, "inbox")["messages"]
        self.assertEqual(message["reply_to"], first)
        summary, = self.op(2, "inbox", task="study", mode="summary")["messages"]
        self.assertEqual(summary["preview"], "Compare the original calibration.")
        self.assertNotIn("evidence", summary)
        self.assertNotIn("science", summary)
        self.assertEqual(self.op(2, "inbox", message=first)["message"]["evidence"], [initial])

    def test_scoped_summary_pagination_and_full_read_after_ack(self):
        self.op(0, "define", tasks=[{"id": "study", "work": "Compare the fixtures."},
                                    {"id": "other", "work": "Inspect the monitor."}])
        body = "Signal\n\ttrend " + "λ" * 200
        records = [self.op(1, "send", to=self.actor[2], task=task, key=f"msg-{index}", text=body if index == 2 else str(index),
                           priority=2 if index == 3 else 0, topic="evidence_request")["message"]
                   for index, task in enumerate(("study", "other", "study", "study"))]
        first, unrelated, long, newest = records
        self.assertEqual([row["id"] for row in self.op(2, "inbox")["messages"]], [newest, first, unrelated, long])
        page = self.op(2, "inbox", task="study", mode="summary", limit=2)
        self.assertEqual(([row["id"] for row in page["messages"]], page["more"], page["next_before"]), ([newest, long], True, long))
        summary = page["messages"][1]
        self.assertEqual((summary["topic"], summary["task"]), ("evidence_request", "study"))
        self.assertTrue(summary["preview"].startswith("Signal trend ") and summary["preview"].endswith("…"))
        self.assertLessEqual(len(summary["preview"]), 160)
        self.assertNotIn("body", summary)
        self.assertEqual([m["id"] for m in self.op(2, "inbox", task="study", before=page["next_before"])["messages"]], [first])
        forward = self.op(2, "inbox", task="study", after=first, limit=1)
        self.assertEqual(([row["id"] for row in forward["messages"]], forward["next_after"]), ([long], long))
        self.assertEqual([m["id"] for m in self.op(2, "inbox", task="study", after=forward["next_after"])["messages"]], [newest])
        self.op(2, "ack", messages=[long])
        self.assertEqual([row["id"] for row in self.op(2, "inbox", task="study")["messages"]], [newest, first])
        exact = self.op(2, "inbox", message=long)["message"]
        self.assertEqual((exact["id"], exact["body"], exact["event"]), (long, body, summary["event"]))
        for actor, query in ((2, {"message": unrelated, "task": "study"}), (1, {"message": long}), (3, {"message": long})):
            with self.assertRaisesRegex(TaskError, "not addressed"):
                self.op(actor, "inbox", **query)

    def test_addressed_wait_scopes_to_task_thread_unacked_event_and_kind(self):
        self.op(0, "define", tasks=[{"id": "study", "work": "Compare both regimes."},
                                    {"id": "other", "work": "Inspect a separate regime."}])
        root = self.op(1, "send", to=self.actor[2], task="study", key="root", text="Can you check the negative control?")["message"]
        root_event = self.op(2, "inbox", message=root)["message"]["event"]
        self.op(2, "ack", messages=[root])
        self.op(3, "subscribe", task="study")
        self.op(2, "send", to=self.actor[1], task="other", key="unrelated", text="Unrelated task.")
        self.op(2, "send", to=self.actor[1], task="study", key="off-thread", text="Separate conversation.")
        waiting = {"status": "waiting"}
        self.assertEqual(self.op(1, "mail_wait", task="study", after=root_event, replyTo=root), waiting)
        reply_args = {"to": self.actor[1], "task": "study", "key": "reply", "text": "The control matches.",
                      "replyTo": root, "topic": "experiment_result"}
        reply = self.op(2, "send", **reply_args)["message"]
        receipt = self.op(1, "mail_wait", task="study", after=root_event, replyTo=root)
        with Store(self.project, read_only=True) as store:
            event = store.db.execute("SELECT seq,at FROM events WHERE name='message_committed' AND json_extract(data,'$.message')=?",
                                     (reply,)).fetchone()
            self.assertEqual(receipt, {"status": "ready", "task": "study", "event": event["seq"], "at": event["at"], "messages": [reply]})
        self.assertEqual(self.op(2, "send", **reply_args), {"message": reply, "duplicate": True, "recipients": []})
        self.assertEqual(self.op(1, "mail_wait", task="study", after=receipt["event"], replyTo=root), waiting)
        self.assertEqual(self.op(1, "mail_wait", task="study", replyTo=root, kind="notice"), waiting)
        self.assertEqual(self.op(1, "mail_wait", task="other", replyTo=root), waiting)
        self.assertEqual(self.op(3, "mail_wait", task="study", replyTo=root), waiting)
        self.assertEqual(self.op(3, "mail_wait", task="study"), waiting)
        self.assertEqual(self.op(3, "inbox", task="study", replyTo=root), {"messages": [], "more": False})
        nested = self.op(1, "send", to=self.actor[2], task="study", key="nested", text="Check the units.", replyTo=reply)["message"]
        self.assertEqual(self.op(2, "mail_wait", task="study", replyTo=root, kind="message")["messages"], [nested])
        self.assertEqual([m["id"] for m in self.op(2, "inbox", replyTo=root)["messages"]], [nested])
        self.op(1, "ack", messages=[reply])
        self.assertEqual(self.op(1, "mail_wait", task="study", replyTo=root), waiting)
        self.assertEqual(self.op(1, "inbox", message=reply, replyTo=root)["message"]["reply_to"], root)

    def test_legacy_read_filters_parent_id_without_creating_tables(self):
        self.op(0, "define", tasks=[{"id": "study", "work": "Compare the fixtures."}])
        with Store(self.project) as store, store.tx():
            first = store.db.execute("INSERT INTO ru_messages(sender,request,task,body,priority,scope) VALUES(?,?,?,?,0,?)",
                                     (self.actor[1], "parent", "study", "Earlier direct mail", self.actor[2])).lastrowid
            reply = store.db.execute("INSERT INTO ru_messages(sender,request,task,body,priority,scope,reply_to) VALUES(?,?,?,?,0,?,?)",
                                     (self.actor[1], "legacy-reply", "study", "Legacy direct mail", self.actor[3], first)).lastrowid
            store.db.executemany("INSERT INTO ru_delivery(message,recipient) VALUES(?,?)",
                                 [(first, self.actor[2]), (reply, self.actor[3])])
            commit = store.event("study", "message_committed", {"actor": self.actor[1], "message": first})
        self.assertEqual(self.op(3, "inbox_tip"), {"latest": reply})
        message, = self.op(3, "inbox")["messages"]
        self.assertEqual((message["id"], message["reply_to"], message["body"]), (reply, None, "Legacy direct mail"))
        self.assertEqual(self.op(3, "inbox", message=reply)["message"], message)
        self.assertEqual(self.op(3, "mail_wait", task="study"), {"status": "waiting"})
        self.assertEqual(self.op(2, "mail_wait", task="study")["event"], commit)
        self.assertEqual(self.op(3, "inbox", replyTo=first)["messages"], [])
        with Store(self.project, read_only=True) as store:
            self.assertIsNone(store.db.execute("SELECT 1 FROM sqlite_schema WHERE name IN ('ru_message_refs','ru_mail_notices')").fetchone())
            self.assertIsNone(store.db.execute("SELECT 1 FROM sqlite_schema WHERE name='ru_message_event'").fetchone())

    def test_transfer_notice_is_atomic_idempotent_and_fenced(self):
        self.op(0, "define", tasks=[{"id": "review", "work": "Examine the rival mechanism."}])
        first = self.op(1, "claim", task="review")
        with self.assertRaisesRegex(RuntimeError, "abort transition"):
            with Store(self.project) as store, store.tx():
                project = Project(store)
                project.execute(self.actor[1], False, "transfer", first | {"to": self.actor[2]})
                raise RuntimeError("abort transition")
        self.assertEqual(self.notices(2), [])
        second = self.op(1, "transfer", to=self.actor[2], **first)
        notice, = self.notices(2)
        self.assertEqual((notice["kind"], notice["task"], notice["fence"], notice["revision"]),
                         ("task_transferred", "review", second["fence"], 1))
        with Store(self.project) as store, store.tx():
            record_notice(store, notice["event"])
        self.assertEqual(self.notices(2), [notice])
        self.assertEqual(self.op(2, "inbox_tip"), {"latest": None, "notice_latest": notice["id"]})
        self.assertEqual(self.op(0, "inbox_tip"), {"latest": None})
        third = self.op(2, "transfer", task="review", fence=second["fence"], to=self.actor[3])
        self.assertEqual(self.notices(2), [])
        self.assertEqual(self.op(2, "inbox_tip"), {"latest": None})
        current, = self.notices(3)
        self.assertEqual(current["fence"], third["fence"])
        with self.assertRaisesRegex(TaskError, "not addressed"):
            self.op(2, "ack", notices=[current["id"]])
        self.assertEqual(self.op(3, "ack", notices=[current["id"]])["notices_acked"], [current["id"]])
        self.assertEqual(self.notices(3), [])

    def test_gate_release_coalesces_and_requires_current_offer(self):
        self.op(0, "define", tasks=[{"id": "source", "work": "Collect the primary signal."},
            {"id": "follow", "work": "Audit the independently accepted signal.", "deps": [{"task": "source", "require": "acceptance"}]}])
        offer = self.op(0, "assign", task="follow", expected=1, fence=0, to=self.actor[1])
        self.op(2, "subscribe", task="follow")
        self.op(0, "finish", result="Execution finished.", **self.op(0, "claim", task="source"))
        self.assertEqual(self.notices(1), [])
        proof = self.project / "review.txt"
        proof.write_text("Independent review accepted the controls.", encoding="ascii")
        with Store(self.project) as store:
            attest(store, "source", "acceptance", proof.name)
            first, = self.notices(1)
            self.assertEqual((first["kind"], first["dependency"], first["fence"]),
                             ("dependency_released", "source", offer["fence"]))
            attest(store, "source", "acceptance", proof.name)
            self.assertEqual(self.notices(1), [first])
            attest(store, "source", "acceptance", None)
            self.assertEqual(self.op(1, "inbox_tip"), {"latest": None})
            attest(store, "source", "acceptance", proof.name)
        newest, = self.notices(1)
        self.assertGreater(newest["event"], first["event"])
        self.assertEqual(self.notices(2), [])
        self.op(1, "ack", notices=[first["id"]])
        self.assertEqual(self.notices(1), [newest])
        self.op(0, "assign", task="follow", expected=1, fence=offer["fence"], to=self.actor[2])
        self.assertEqual(self.notices(1), [])
        self.assertEqual(self.notices(2), [])

    def test_scheduler_terminal_and_exact_withdrawal_follow_separate_scopes(self):
        file = self.project / "signal.txt"
        file.write_text("signal 4\n", encoding="ascii")
        evidence = self.publish("signal", file)
        with Store(self.project) as store:
            store.submit({"schema": 1, "limits": {"cpu": 1, "ram_mib": 256, "agent": 3}, "tasks": [{"id": "probe"}]})
        self.question()
        with Store(self.project) as store, store.tx():
            Project(store).evidence.bind("probe", [evidence])
        protocol = self.experiment("probe")
        self.op(0, "define", tasks=[{"id": "replica", "work": "Review the calibration lineage.",
                                    "deps": [{"task": "probe", "require": "execution"}]}])
        self.op(3, "subscribe", task="probe")
        self.op(2, "subscribe", task="replica")
        with Store(self.project) as store:
            store.approve(["probe"])
            external(store, "probe", reference="native-trial")
            external(store, "probe")
        notice, = self.notices(3)
        self.assertEqual((notice["kind"], notice["state"], notice["science"]["protocol"]), ("experiment_completed", "succeeded", protocol))
        self.assertEqual(self.op(3, "inbox_tip"), {"latest": None})
        self.op(3, "unsubscribe", task="probe")
        self.op(3, "subscribe", task="probe")
        self.assertEqual(self.notices(3), [])
        claim = self.op(1, "claim", task="replica")
        with Store(self.project) as store, store.tx():
            Project(store).evidence.withdraw(*evidence, "Retired after calibration review")
        owner, = self.notices(1)
        subscriber, = self.notices(3)
        self.assertEqual((owner["kind"], owner["task"], owner["fence"], owner["evidence"]),
                         ("evidence_withdrawn", "replica", claim["fence"], [evidence]))
        self.assertEqual((subscriber["task"], subscriber["evidence"]), ("probe", [evidence]))
        self.assertNotIn("fence", subscriber)
        self.assertEqual(self.notices(2), [])
        self.op(1, "release", **claim)
        self.assertEqual(self.op(1, "inbox_tip"), {"latest": None})

    def test_plain_external_completion_wakes_subscriber_and_has_notice_cursor(self):
        with Store(self.project) as store:
            store.submit({"schema": 1, "limits": {"cpu": 1, "ram_mib": 256, "agent": 3}, "tasks": [{"id": "probe"}]})
            store.approve(["probe"])
        self.op(3, "subscribe", task="probe")
        self.op(2, "subscribe", task="probe")
        self.op(2, "unsubscribe", task="probe")
        with Store(self.project) as store:
            external(store, "probe", reference="external-probe")
            self.assertEqual(self.op(3, "mail_wait", task="probe"), {"status": "waiting"})
            external(store, "probe")
        notice, = self.notices(3)
        self.assertEqual((notice["kind"], notice["task"], notice["state"]), ("task_completed", "probe", "succeeded"))
        receipt = self.op(3, "mail_wait", task="probe", kind="task_completed")
        self.assertEqual((receipt["event"], receipt["notices"]), (notice["event"], [notice["id"]]))
        self.assertEqual(self.op(3, "inbox", task="probe", mode="summary")["notices"],
                         [{key: notice[key] for key in ("id", "event", "task", "kind", "revision")}])
        self.assertEqual(self.op(3, "inbox", task="probe", noticeAfter=notice["id"]), {"messages": [], "more": False})
        self.assertEqual(self.op(3, "inbox_tip"), {"latest": None})
        self.assertEqual(self.op(3, "inbox_tip", includeSubscriptions=True), {"latest": None, "notice_latest": notice["id"]})
        self.assertEqual(self.op(2, "mail_wait", task="probe"), {"status": "waiting"})
        self.assertEqual(self.op(3, "mail_wait", task="probe", after=receipt["event"]), {"status": "waiting"})
        self.op(3, "ack", notices=[notice["id"]])
        self.assertEqual(self.op(3, "inbox", task="probe", notice=notice["id"]), {"notice": notice})
        with self.assertRaisesRegex(TaskError, "not addressed"):
            self.op(2, "inbox", notice=notice["id"])
        self.assertEqual(self.op(3, "mail_wait", task="probe"), {"status": "waiting"})

    def test_failed_scientific_review_uses_committed_current_gate(self):
        self.op(0, "define", tasks=[{"id": "study", "work": "Compare the fixtures."}])
        self.question()
        protocol = self.experiment("study")
        self.op(2, "subscribe", task="study")
        self.op(1, "finish", result="The fixtures have different behavior.", **self.op(1, "claim", task="study"))
        completed = self.op(2, "mail_wait", task="study", kind="experiment_completed")
        proof = self.project / "review.json"
        checks = {axis: {"passed": axis != "fairness", "witness": "deliverable", "observation": "Unmatched fixture"} for axis in AXES}
        proof.write_text(json.dumps({"protocol": protocol, "checks": checks, "failure": "design", "note": "Match the fixture"}), encoding="ascii")
        with Store(self.project) as store:
            with self.assertRaisesRegex(TaskError, "checks rejected"):
                attest(store, "study", "acceptance", proof.name)
            self.assertEqual(self.op(2, "mail_wait", task="study", kind="review_failed"), {"status": "waiting"})
            attest(store, "study", "evidence", proof.name)
            receipt = self.op(2, "mail_wait", task="study", kind="review_failed", after=completed["event"])
            result = next(notice for notice in self.notices(2) if notice["kind"] == "review_failed")
            self.assertEqual((receipt["event"], receipt["notices"]), (result["event"], [result["id"]]))
            self.assertEqual((result["state"], result["science"]["protocol"]), ("rejected", protocol))
            page = self.op(2, "inbox", task="study", mode="summary", limit=1)
            self.assertEqual((page["notices"][0]["id"], page["notices_next_before"]), (result["id"], result["id"]))
            earlier, = self.op(2, "inbox", task="study", noticeBefore=page["notices_next_before"])["notices"]
            self.assertEqual(earlier["id"], completed["notices"][0])
            self.assertEqual(self.op(3, "mail_wait", task="study", kind="review_failed"), {"status": "waiting"})
            attest(store, "study", "evidence", None)
        self.assertEqual(self.op(2, "mail_wait", task="study", kind="review_failed"), {"status": "waiting"})

    def test_newly_sealed_thread_and_citation_ancestry_are_unavailable(self):
        file = self.project / "cases.txt"
        file.write_text("sequestered cases\n", encoding="ascii")
        source = self.publish("cases", file)
        public_file = self.project / "derived.txt"
        public_file.write_text("analyst notes\n", encoding="ascii")
        derived = self.publish("derived", public_file, requires=[source])
        self.op(0, "define", tasks=[{"id": "protected", "work": "Evaluate the frozen case inventory.", "evidence": [source]},
                                    {"id": "public", "work": "Discuss the public fixture."}])
        self.question()
        protected = self.op(1, "send", to=self.actor[2], task="protected", key="before-seal", text="Task discussion before custody.")["message"]
        first = self.op(1, "send", to=self.actor[2], key="cites-derivation", text="Review the cited provenance.", evidence=[derived])["message"]
        reply = self.op(2, "send", to=self.actor[1], key="responded", text="The original provenance is decisive.", replyTo=first)["message"]
        with Store(self.project) as store, store.tx():
            legacy = store.db.execute("""INSERT INTO ru_messages(sender,request,task,body,priority,scope,reply_to)
                VALUES(?,?,?,?,0,?,?)""", (self.actor[1], "legacy-cross-task", "public", "Reply to earlier custody mail.",
                                         self.actor[2], protected)).lastrowid
            store.db.execute("INSERT INTO ru_delivery(message,recipient) VALUES(?,?)", (legacy, self.actor[2]))
            store.event("public", "message_committed", {"actor": self.actor[1], "message": legacy})
        protocol = self.experiment("protected", custodian={"publicKey": "ssh-ed25519 " + "A" * 68,
            "evaluatorSha256": fingerprint("custodian"), "casesSha256": sha256(file)})
        for index in (1, 2):
            self.assertEqual(self.op(index, "inbox_tip"), {"latest": None})
            self.assertEqual(self.op(index, "inbox")["messages"], [])
            self.assertEqual(self.op(index, "board")["unread"], 0)
            self.assertEqual(self.op(index, "mail_wait", task="protected"), {"status": "waiting"})
            self.assertEqual(self.op(index, "inbox", mode="summary", task="protected")["messages"], [])
        self.assertEqual(self.op(2, "mail_wait", task="public"), {"status": "waiting"})
        for index, message in ((2, protected), (2, first), (1, reply), (2, legacy)):
            with self.assertRaisesRegex(TaskError, "not addressed"):
                self.op(index, "inbox", message=message)
        for refs in ({"evidence": [derived]}, {"science": {"experiment": "trial", "protocol": protocol}}):
            with self.assertRaisesRegex(TaskError, "references are unavailable"):
                self.op(1, "send", to=self.actor[2], key="new", text="Review the protected reference.", **refs)
        with self.assertRaisesRegex(TaskError, "protected research threads"):
            self.op(1, "send", to=self.actor[2], task="protected", priority=2, key="urgent", text="Urgent custody discussion.")
        self.op(1, "transfer", to=self.actor[2], **self.op(1, "claim", task="protected"))
        self.assertEqual(self.notices(2), [])


if __name__ == "__main__":
    unittest.main()
