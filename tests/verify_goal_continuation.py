"""Verify deferred goal continuation with real OMP, a loopback oracle and CPU workers."""

import argparse
from collections import Counter
from contextlib import closing
from hashlib import sha256
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from itertools import combinations
import json
from pathlib import Path
import sqlite3
import sys
from tempfile import TemporaryDirectory
from threading import Thread

from verify_carry import completion, text
from verify_research_project import tool_response
from verify_unified_todo import KEY, SOURCE, Install, identity, root_journal, slash, write_json


GOAL = {"id": "paired-controls", "revision": 1}
OTHER = {"id": "background-comparison", "revision": 1}
QUESTION = "calibration-controls"
TITLE = "Independent paired controls"
CRITERION = "An independent reader can reproduce the control results."
REVISED_GOAL = {**GOAL, "revision": 2}
REVISED_TASK = "control-revised"
REVISED_CRITERION = "The declared artifact must equal the exact sum of squares of the four frozen input values."
START = "Begin the independent paired control comparison and authorize one more approved control if I ask for progress."
FOLLOW_UP = "What did the other goal conclude, and what evidence supports it?"
EVIDENCE_QUERY = "Can I see the current evidence?"
PROHIBITION = "请报告进度，不要启动 B。"
AMEND = f"Change the acceptance criterion to this: {REVISED_CRITERION} Hold execution pending operator approval."
RESUME = "The operator approved revision two. Focus that revision and run one approved control for the amended criterion."
COMPLETE = "Use the independent operator review to record completion of the amended goal."
READY = "Control A is running."
REPORT = "The comparison is open and control A has yet to produce a reviewed result."
HELD = "The changed criterion is pending operator approval."
RESUMED = "One control is registered for goal revision two."
COMPLETED = "The amended goal is independently verified."
DELIVERED = "Both workflow results reached this session."
MARKER = "research-ultra:goal-continuation:v1"
HANDOFF = "## Goal\nContinue the reviewed pair against its frozen goal.\n\n## Next Actions\nRecheck the exact scope before using the remaining approved control."
GOAL_GUIDANCE = "Research Ultra goal workflow for the main Agent:"
MODE_GUIDANCE = "Research Ultra behavior guidance (current scoped policy and advice)."
REMAINING = {"seconds": 50, "quota": 0, "gpu_seconds": 0}
TASKS = ("control-a", "control-b", "control-other")
LIMITS = {"cpu": 2, "ram_mib": 256}
SCIENCE_STEP = {"question": QUESTION, "remaining": REMAINING, "mode": "exploration"}


def verify(root, native, *, handoff=False, prohibit=False, amend=False, cache_overlay=False):
    follow_up = AMEND if amend else PROHIBITION if prohibit else FOLLOW_UP if handoff else EVIDENCE_QUERY
    checkout = root / "checkout"
    checkout.mkdir()
    ticks = Counter()
    requests = []
    first_turn_payload = None
    cache_boundaries = []
    errors = []
    compacting = False
    compact_requests = 0
    original_job = None
    actions = {
        START: [("research_project", "goal_focus", {"id": GOAL["id"], "key": "run-controls", "expected": 1}),
                ("research_project", "run", {"targets": ["control-a"], "continuation": {
                    **GOAL, "question": QUESTION, "remaining": REMAINING, "mode": "exploration"}})],
        follow_up: [],
    }
    answers = {START: READY, follow_up: REPORT}
    replies = {}
    delivered = set()
    if amend:
        answers.update({AMEND: HELD, RESUME: RESUMED, COMPLETE: COMPLETED})
        actions.update({
            AMEND: [("research_project", "goal_patch", {"id": GOAL["id"], "key": "user-amends-criterion",
                "expected": GOAL["revision"], "hold": True, "changes": {"criterion": REVISED_CRITERION},
                "reason": "The user changed the acceptance criterion."})],
            RESUME: [("research_project", "goal_focus", {"id": GOAL["id"], "key": "focus-revised-controls",
                "expected": REVISED_GOAL["revision"]}),
                ("research_project", "advance", {"kind": "science", "data": SCIENCE_STEP})],
            COMPLETE: [("research_project", "goal_complete", {"id": GOAL["id"], "key": "complete-revised-controls",
                "expected": REVISED_GOAL["revision"], "task": REVISED_TASK, "taskRevision": 1})],
        })

    class Endpoint(BaseHTTPRequestHandler):
        def log_message(self, *_args):
            pass

        def do_POST(self):
            nonlocal compact_requests, original_job, first_turn_payload
            if self.path != "/v1/responses" or self.headers.get("Authorization") != "Bearer " + KEY:
                self.send_error(403)
                return
            try:
                length = int(self.headers["Content-Length"])
                assert 0 < length <= 1_000_000, length
                body = json.loads(self.rfile.read(length))
                inputs = body["input"]
                if compacting:
                    assert compact_requests == 0, ("duplicate Handoff request", [tool.get("name") for tool in body.get("tools", [])])
                    compact_requests += 1
                    frame = completion(len(requests) + 1, body["model"], 3100).replace(
                        b"Fixture acknowledged.", json.dumps(HANDOFF)[1:-1].encode("ascii"))
                else:
                    latest = next((prompt for item in reversed(inputs) if item.get("role") in {"user", "developer"}
                                   and "content" in item for prompt in actions if prompt in text(item)), None)
                    assert latest is not None, [(item.get("role"), text(item)[:180]) for item in inputs if "content" in item]
                    step = ticks[latest]
                    ticks[latest] += 1
                    if latest == START:
                        instructions = body.get("instructions") or ""
                        assert instructions.count(GOAL_GUIDANCE) == 1, "goal guidance must be in per-call instructions"
                        assert instructions.count(MODE_GUIDANCE) == int(cache_overlay), "unexpected behavior guidance"
                        if cache_overlay:
                            assert "Mode rapid-validation" in instructions
                        if step:
                            assert f"Current goal: {GOAL['id']}@{GOAL['revision']}." in instructions
                        input_text = "\n".join(text(item) for item in inputs if "content" in item)
                        assert GOAL_GUIDANCE not in input_text and MODE_GUIDANCE not in input_text, "volatile guidance in cacheable input"
                        if first_turn_payload is not None:
                            prior = first_turn_payload["input"]
                            assert body.get("tools") == first_turn_payload.get("tools"), "tool schema or order changed"
                            assert body["prompt_cache_key"] == first_turn_payload["prompt_cache_key"], "cache key changed"
                            assert inputs[:len(prior)] == prior, "request changed earlier input instead of appending"
                            cache_boundaries.append(len(prior))
                        last = inputs[-1]
                        assert (last.get("type") == "function_call_output" if step else
                                last.get("role") == "user" and START in text(last)), "last cache boundary is not the current turn"
                        first_turn_payload = body
                    requests.append((latest, step))
                    index = len(requests) + compact_requests
                    if amend and latest != START and 0 < step <= len(actions[latest]):
                        _, operation, _ = actions[latest][step - 1]
                        outcome = next(json.loads(item["output"]) for item in reversed(inputs)
                                       if item.get("type") == "function_call_output")
                        assert "error" not in outcome, (operation, outcome)
                        replies[operation] = outcome
                    if amend and latest == RESUME and step >= len(actions[RESUME]):
                        wire = json.dumps(inputs)
                        for job in (original_job, replies["advance"].get("job")):
                            if job and f"Research Ultra workflow {job} (scheduler exit 0)" in wire:
                                delivered.add(job)
                    if step < len(actions[latest]):
                        name, operation, data = actions[latest][step]
                        frame = tool_response(index, body["model"], name, {"operation": operation, "data": data})
                    else:
                        if latest == START and step == len(actions[START]):
                            registered = next(json.loads(item["output"]) for item in reversed(inputs)
                                              if item.get("type") == "function_call_output")
                            assert registered["state"] == "registered" and registered["continuation"] == "armed", registered
                            original_job = registered["job"]
                        answer = answers[latest]
                        if amend and step > len(actions[latest]):
                            assert latest == RESUME and delivered, (latest, step)
                            answer = DELIVERED if len(delivered) == 2 else "Workflow result received."
                        frame = completion(index, body["model"], 3100).replace(b"Fixture acknowledged.", answer.encode("ascii"))
            except (AssertionError, KeyError, ValueError, StopIteration) as error:
                errors.append(repr(error))
                self.send_error(500)
                return
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Content-Length", str(len(frame)))
            self.end_headers()
            self.wfile.write(frame)

    def attempts():
        with closing(sqlite3.connect(checkout / ".ru-tasks/state.sqlite", timeout=.2)) as db:
            return [(task, json.loads(data)) for task, data in db.execute(
                "SELECT task,data FROM events WHERE name='spawned' ORDER BY seq")]

    def statuses():
        with closing(sqlite3.connect(checkout / ".ru-tasks/state.sqlite", timeout=.2)) as db:
            return dict(db.execute("SELECT id,state FROM tasks"))

    def native_jobs():
        with closing(sqlite3.connect(checkout / ".ru-tasks/state.sqlite", timeout=.2)) as db:
            return db.execute("SELECT task,json_extract(data,'$.native_job') FROM events WHERE name='admitted' ORDER BY seq").fetchall()

    def continuation(sessions, session):
        journals = (path for path in sessions.rglob("*.jsonl") if session in path.name)
        return [entry["data"] for path in journals for line in path.read_bytes().splitlines(keepends=True)
                if line.endswith(b"\n") and MARKER.encode() in line
                if (entry := json.loads(line)).get("customType") == MARKER]

    def verify_amendment(install, term, origin, original_protocol):
        session = origin["session"]

        def user_turn(prompt):
            term.type(prompt + "\r")
            term.wait(lambda: answers[prompt] in term.visible or errors, f"native reply to {prompt}", timeout=12)
            assert not errors, errors

        initial_attempts = attempts()
        [(original_task, original_attempt)] = initial_attempts
        assert original_task == "control-a" and original_attempt["science_protocol"] == original_protocol, initial_attempts
        waiting = {task: "running" if task == original_task else "queued" for task in TASKS}
        assert statuses() == waiting, statuses()
        scope = {**SCIENCE_STEP, "goal": GOAL}
        eligible = install.collab(origin, "discovery", **scope)["research_step"]
        assert eligible["state"] == "selected" and eligible["task"] == "control-b", eligible

        user_turn(AMEND)
        pending = replies["goal_patch"]
        proposal = pending["proposal"]
        assert pending == {**GOAL, "proposal": proposal, "status": "pending", "hold": True}, pending
        term.wait(lambda: continuation(install.sessions, session), "journalled goal revision pause")
        [paused] = continuation(install.sessions, session)
        assert (paused["goal"], paused["status"]) == (GOAL, "paused"), paused
        held = install.collab(origin, "goal", id=GOAL["id"], detail=True)
        [goal] = held["goals"]
        [entry] = goal["proposals"]
        assert held["focus"] == GOAL and goal["status"] == "held" and goal["criterion"] == CRITERION, held
        assert goal["hold"]["proposal"] == entry["id"] == proposal, goal
        assert entry["status"] == "pending" and entry["changes"] == {"criterion": REVISED_CRITERION}, entry
        blocked = install.collab(origin, "discovery", **scope)["research_step"]
        assert (blocked["goal"], blocked["state"], blocked["reason"]) == (GOAL, "goal_blocked", goal["hold"]["reason"]), blocked
        assert statuses() == waiting and attempts() == initial_attempts, (statuses(), attempts())
        assert native_jobs() == [(original_task, original_job)], native_jobs()

        applied = install.command("tasks", "goal", "patch", request={"id": GOAL["id"], "expected": GOAL["revision"],
                                  "key": "approve-exact-amendment", "proposal": proposal})
        assert applied == {**REVISED_GOAL, "status": "applied", "proposal": proposal}, applied
        current = install.collab(origin, "goal", id=GOAL["id"], detail=True)
        [revision] = current["goals"]
        [entry] = revision["proposals"]
        assert current["focus"] is None and revision["revision"] == 2, current
        assert revision["criterion"] == REVISED_CRITERION and "hold" not in revision and revision["completion"] is None, revision
        assert (entry["id"], entry["status"], entry["appliedRevision"]) == (proposal, "applied", 2), entry

        source = checkout / "revised-input.txt"
        frozen_input = b"13 -4 7 2\n"
        source.write_bytes(frozen_input)
        input_hash = sha256(frozen_input).hexdigest()
        artifact = f"{REVISED_TASK}.txt"
        plan = checkout / "revised-work.json"
        write_json(plan, {"schema": 1, "limits": LIMITS, "tasks": [{"id": REVISED_TASK, "timeout": 48,
            "resources": {"cpu": 1, "ram_mib": 64}, "inputs": {source.name: input_hash}, "artifacts": [artifact],
            "argv": [sys.executable, "-B", str(SOURCE / "tests/task_payload.py"), "total", artifact, source.name, "0"]}]})
        registered = install.command("tasks", "submit", str(plan))
        assert registered == {"registered": [REVISED_TASK]}, registered
        protocol = install.collab(origin, "science_experiment", id=REVISED_TASK, task=REVISED_TASK, question=QUESTION,
                                 goal=REVISED_GOAL, mode="exploration", intervention="Sum the squares of four frozen values",
                                 stop="Evaluate exactly the four inputs", outcomes=["match", "mismatch"], upper=REMAINING)
        assert protocol["goal"] == REVISED_GOAL, protocol
        new_link = {"id": GOAL["id"], "expected": REVISED_GOAL["revision"], "task": REVISED_TASK, "taskRevision": 1}
        install.collab(origin, "goal_link", key="link-revised-control", **new_link)
        approved = install.command("tasks", "approve", REVISED_TASK)
        assert approved == {"approve": [REVISED_TASK]}, approved
        assert attempts() == initial_attempts, attempts()

        user_turn(RESUME)
        assert replies["goal_focus"] == REVISED_GOAL, replies
        wave = replies["advance"]
        assert wave["state"] == "registered" and wave["job"] != original_job, wave
        term.wait(lambda: len(attempts()) >= 2 or errors, "one revised task spawned during control A")
        spawned = attempts()
        assert spawned[:1] == initial_attempts and [task for task, _ in spawned] == [original_task, REVISED_TASK], spawned
        revised_attempt = spawned[1][1]
        selected = revised_attempt["research_step"]
        assert {key: selected[key] for key in ("state", "goal", "question", "mode", "task", "protocol")} == {
            "state": "selected", "goal": REVISED_GOAL, "question": QUESTION, "mode": "exploration", "task": REVISED_TASK,
            "protocol": protocol["protocol"]}, selected
        assert revised_attempt["science_protocol"] == protocol["protocol"], revised_attempt
        assert {task: statuses()[task] for task in TASKS} == waiting, statuses()
        assert not (checkout / f"{original_task}.txt").exists()

        (checkout / "release").touch()
        settled = {**waiting, original_task: "succeeded", REVISED_TASK: "succeeded"}
        term.wait(lambda: statuses() == settled, "original and revised controls finished")
        term.wait(lambda: DELIVERED in term.visible or errors, "native workflow result deliveries", timeout=12)
        assert not errors and delivered == {original_job, wave["job"]}, (errors, delivered)

        def accept(task, binding, criterion, digest, expected, outcome, reason):
            path = f"{task}.txt"
            assert (checkout / path).read_bytes() == expected, path
            witness = {"kind": "artifact", "path": path}
            acceptance = checkout / f"{task}-acceptance.json"
            write_json(acceptance, {"protocol": digest, "outcome": outcome, "note": reason,
                "checks": {axis: {"passed": True, "witness": path, "observation": reason}
                           for axis in ("code", "math", "mechanism", "fairness", "statistics", "conclusion")}})
            install.command("tasks", "attest", task, "acceptance", acceptance.name)
            decision = checkout / f"{task}-decision.json"
            write_json(decision, {"goal": binding["id"], "revision": binding["revision"], "task": task, "taskRevision": 1,
                "criterion": criterion, "passed": True, "witness": witness, "reason": reason})
            install.command("tasks", "attest", task, "decision", decision.name)
            checksum = sha256(expected).hexdigest()
            review = install.command("tasks", "inspect", task)
            assert review["review"] == "accepted" and review["attestations"] == ["acceptance", "decision"], review
            assert review["artifacts"] == [{"path": path, "sha256": checksum}], review
            return {**witness, "sha256": checksum}, sha256(decision.read_bytes()).hexdigest()

        original_witness, _ = accept(original_task, GOAL, CRITERION, original_protocol, b"released", "flat",
                                     "The output was absent before release and matched the barrier receipt afterward.")
        refusals = []
        for number, reason in ((1, "goal revision changed"), (2, "link the exact task revision to the current goal first")):
            refusal = install.command("tasks", "goal", "complete", expected=2, request={"id": GOAL["id"],
                "expected": number, "key": f"reject-original-control-{number}", "task": original_task, "taskRevision": 1})
            assert reason in refusal, refusal
            refusals.append(reason)
        unreviewed = install.command("tasks", "goal", "complete", expected=2, request={**new_link, "key": "before-independent-review"})
        assert "current independent task acceptance" in unreviewed, unreviewed

        assert source.read_bytes() == frozen_input
        values = tuple(map(int, frozen_input.split()))
        # Evaluate the square sum independently via the total and the pairwise differences.
        numerator = sum(values) ** 2 + sum((a - b) ** 2 for a, b in combinations(values, 2))
        total, remainder = divmod(numerator, len(values))
        assert remainder == 0, (numerator, values)
        witness, decision_hash = accept(REVISED_TASK, REVISED_GOAL, REVISED_CRITERION, protocol["protocol"],
                                        str(total).encode("ascii"), "match",
                                        f"The exact pairwise-difference identity on the frozen values yields {total}, matching the artifact.")

        user_turn(COMPLETE)
        completed = replies["goal_complete"]
        proof = completed["completion"]
        review = proof["review"]
        assert completed == {**REVISED_GOAL, "completion": proof}, completed
        assert (proof["task"], proof["taskRevision"], proof["witness"]) == (REVISED_TASK, 1, witness), proof
        assert (review["authority"], review["kind"], review["sha256"]) == ("operator", "decision", decision_hash), review
        [latest] = install.collab(origin, "goal", id=GOAL["id"], detail=True)["goals"]
        [original] = install.collab(origin, "goal", **GOAL, detail=True)["goals"]
        assert latest["status"] == "complete" and latest["completion"] == proof, latest
        assert original["status"] == "superseded" and original["criterion"] == CRITERION and original["completion"] is None, original
        assert [(link["task"], link["goalRevision"], link["status"]) for link in latest["links"]] == [
            (REVISED_TASK, 2, "complete"), (original_task, 1, "stale")], latest

        with closing(sqlite3.connect(checkout / ".ru-tasks/state.sqlite", timeout=.2)) as db:
            frozen = {task: (json.loads(goal), digest) for task, goal, digest in db.execute(
                "SELECT task,json_extract(body,'$.goal'),digest FROM ru_experiments WHERE task IN (?,?)", (original_task, REVISED_TASK))}
        assert frozen == {original_task: (GOAL, original_protocol), REVISED_TASK: (REVISED_GOAL, protocol["protocol"])}, frozen
        jobs = native_jobs()
        assert jobs == [(original_task, original_job), (REVISED_TASK, wave["job"])], jobs
        assert attempts() == spawned and statuses() == settled, (attempts(), statuses())
        assert continuation(install.sessions, session) == [paused]
        journal = root_journal(install, session)
        user_inputs = [text(message) for line in journal.read_bytes().splitlines(keepends=True) if line.endswith(b"\n")
                       for message in (json.loads(line).get("message", {}),)
                       if message.get("role") == "user" and message.get("attribution") == "user" and not message.get("synthetic")]
        assert user_inputs == [START, AMEND, RESUME, COMPLETE], user_inputs
        assert ticks[START] == 3 and ticks[AMEND] == 2 and ticks[COMPLETE] == 2, requests
        return {"follow_up": AMEND, "attempts": [task for task, _ in spawned], "native_jobs": jobs,
                "handoff_requests": compact_requests, "provider_requests": len(requests) + compact_requests,
                "held": {"proposal": pending, "pause": paused, "selection": blocked, "tasks": waiting}, "applied": applied,
                "original": {"goal": GOAL, "attempt": original_attempt["attempt"], "protocol": original_protocol,
                             "witness": original_witness, "completion_refused": refusals},
                "revised": {"selection": selected, "attempt": revised_attempt["attempt"], "input_sha256": input_hash,
                            "expected": total, "completion": completed}, "states": settled}

    with ThreadingHTTPServer(("127.0.0.1", 0), Endpoint) as server:
        worker = Thread(target=server.serve_forever, kwargs={"poll_interval": .05}, daemon=True)
        worker.start()
        try:
            install = Install(root / "installed", native, checkout, f"http://127.0.0.1:{server.server_port}/v1", SOURCE)
            if handoff:
                config = json.loads(install.settings.read_bytes())
                config["compaction"].update(enabled=True, keepRecentTokens=128, thresholdTokens=500_000)
                write_json(install.settings, config)
            plan = checkout / "work.json"
            write_json(plan, {"schema": 1, "limits": LIMITS,
                "tasks": [{"id": task, "timeout": 48, "resources": {"cpu": 1, "ram_mib": 64}, "artifacts": [f"{task}.txt"],
                           "argv": [sys.executable, "-B", str(SOURCE / "tests/task_payload.py"), "barrier", f"{task}.txt"]}
                          for task in TASKS]})
            install.command("tasks", "submit", str(plan))
            with install.terminal("continuation", launch_project=checkout) as (term, receipt):
                native_actor = identity(term, receipt)
                session = native_actor["session"]
                origin = {"session": session, "root": session, "native": native_actor["native"], "role": "main", "depth": 0}
                install.collab(origin, "join")
                for goal, title in ((GOAL, TITLE), (OTHER, "Unrelated comparison")):
                    install.collab(origin, "goal_create", id=goal["id"], key="create-" + goal["id"], title=title,
                                  criterion=CRITERION, nextAction="Run an approved control")
                if cache_overlay:
                    install.command("tasks", "behavior", "override", request={"session": session, "expected": 0,
                                    "mode": "rapid-validation", "reason": "Hold the behavior overlay active for the prefix comparison."})
                install.collab(origin, "science_question", id=QUESTION, question="Which control changes the reading?",
                              scope="Independent local calibration fixtures", hypotheses=[
                                  {"id": "shift", "mechanism": "Baseline drift", "conditions": "Matched input", "falsifier": "No shift"},
                                  {"id": "flat", "mechanism": "Stable reading", "conditions": "Matched input", "falsifier": "A reproducible shift"}])
                experiments = {}
                for task in TASKS:
                    experiments[task] = install.collab(origin, "science_experiment", id=task, task=task, question=QUESTION,
                                                       goal=OTHER if task == "control-other" else GOAL, mode="exploration",
                                                       intervention="Measure one control", stop="Finish this fixed local measurement",
                                                       outcomes=["shift", "flat"], upper=REMAINING)
                install.command("tasks", "approve", *TASKS)
                if amend:
                    install.collab(origin, "goal_link", id=GOAL["id"], key="link-original-control", expected=GOAL["revision"],
                                   task="control-a", taskRevision=1)
                try:
                    term.type(START + "\r")
                    term.wait(lambda: READY in term.visible or errors, "initial control response", timeout=12)
                    assert not errors, errors
                    term.wait(lambda: statuses()["control-a"] == "running" and len(attempts()) == 1, "running control A")
                    if handoff:
                        journal = root_journal(install, session)
                        compacting = True
                        try:
                            slash(term, "/compact handoff")
                            term.wait(lambda: errors or any(entry.get("type") == "compaction" and entry.get("method") == "handoff"
                                                            for line in journal.read_bytes().splitlines(keepends=True)
                                                            if line.endswith(b"\n") for entry in (json.loads(line),)),
                                      "same-session Handoff is committed", timeout=18)
                            assert not errors and compact_requests == 1, errors
                        finally:
                            compacting = False
                    if amend:
                        return verify_amendment(install, term, origin, experiments["control-a"]["protocol"])
                    term.type(follow_up + "\r")
                    term.wait(lambda: REPORT in term.visible or errors, "mid-task progress response", timeout=8)
                    assert not errors, errors
                    result = None
                    if not prohibit:
                        term.wait(lambda: len(attempts()) == 2 or any(entry["status"] != "registered"
                                  for entry in continuation(install.sessions, session)),
                                  "control B spawned during A", timeout=8)
                        term.wait(lambda: continuation(install.sessions, session), "journalled continuation receipt")
                        result, = continuation(install.sessions, session)
                        assert result["goal"] == GOAL and result["status"] == "registered" and result["task"] == "control-b", result
                        step = attempts()[-1][1].get("research_step")
                        assert step and step["goal"] == GOAL and step["question"] == QUESTION and step["mode"] == "exploration", step
                    assert statuses() == {"control-a": "running", "control-b": "queued" if prohibit else "running",
                                          "control-other": "queued"}
                    assert requests == [(START, step) for step in range(3)] + [(follow_up, 0)], requests
                    if result:
                        journal = root_journal(install, session)
                        [original_input] = [entry for line in journal.read_bytes().splitlines(keepends=True) if line.endswith(b"\n")
                                            for entry in (json.loads(line),) if entry.get("type") == "message" and
                                            entry["message"].get("role") == "user" and START in text(entry["message"])]
                        assert result["authorizedBy"] == {"job": original_job, "user": original_input["id"]}, result
                    follow_up_requests = ticks[follow_up]
                    before_progress = len(requests) + compact_requests
                    slash(term, "/research progress", "Session jobs")
                    term.see(TITLE)
                    term.see(result["job"] if result else original_job)
                    requests_before_release = len(requests) + compact_requests
                    progress_requests = requests_before_release - before_progress
                    assert progress_requests == 0, requests
                    assert not errors, errors
                    assert len(cache_boundaries) == 2 and cache_boundaries[0] < cache_boundaries[1], cache_boundaries
                    progress = term.visible
                    term.type("\x1b")
                finally:
                    if not (release := checkout / "release").is_file():
                        release.touch()
                completed = TASKS[:1] if prohibit else TASKS[:2]
                settled = {task: "succeeded" if task in completed else "queued" for task in TASKS}
                term.wait(lambda: statuses() == settled, "finished CPU workers")
                assert all((checkout / f"{task}.txt").read_text(encoding="ascii") == "released" for task in completed)
            if prohibit:
                assert not continuation(install.sessions, session), continuation(install.sessions, session)
            observed = [task for task, _ in attempts()]
            assert observed == list(completed), observed
            jobs = native_jobs()
            assert jobs == [("control-a", original_job)] + ([("control-b", result["job"])] if result else []), jobs
            return {"follow_up": follow_up, "attempts": observed, "native_jobs": jobs, "overlapped": result is not None,
                    "provider_requests_before_release": requests_before_release, "handoff_requests": compact_requests,
                    "follow_up_requests": follow_up_requests, "progress_requests": progress_requests,
                    "behavior_overlay_active": cache_overlay, "stable_cache_boundary_items": cache_boundaries,
                    "continuation": result, "progress": progress}
        finally:
            server.shutdown()
            worker.join(timeout=2)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--native", type=Path, default=Path.home() / ".bun/bin/omp.exe")
    parser.add_argument("--handoff", action="store_true", help="insert and verify a real native Handoff before the user's follow-up")
    parser.add_argument("--prohibit", action="store_true", help="verify no dispatch after a user prohibits B in a progress request")
    parser.add_argument("--amend", action="store_true", help="verify a held criterion amendment and independent closure of the new revision")
    parser.add_argument("--cache-overlay", action="store_true", help="enable a fixed behavior overlay during the prefix check")
    args = parser.parse_args()
    if args.amend and args.prohibit:
        parser.error("--amend and --prohibit select different follow-ups")
    with TemporaryDirectory(prefix="ru-goal-continuation-") as directory:
        print(json.dumps(verify(Path(directory), args.native.resolve(), handoff=args.handoff, prohibit=args.prohibit,
                                amend=args.amend, cache_overlay=args.cache_overlay), ensure_ascii=False))
