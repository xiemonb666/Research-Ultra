"""Scripted native OMP regression for task-scoped mail and external completion.

Each Agent route reads its own tool results before acting. The Responses server
scripts choices without forwarding requests. The external process, session, and
ledger are native. This receipt covers the engineering path.
"""

import argparse
from fractions import Fraction
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Event
from time import monotonic, time

from verify_carry import completion, text
from verify_research_project import tool_response
from verify_unified_todo import (Install, LEDGER, MODELS, SOURCE, db_rows, identity, is_native_task_label,
                                 lookup_tool, project_tool, publish, recorded_answer, responses, root_journal,
                                 slash, spawn, write_json)

LEAD = "RU_SCOPED_LEAD_8476"
PEER = "RU_SCOPED_PEER_2839"
RESUME = "RU_SCOPED_RECOVER_9430"
DONE = "Verified the exact department counterexample."
RECOVERED = "Reopened the review after the independent correction."
COUNTS = "202 391 120 205\n"
FIT = "external-rows"
TASK = "counterexample"
EVIDENCE = "department-c"


def difference(record):
    a, b, c, d = map(int, record["text"].split())
    return Fraction(a, a + b) - Fraction(c, c + d)


def review(record):
    a, b, c, d = map(int, record["text"].split())
    left, right = a * (c + d), c * (a + b)
    assert left < right
    return f"The universal claim fails: {left} < {right} in department C."


class Route:
    def __init__(self):
        self.calls = []
        self.armed = {lane: Event() for lane in (LEAD, PEER)}
        self.continued = Event()
        self.timings = {}
        self.wait = {}
        self.messages = {}

    def ready(self, lane, output, task, key):
        assert set(output) == {"status", "task", "event", "at", key}, output
        assert output["status"] == "ready" and output["task"] == task, output
        assert output["event"] > 0 and output["at"] > 0, output
        [item] = output[key]
        self.wait[lane] = output["event"]
        self.timings[lane] = round((time() - output["at"]) * 1000, 1)
        return item

    def peer(self, results):
        step = len(results)
        if step == 0:
            return project_tool("join")
        if step == 1:
            return project_tool("subscribe", task=FIT)
        if step == 2:
            self.armed[PEER].set()
            return lookup_tool("wait", task=FIT, kind="task_completed", seconds=16)
        if step == 3:
            self.continued.set()
            notice = self.ready(PEER, results[2], FIT, "notices")
            return lookup_tool("inbox", notice=notice, task=FIT)
        if step == 4:
            notice = results[3]["notice"]
            assert notice["kind"] == "task_completed" and notice["state"] == "succeeded", notice
            return project_tool("claim", task=TASK, expected=1, carry=False)
        if step == 5:
            assert results[4]["fence"] == 1, results[4]
            return lookup_tool("packet", task=TASK, evidence=[[EVIDENCE, 1]], reserve=4096)
        if step == 6:
            [record] = results[5]["records"]
            gap = difference(record)
            assert gap < 0
            [lead] = [member["parent"] for member in results[0]["members"] if member["id"] == results[0]["actor"]]
            assert lead
            proof = f"Department C gives {gap}. Please check the original two counts before accepting."
            return project_tool("send", to=lead, task=TASK, key="counterexample", text=proof,
                                topic="falsification", evidence=[[EVIDENCE, 1]])
        if step == 7:
            sent = results[6]
            assert sent["duplicate"] is False and sent["live"] is False
            self.messages[PEER] = sent["message"]
            return lookup_tool("wait", task=TASK, replyTo=sent["message"], seconds=9)
        if step == 8:
            reply = self.ready("reply", results[7], TASK, "messages")
            return lookup_tool("inbox", message=reply)
        if step == 9:
            message = results[8]["message"]
            assert message["id"] == results[7]["messages"][0] and message["reply_to"] == results[6]["message"], message
            assert message["sender"] in results[6]["recipients"] and message["evidence"] == [[EVIDENCE, 1]], message
            assert message["body"] == review(results[5]["records"][0]), message
            return project_tool("finish", task=TASK, fence=results[4]["fence"], result=message["body"])
        if step == 10:
            assert results[9]["state"] == "succeeded", results[9]
            return project_tool("ack", notices=results[2]["notices"], messages=[results[8]["message"]["id"]])
        assert step == 11 and results[-1]["acked"] == results[7]["messages"]
        assert results[-1]["notices_acked"] == results[2]["notices"]
        return None

    def lead(self, results):
        step = len(results)
        if step == 0:
            return project_tool("join")
        if step == 1:
            return project_tool("define", tasks=[
                {"id": "study", "group": True, "work": "Check the universal department claim."},
                {"id": TASK, "parent": "study", "work": "Check female vs. male rates in department C.",
                 "deps": [{"task": FIT, "require": "execution"}]},
                {"id": "follow-up", "parent": "study", "work": "Extend only a reviewed result.",
                 "deps": [{"task": TASK, "require": "acceptance"}]},
            ])
        if step == 2:
            return spawn("Counterexample", "research-challenger", PEER)
        if step == 3:
            self.armed[LEAD].set()
            return lookup_tool("wait", task=TASK, kind="message", seconds=24)
        if step == 4:
            message = self.ready(LEAD, results[3], TASK, "messages")
            self.messages[LEAD] = message
            return lookup_tool("inbox", message=message)
        if step == 5:
            message = results[4]["message"]
            assert message["task"] == TASK and message["id"] == results[3]["messages"][0], message
            assert message["topic"] == "falsification" and message.get("evidence"), message
            return lookup_tool("packet", evidence=message["evidence"], reserve=4096)
        if step == 6:
            [record] = results[5]["records"]
            gap = difference(record)
            lead_claim = results[4]["message"]["body"]
            assert gap < 0 and lead_claim.startswith(f"Department C gives {gap}."), lead_claim
            parent = results[4]["message"]
            return project_tool("send", to=parent["sender"], task=TASK, key="independent-check", replyTo=parent["id"],
                                text=review(record), topic="review", evidence=parent["evidence"])
        if step == 7:
            return project_tool("ack", messages=results[3]["messages"])
        if step == 8:
            return "wait", {}
        if step == 9:
            return lookup_tool("deliverable", task=TASK)
        assert step == 10 and results[-1] == {"result": review(results[5]["records"][0]), "independently_accepted": False}, results[-1]
        return None

    def recover(self, results):
        step = len(results)
        if step == 0:
            return lookup_tool("wait", task=TASK, kind="message", seconds=0)
        if step == 1:
            return lookup_tool("inbox", message=self.ready(RESUME, results[0], TASK, "messages"))
        if step == 2:
            message = results[1]["message"]
            assert message["id"] == results[0]["messages"][0] and message["topic"] == "review", message
            self.messages[RESUME] = message["id"]
            return project_tool("reopen", task=TASK, expected=1, reason=message["body"])
        if step == 3:
            assert results[2]["state"] == "queued" and results[2]["revision"] == 2, results[2]
            return project_tool("ack", messages=results[0]["messages"])
        assert step == 4 and results[-1]["acked"] == results[0]["messages"], results[-1]
        return None

    def __call__(self, serial, body):
        assert serial <= 32, "coordination request ceiling"
        model = body["model"]
        if is_native_task_label(body):
            self.calls.append(("label", len(json.dumps(body))))
            return completion(serial, model, 3100).replace(b"Fixture acknowledged.", b"<title>Test department C</title>")
        inputs = body["input"]
        positions = [(index, lane) for index, item in enumerate(inputs) if item.get("role") == "user"
                     for lane in (LEAD, PEER, RESUME) if lane in text(item)]
        assert positions, "no registered prompt"
        start, lane = positions[-1]
        self.calls.append((lane, len(json.dumps(body))))
        assert model == MODELS[int(lane == PEER)] and body.get("reasoning", {}).get("effort") == "max"
        outputs = [item["output"] for item in inputs[start + 1:] if item.get("type") == "function_call_output"]
        # Native task and wait results can be prose; mailbox functions always return JSON.
        parsed = [json.loads(value) if value.startswith("{") else value for value in outputs]
        assert not any(isinstance(item, dict) and "error" in item for item in parsed), parsed
        handler = {LEAD: self.lead, PEER: self.peer, RESUME: self.recover}[lane]
        call = handler(parsed)
        if call is not None:
            return tool_response(serial, model, *call)
        answer = RECOVERED if lane == RESUME else DONE
        return completion(serial, model, 3100).replace(b"Fixture acknowledged.", answer.encode("ascii"))


def verify(root, native, route, url):
    work = root / "workspace"
    work.mkdir()
    install = Install(root / "candidate", native, work, url, SOURCE)
    ledger = work / LEDGER
    artifact = work / "counts.txt"
    plan = work / "plan.json"
    write_json(plan, {"schema": 1, "limits": {"cpu": 1, "ram_mib": 256, "agent": 3},
                      "tasks": [{"id": FIT, "artifacts": [artifact.name]}]})
    install.command("tasks", "submit", str(plan))
    install.command("tasks", "approve", FIT)
    marker = ledger.parent / "events.signal"
    observer = {"session": "independent-review", "root": "independent-review", "native": "Review", "role": "main", "depth": 0}
    reviewer = install.collab(observer, "join")["actor"]
    expected = Fraction(202, 593) - Fraction(120, 325)
    assert expected == Fraction(-1102, 38545)
    with subprocess.Popen([sys.executable, "-B", "-c", "from pathlib import Path; import sys; "
                           "assert sys.stdin.read() == 'proceed'; Path(sys.argv[1]).write_text(sys.argv[2])",
                           str(artifact), COUNTS], cwd=work, stdin=subprocess.PIPE, env=install.env) as external:
        try:
            install.command("tasks", "adopt", FIT, f"pid-{external.pid}")
            with install.terminal("original") as (term, receipt):
                active = identity(term, receipt)
                slash(term, LEAD)
                for arm in route.armed.values():
                    assert arm.wait(10), "native scope did not start waiting"
                # Filesystem activity, including a forged signal, must perform no research step.
                marker.touch()
                assert not route.continued.wait(.30) and not artifact.exists()
                external.communicate(input=b"proceed", timeout=4)
                assert external.returncode == 0 and artifact.read_text() == COUNTS
                publish(install, EVIDENCE, artifact, 1)
                assert install.command("tasks", "finish-external", FIT)["state"] == "succeeded"
                term.wait(lambda: recorded_answer(install, active["session"], DONE), DONE, timeout=20)
        finally:
            if external.poll() is None:
                external.kill()
    assert route.messages[PEER] == route.messages[LEAD] and all(0 <= n < 8000 for n in route.timings.values()), route.timings
    live = dict(active, root=active["session"], role="main", depth=0)
    lead_actor = install.collab(live, "join")["actor"]
    journal = root_journal(install, active["session"])
    review = work / "independent.txt"
    review.write_text(f"Independent Fraction control: {expected}\n", encoding="ascii")
    install.command("tasks", "attest", TASK, "acceptance", review.name)
    install.command("tasks", "revoke", TASK, "acceptance")
    blocked = install.command("tasks", "collaborate", request={"origin": live, "action": "claim", "data": {"task": "follow-up"}}, expected=2)
    assert "acceptance" in blocked, blocked
    intent = dict(to=lead_actor, task=TASK, key="reopen-after-review", topic="review",
                  text="Independent acceptance was revoked. Reopen the task before using the result downstream.")
    before = len(route.calls)
    sent = install.collab(observer, "send", **intent)
    duplicate = install.collab(observer, "send", **intent)
    assert duplicate["duplicate"] and duplicate["message"] == sent["message"] and len(route.calls) == before
    assert sent["recipients"] == [lead_actor] and reviewer != lead_actor
    resumed_at = monotonic()
    with install.terminal("recovery", session=journal) as (term, receipt):
        assert identity(term, receipt)["session"] == active["session"]
        slash(term, RESUME)
        term.wait(lambda: recorded_answer(install, active["session"], RECOVERED), RECOVERED, timeout=14)
    assert route.messages[RESUME] == sent["message"]
    row, = db_rows(ledger, "SELECT state FROM tasks WHERE id=?", (TASK,))
    assert row["state"] == "queued", row
    acknowledged = db_rows(ledger, "SELECT message,ack FROM ru_delivery ORDER BY message")
    assert len(acknowledged) == 3 and all(row["ack"] is not None for row in acknowledged), acknowledged
    terminal, = db_rows(ledger, "SELECT seq FROM events WHERE task=? AND name='succeeded'", (FIT,))
    assert terminal["seq"] == route.wait[PEER]
    return {"release": install.release, "decision_source": "scripted_omp_tool_results", "oracle": str(expected),
            "loopback_requests": len(route.calls),
            "request_bytes": sum(size for _, size in route.calls), "paid_requests": 0,
            "provider_token_usage": None, "event_to_model_ms": route.timings, "recovery_ms": round((monotonic() - resumed_at)*1000, 1),
            "session": active["session"], "events": route.wait, "messages": route.messages, "completion_pid": external.pid,
            "downstream_blocked_before_reopen": True}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--native", type=Path, default=Path.home() / ".bun/bin/omp.exe")
    parser.add_argument("--receipt", type=Path)
    args = parser.parse_args()
    if os.name != "nt":
        parser.error("this gate requires Windows ConPTY")
    native = args.native.resolve(strict=True)
    route = Route()
    with TemporaryDirectory(prefix="ru-scoped-events-", ignore_cleanup_errors=True) as directory, responses(route) as (url, failures):
        try:
            report = verify(Path(directory).resolve(), native, route, url)
        except AssertionError as error:
            if failures:
                raise AssertionError(f"{error}\nLocal response errors: {failures}") from None
            raise
        assert not failures, failures
    if args.receipt:
        write_json(args.receipt, report)
    print("PASS: Scripted OMP external completion, exact mailbox reads, and shared task recovery.")
    print(json.dumps(report, sort_keys=True))


if __name__ == "__main__":
    main()
