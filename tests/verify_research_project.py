"""Verify the normal RU tools and native delegation in a Windows ConPTY."""

from contextlib import closing
from hashlib import sha256
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from itertools import count
import json
import os
from pathlib import Path
import subprocess
import sqlite3
import sys
import tempfile
from threading import Event, Thread
from unittest.mock import patch

from verify_carry import KEY, completion, safe_env, text
from verify_control_center import Terminal

SOURCE = Path(__file__).resolve().parents[1]
CHILD = "RU_CHILD_PROJECT_2B7B"
NESTED = "RU_NESTED_PROJECT_623A"
LEAF = "RU_LEAF_PROJECT_863C"
LEAF_RESULT = "The independent negative control is 193 mm."
MAIN = "Validate the local collaboration tools."
SIMPLE = "What is 17 plus 25?"
TEAM_MAIL = "The equal-count control retains rank."
DIRECT_MAIL = "The matched deletion gives the independent control."
OFFLOAD = "RU_OFFLOAD_PHASE_E16B"
RECLAIM = "RU_RECLAIM_PHASE_D71C"
STALE = "RU_WITHDRAWAL_PHASE_456F"
NEAR = "RU_NEAR_AUTO_LIMIT_F812"
RECOVER = "RU_POST_MAINTENANCE_893B"
ADVANCE = "RU_ADAPTIVE_WAVE_581C"
MAIL = "RU_IDLE_MAIL_4E2A"
MAIL_NOTICE = "RU_IDLE_NOTICE_C7E1"
MAIL_NEXT = "RU_IDLE_NEW_MAIL_A4D0"
MAIL_FOLLOW = "RU_IDLE_MAIL_FOLLOW_9B13"
MAIL_TEXT = "Read the independent note on another turn."
MAIL_TIP = "Research Ultra has unread project mail."
NEXT_MAIL_TEXT = "Check the follow-up calibration note."
NOTICE_TIP = "Research Ultra has an actionable project notice."
IDLE_SEND = "RU_ACTIONABLE_IDLE_MAIL_8F25"
IDLE_BODY = "Review the updated calibration before using it."
COALESCED_BODY = "The second urgent update has a separate durable receipt."
URGENT_POINTER = "Research Ultra urgent project mail #"
LIMIT = 50_000
HANDOFF_TEXT = "## Goal\nRecover the exact current 193 mm control before judging the 200 mm limit.\n\n## Next Actions\nRefetch reserve-check from the project ledger."
OLD_TEXT = "Old exploratory control, not part of current acceptance."
CURRENT_CONTROL = "Current negative control 193 mm stays in evidence."
BLIND = "RU_COMMON_BLIND_3AAD"
LOCAL_BLIND_KEY = "ru-local-blind-check"
SEALED = {"gpt-6.2-sol": "SOL_PRIVATE_A9E4", "gpt-6.2-astra": "ASTRA_PRIVATE_B87F"}
SKB_BODY = "Compare unequal-basis weights before attributing the gap to the solver."
PRIVATE_DONOR = "RU_PRIVATE_DONOR_3AFF"


def tool_response(index, model, name, arguments):
    return tools_response(index, model, [(name, arguments)])


def tools_response(index, model, calls):
    items, events = [], []
    for position, (name, arguments) in enumerate(calls):
        identifier = str(index) if position == 0 else f"{index}_{position}"
        item = {"id": f"fc_{identifier}", "call_id": f"call_{identifier}", "type": "function_call", "name": name,
                "arguments": json.dumps(arguments), "status": "completed"}
        items.append(item)
        events.extend([("output_item.added", {"output_index": position, "item": {**item, "arguments": "", "status": "in_progress"}}),
                       ("function_call_arguments.delta", {"output_index": position, "item_id": item["id"], "delta": item["arguments"]}),
                       ("output_item.done", {"output_index": position, "item": item})])
    response = {"id": f"resp_{index}", "object": "response", "model": model, "status": "completed", "output": items,
                "usage": {"input_tokens": 3100, "output_tokens": 42, "total_tokens": 3142,
                          "input_tokens_details": {"cached_tokens": 0}, "output_tokens_details": {"reasoning_tokens": 0}}}
    events.append(("completed", {"response": response}))
    return "".join(f"event: response.{kind}\ndata: " + json.dumps({"type": f"response.{kind}", "sequence_number": sequence, **body})
                   + "\n\n" for sequence, (kind, body) in enumerate(events)).encode("ascii")


def verify(directory):
    work = directory / "workspace"
    work.mkdir()
    profile = directory / "profile"
    env = safe_env(directory)
    fixture_home = directory / "home"
    fixture_home.mkdir()
    env.update(HOME=str(fixture_home), USERPROFILE=str(fixture_home))
    env.update(TERM="xterm-256color", COLORTERM="truecolor", CI="1", OMP_DAEMON_IDLE_GRACE_MS="0")
    ru = [sys.executable, "-B", str(SOURCE / "research_ultra.py"), "--root", str(profile)]
    hits, child_rosters = [], []
    request_ids = count(1)
    evidence_text = "Verified independent measurement 271 mm.\n"

    def command(*options, expected=0, project=work):
        result = subprocess.run([*ru, *options], cwd=project, env=env, capture_output=True, text=True, encoding="utf-8", timeout=14)
        assert result.returncode == expected, result.stderr + result.stdout
        if expected == 2:
            return result.stderr
        return json.loads(result.stdout)

    def release_method(donor):
        sys.path.insert(0, str(SOURCE / "assets" / "agent" / "research-ultra"))
        from harness_trials import Trials
        from research_knowledge import Knowledge
        from research_project import Project
        from task_protocol import KNOWLEDGE_ENV, Store, attest, sha256 as file_digest
        from tasks import Scheduler

        measure = donor / "private-bit.txt"
        measure.write_bytes(b"1\n")
        limits = {"cpu": 1, "ram_mib": 128, "agent": 1}
        measurement_digest = file_digest(measure)
        expressions = {"reference": "value", "invariant": "sum((value,))", "domain": "abs(value)", "composition": "sum((abs(value),))"}
        with patch.dict(os.environ, {KNOWLEDGE_ENV: str(profile / "knowledge.sqlite")}), Store(donor) as store:
            with store.tx():
                Project(store).evidence.publish({"id": "private-bit", "expected": 0, "category": "observation",
                    "subject": "binary measurement", "acquisition": "private-binary-series", "unit": "bit", "path": measure.name,
                    "sha256": measurement_digest, "lines": [1, 1]})
            tasks = [{"id": lane, "argv": [sys.executable, "-B", "-c",
                      "from pathlib import Path; import sys; value=int(Path('private-bit.txt').read_bytes()); "
                      + f"Path(sys.argv[1]).write_text(str({expression}))", lane + ".out"],
                      "inputs": {measure.name: measurement_digest}, "artifacts": [lane + ".out"], "timeout": 4,
                      "deps": [{"task": probe, "require": "acceptance"} for probe in ("invariant", "domain") if lane == "composition"],
                      "resources": {"cpu": 1, "ram_mib": 64}} for lane, expression in expressions.items()]
            store.submit({"schema": 1, "limits": limits, "tasks": tasks})
            store.approve(list(expressions))
            trials = Trials(store)
            with store.tx():
                trials.admit({"id": "binary-source-episode", "family": "binary", "cue": "arithmetic",
                              "context": "nonnegative inputs", "reference": "reference", "component": "native",
                              "acquisitions": [["private-bit", 1]]})

            def execute(*lanes):
                result = Scheduler(store, donor / "native-fixture-owner.json", "critical", 0, list(lanes)).run()
                assert result["targets"] == dict.fromkeys(lanes, "succeeded"), result

            def stage(lane):
                with store.tx():
                    trials.stage({"episode": "binary-source-episode", "lane": lane, "task": lane,
                                  "component": lane, "rationale": "Check the calculation on fixed data."})

            execute("reference")
            stage("invariant")
            stage("domain")
            execute("invariant", "domain")
            for lane in ("invariant", "domain"):
                assert (donor / (lane + ".out")).read_text() == "1"
                (donor / (lane + ".proof")).write_text("Independent binary probe check.", encoding="ascii")
                attest(store, lane, "acceptance", lane + ".proof")
            stage("composition")
            execute("composition")
            for lane in expressions:
                assert (donor / (lane + ".out")).read_text() == "1"
            for lane in ("reference", "composition"):
                (donor / (lane + ".proof")).write_text("Independent binary arithmetic check.", encoding="ascii")
                attest(store, lane, "acceptance", lane + ".proof")
            return Knowledge(store).publish({"id": "binary-method", "expected": 0, "kind": "method",
                "title": "Restricted arithmetic method", "statement": "Use arithmetic on nonnegative inputs.",
                "conditions": "Nonnegative inputs", "falsifier": "Compare to the independent reference.",
                "episode": "binary-source-episode", "audience": ["receiver"]})

    def branch_calls(child, nested, leaf, replies):
        if leaf:
            joined = json.loads(replies[0]["output"]) if replies else {}
            parent = next((m["parent"] for m in joined.get("members", []) if m["id"] == joined.get("actor")), None)
            return [
                ("research_project", {"operation": "join"}),
                ("research_project", {"operation": "claim", "data": {"task": "leaf", "reserve": 9000}}),
                ("research_project", {"operation": "send", "data": {"to": parent, "key": "direct-control", "task": "leaf",
                    "text": DIRECT_MAIL, "priority": 2, "evidence": [["control", 1]]}}),
                ("research_project", {"operation": "send", "data": {"to": parent, "key": "coalesced-control", "task": "leaf",
                    "text": COALESCED_BODY, "priority": 2}}),
                ("research_project", {"operation": "send", "data": {"to": "team", "key": "team-control", "task": "leaf", "text": TEAM_MAIL}}),
                ("research_project", {"operation": "finish", "data": {"task": "leaf", "fence": 1, "result": LEAF_RESULT}}),
            ]
        if nested:
            calls = [
                ("research_project", {"operation": "join"}),
                ("research_project", {"operation": "claim", "data": {"task": "replica"}}),
                ("research_lookup", {"operation": "deliverable", "data": {"task": "compare"}}),
                ("research_project", {"operation": "define", "data": {"tasks": [
                    {"id": "leaf", "parent": "replica", "work": "verify independent control", "evidence": [["control", 1]],
                     "deps": [{"task": "compare", "require": "execution"}]}]}}),
                ("research_project", {"operation": "park", "data": {"task": "replica", "fence": 1, "expected": 0,
                    "action": "retain", "focus": "separate control", "next": "read the completed leaf",
                    "obligations": ["keep the independent measurement"]}}),
                ("task", {"name": "control", "agent": "research-collaborator", "task": LEAF, "solutionSpace": "independent negative control"}),
                ("wait", {}),
                ("wait", {}),
                ("research_lookup", {"operation": "inbox"}),
            ]
            if len(replies) <= 8:
                return calls
            messages = json.loads(replies[8]["output"])["messages"]
            direct = next(message for message in messages if message["body"] == DIRECT_MAIL)
            ids = [message["id"] for message in messages]
            return [*calls,
                ("research_project", {"operation": "send", "data": {"to": direct["sender"], "key": "reply-control", "task": "leaf",
                    "text": "I will use the matched deletion.", "priority": 2, "replyTo": direct["id"]}}),
                ("research_project", {"operation": "ack", "data": {"messages": ids}}),
                ("research_lookup", {"operation": "board", "data": {"task": "leaf"}}),
                ("research_project", {"operation": "claim", "data": {"task": "replica", "carry": False}}),
                ("research_lookup", {"operation": "restore", "data": {"task": "replica", "carry": False}}),
                ("research_project", {"operation": "finish", "data": {"task": "replica", "fence": 3, "result": "Repeat measurement 271 mm."}}),
            ]
        if child:
            return [
                ("research_project", {"operation": "join"}),
                ("research_project", {"operation": "claim", "data": {"task": "compare", "reserve": 9000}}),
                ("research_project", {"operation": "checkpoint", "data": {"task": "compare", "fence": 1, "expected": 0,
                    "action": "append", "focus": "measurement", "next": "independent review", "obligations": ["check 271 mm"]}}),
                ("research_project", {"operation": "finish", "data": {"task": "compare", "fence": 1, "result": "271 mm at instrument-a"}}),
                ("task", {"name": "replicate", "agent": "research-challenger", "task": NESTED, "solutionSpace": "check the prior execution"}),
            ]
        return [
            ("research_lookup", {"operation": "knowledge_search", "data": {"query": "unequal-basis"}}),
            ("research_lookup", {"operation": "knowledge_open", "data": {"id": "basis-control", "version": 1, "reserve": 9000}}),
            ("research_lookup", {"operation": "knowledge_open", "data": {"id": "binary-method", "version": 1, "reserve": 9000}}),
            ("research_project", {"operation": "join"}),
            ("research_project", {"operation": "knowledge_link", "data": {"id": "basis-control", "version": 1, "local": "metric-guard", "expected": 0}}),
            ("research_project", {"operation": "define", "data": {"tasks": [
                {"id": "compare", "work": "compare instrument", "evidence": [["measurement", 1]]},
                {"id": "archive", "work": "old trial", "evidence": [["old", 1]]},
                {"id": "protected", "work": "collect the required negative control", "evidence": [["control", 1]]},
                {"id": "phase", "work": "current phase", "evidence": [["measurement", 1], ["control", 1], ["metric-guard", 1]]},
                {"id": "replica", "parent": "compare", "work": "verify assigned execution", "deps": [{"task": "compare", "require": "execution"}]},
                {"id": "reserve-check", "work": "compare the current 193 mm control with 200 mm", "evidence": [["control", 1]]}]}}),
            ("task", {"name": "measure", "agent": "research-collaborator", "task": CHILD, "solutionSpace": "one published measurement"}),
        ]

    def offload_calls(inputs):
        packets = {json.loads(item["arguments"]).get("data", {}).get("task"): item["call_id"] for item in inputs
                   if item.get("type") == "function_call" and item.get("name") == "research_lookup"}
        return [
            ("research_lookup", {"operation": "packet", "data": {"task": "archive", "reserve": 9000}}),
            ("research_lookup", {"operation": "packet", "data": {"task": "protected", "reserve": 9000}}),
            ("research_project", {"operation": "claim", "data": {"task": "phase", "reserve": 9000}}),
            ("research_project", {"operation": "checkpoint", "data": {"task": "phase", "fence": 1, "expected": 0,
                "action": "offload", "focus": "current source", "next": "verify current acquisition", "obligations": ["keep 271 mm and the negative control"]}}),
            ("research_project", {"operation": "offload", "data": {"task": "phase", "fence": 1, "calls": [packets.get("protected")]}}),
            ("research_project", {"operation": "offload", "data": {"task": "phase", "fence": 1, "calls": [packets.get("archive")]}}),
            ("research_lookup", {"operation": "packet", "data": {"task": "phase", "reserve": 9000}}),
            ("research_project", {"operation": "checkpoint", "data": {"task": "phase", "fence": 1, "expected": 1,
                "action": "retain", "focus": "current source", "next": "keep the complete context", "obligations": ["preserve the current control"]}}),
            ("research_project", {"operation": "release", "data": {"task": "phase", "fence": 1}}),
        ]

    def phase_step(messages, inputs, marker):
        if marker not in messages:
            return None
        start = next(i for i, item in enumerate(inputs) if item.get("role") == "user" and text(item) == marker)
        return sum(item.get("type") == "function_call_output" for item in inputs[start:])

    phases = {
        STALE: [
            ("research_lookup", {"operation": "knowledge_open", "data": {"id": "basis-control", "version": 1, "reserve": 9000}}),
            ("research_lookup", {"operation": "packet", "data": {"task": "phase", "reserve": 9000}}),
        ],
        NEAR: [
            ("research_project", {"operation": "release", "data": {"task": "archive", "fence": 1}}),
            ("research_project", {"operation": "claim", "data": {"task": "reserve-check", "reserve": LIMIT}}),
            ("research_project", {"operation": "checkpoint", "data": {"task": "reserve-check", "fence": 1, "expected": 0,
                "action": "refetch", "focus": "193 mm negative control", "next": "refetch and apply the 200 mm limit",
                "obligations": ["verify the current version and acquisition before deciding"]}}),
        ],
        RECOVER: [
            ("research_lookup", {"operation": "restore", "data": {"task": "reserve-check", "reserve": 9000}}),
        ],
        ADVANCE: [
            ("research_project", {"operation": "advance", "data": {"kind": "science", "data": {
                "question": "native-selection", "remaining": {"seconds": 5, "quota": 0, "gpu_seconds": 0}}}}),
        ],
        MAIL: [], MAIL_NOTICE: [], MAIL_NEXT: [], MAIL_FOLLOW: [],
    }
    finished_phases = {STALE: "Withdrawal check finished.", NEAR: "Boundary checkpoint saved.", RECOVER: "Control decision recorded."}
    finished_phases[ADVANCE] = "Adaptive request acknowledged."
    finished_phases[MAIL] = "First mailbox turn finished."
    finished_phases[MAIL_NOTICE] = "Mailbox notice turn finished."
    finished_phases[MAIL_NEXT] = "Next mailbox turn finished."
    finished_phases[MAIL_FOLLOW] = "Second mailbox turn finished."
    finished_phases[IDLE_SEND] = "Idle mailbox send finished."
    phase_inputs = {}
    handoffs = []
    wait_started = Event()
    recovery_wait_started = Event()

    class Endpoint(BaseHTTPRequestHandler):
        def log_message(self, *_args):
            pass

        def do_POST(self):
            auth = self.headers.get("Authorization")
            if self.path.split("?", 1)[0] != "/v1/responses" or auth not in {f"Bearer {KEY}", f"Bearer {LOCAL_BLIND_KEY}"}:
                self.send_error(403)
                return
            body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
            index = next(request_ids)
            if not 0 < index < 81:
                self.send_error(429, "Local fixture request ceiling")
                return
            hits.append(body)
            inputs = body.get("input", [])
            messages = [text(item) for item in inputs if item.get("role") in ("user", "developer") and "content" in item]
            marker = next((item for item in reversed(messages) if item in (OFFLOAD, RECLAIM, *phases)), None)
            delegated = not any(MAIN in message for message in messages)
            leaf = delegated and any(LEAF in message for message in messages)
            nested = delegated and not leaf and any(NESTED in message for message in messages)
            child = delegated and not leaf and not nested and any(CHILD in message for message in messages)
            if child or nested or leaf:
                child_rosters.append((3 if leaf else 2 if nested else 1, {tool.get("name") for tool in body.get("tools", [])}))
            replies = [item for item in inputs if item.get("type") == "function_call_output"]
            calls = branch_calls(child, nested, leaf, replies)
            if any(SIMPLE in message for message in messages):
                assert {"research_project", "research_lookup"} <= {tool.get("name") for tool in body.get("tools", [])}
                frame = completion(index, body["model"], 3100).replace(b"Fixture acknowledged.", b"The answer is 42.")
            elif marker == NEAR and messages[-1] != NEAR and phase_step(messages, inputs, NEAR) == len(phases[NEAR]):
                handoffs.append(body)
                frame = completion(index, body["model"], 3100).replace(b"Fixture acknowledged.", json.dumps(HANDOFF_TEXT)[1:-1].encode())
            elif BLIND in json.dumps(inputs):
                assert auth == f"Bearer {LOCAL_BLIND_KEY}"
                frame = completion(index, body["model"], 3100).replace(b"Fixture acknowledged.", SEALED[body["model"]].encode())
            elif marker == RECLAIM:
                if phase_step(messages, inputs, RECLAIM):
                    frame = completion(index, body["model"], 3100).replace(b"Fixture acknowledged.", b"Reclaim check finished.")
                else:
                    frame = tool_response(index, body["model"], "research_project", {"operation": "claim", "data": {"task": "archive", "carry": False}})
            elif child and URGENT_POINTER in json.dumps(inputs):
                phase_inputs["idle_wake"] = inputs
                frame = completion(index, body["model"], 3100).replace(b"Fixture acknowledged.", b"Idle mailbox turn finished.")
            elif marker == OFFLOAD:
                stage = phase_step(messages, inputs, OFFLOAD)
                if stage == 7:
                    phase_inputs["projected"] = inputs
                elif stage == 8:
                    phase_inputs["retained"] = inputs
                sequence = offload_calls(inputs)
                if stage < len(sequence):
                    name, arguments = sequence[stage]
                    frame = tool_response(index, body["model"], name, arguments)
                else:
                    frame = completion(index, body["model"], 3100).replace(b"Fixture acknowledged.", b"Offload check finished.")
            elif marker in phases:
                step = phase_step(messages, inputs, marker)
                actions = phases[marker]
                if step < len(actions):
                    name, arguments = actions[step]
                    frame = tool_response(index, body["model"], name, arguments)
                elif marker == RECOVER and step == len(actions):
                    checkpoint = json.loads(replies[-1]["output"])
                    assert checkpoint["fence"] == 1 and checkpoint["action"] == "refetch", checkpoint
                    observation, = checkpoint["carry"]["records"]
                    amount = int(observation["text"].split()[3])
                    assert (observation["id"], observation["version"], observation["unit"], observation["acquisition"]) == (
                        "control", 1, "mm", "instrument-control"), checkpoint
                    frame = tool_response(index, body["model"], "research_project", {"operation": "finish", "data": {
                        "task": "reserve-check", "fence": 1, "result": "accept-control" if amount <= 200 else "investigate-exceedance"}})
                else:
                    if marker == RECOVER:
                        phase_inputs[marker] = inputs
                    frame = completion(index, body["model"], LIMIT + 1 if marker == NEAR else 3100).replace(
                        b"Fixture acknowledged.", finished_phases[marker].encode())
            elif len(replies) < len(calls):
                name, arguments = calls[len(replies)]
                if name == "wait" and nested:
                    if not wait_started.is_set():
                        wait_started.set()
                    else:
                        assert replies[-1]["output"] == "Wait interrupted by message.", replies[-1]
                        phase_inputs["interrupted_wait"] = inputs
                        recovery_wait_started.set()
                if leaf and name == "research_project":
                    if arguments.get("data", {}).get("key") == "direct-control":
                        assert wait_started.wait(timeout=6), "nested owner never entered native wait"
                    elif arguments["operation"] == "finish":
                        assert recovery_wait_started.wait(timeout=6), "nested owner did not resume wait after the mailbox pointer"
                frame = tool_response(index, body["model"], name, arguments)
            else:
                frame = completion(index, body["model"], 3100)
                if child:
                    frame = frame.replace(b"Fixture acknowledged.", b"271 mm at instrument-a")
                if leaf:
                    frame = frame.replace(b"Fixture acknowledged.", LEAF_RESULT.encode())
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Content-Length", str(len(frame)))
            self.end_headers()
            self.wfile.write(frame)

    with ThreadingHTTPServer(("127.0.0.1", 0), Endpoint) as server:
        thread = Thread(target=server.serve_forever, kwargs={"poll_interval": .05}, daemon=True)
        thread.start()
        try:
            command("install")
            models = profile / "omp" / "agent" / "models.yml"
            models.write_text(models.read_text(encoding="utf-8").replace("https://api.ai-pixel.online/v1", f"http://127.0.0.1:{server.server_port}/v1"), encoding="utf-8")
            (profile / "overrides.yml").write_text("startup:\n  quiet: true\n  setupWizard: false\n  checkUpdate: false\n"
                "advisor:\n  enabled: false\nretry:\n  enabled: false\n  modelFallback: false\n"
                "providers:\n  openaiResponsesWebsockets: false\npermissions:\n  mode: yolo\n"
                "task:\n  batch: false\n  maxConcurrency: 1\n"
                f"compaction:\n  thresholdTokens: {LIMIT}\n  keepRecentTokens: 2048\n  asyncEnabled: false\n  autoContinue: false\n",
                encoding="utf-8")
            simple = directory / "simple"
            simple.mkdir()
            terminal = Terminal([*ru, "launch", "--", "--no-title", "--no-lsp", "--no-rules", "--no-context-files",
                                 "--no-skills", "--no-session"], simple, env)
            try:
                terminal.see("Alt+X 打开", timeout=12)
                start = len(hits)
                terminal.type(SIMPLE + "\r")
                terminal.see("The answer is 42.", timeout=10)
                assert len(hits) == start + 1 and not (simple / ".ru-tasks").exists()
                terminal.type("/quit\r")
            finally:
                terminal.close()
            plan = work / "plan.json"
            plan.write_text(json.dumps({"schema": 1, "limits": {"cpu": 1, "ram_mib": 128, "agent": 1}, "tasks": [{"id": "existing"}]}), encoding="utf-8")
            command("tasks", "submit", str(plan))
            source = work / "measurement.txt"
            source.write_bytes(evidence_text.encode())
            publication = work / "publication.json"
            publication.write_text(json.dumps({"id": "measurement", "expected": 0, "category": "observation", "subject": "model",
                "unit": "mm", "acquisition": "instrument-a", "path": source.name, "sha256": sha256(source.read_bytes()).hexdigest(), "lines": [1, 1]}), encoding="utf-8")
            command("tasks", "evidence-publish", str(publication))
            old = work / "exploratory.txt"
            old.write_bytes((OLD_TEXT + "\n").encode() * 16)
            publication.write_text(json.dumps({"id": "old", "expected": 0, "category": "negative", "subject": "earlier control",
                "unit": "mm", "acquisition": "instrument-old", "path": old.name, "sha256": sha256(old.read_bytes()).hexdigest(),
                "lines": [1, 16]}), encoding="utf-8")
            command("tasks", "evidence-publish", str(publication))
            negative = work / "current-control.txt"
            negative.write_bytes((CURRENT_CONTROL + "\n").encode() * 8)
            publication.write_text(json.dumps({"id": "control", "expected": 0, "category": "negative", "subject": "current control",
                "unit": "mm", "acquisition": "instrument-control", "path": negative.name, "sha256": sha256(negative.read_bytes()).hexdigest(),
                "lines": [1, 8]}), encoding="utf-8")
            command("tasks", "evidence-publish", str(publication))
            publication.write_text(json.dumps({"schema": 1, "limits": {"cpu": 1, "ram_mib": 128, "agent": 1}, "tasks": [{
                "id": "native-probe", "argv": [sys.executable, "-B", "-c",
                    "from pathlib import Path; x=int(Path('current-control.txt').read_text().split()[3]); Path('decision.txt').write_text(str(x<=200))"],
                "inputs": {negative.name: sha256(negative.read_bytes()).hexdigest()}, "artifacts": ["decision.txt"],
                "resources": {"cpu": 1, "ram_mib": 64}, "timeout": 5}]}), encoding="utf-8")
            command("tasks", "submit", str(publication))
            publication.write_text(json.dumps({"id": "native-selection", "question": "Does the control meet the limit?", "scope": "193 mm fixture",
                "hypotheses": [{"id": "within", "mechanism": "bounded response", "conditions": "same instrument", "falsifier": "above 200"},
                               {"id": "outside", "mechanism": "above bound", "conditions": "same instrument", "falsifier": "below 200"}]}), encoding="utf-8")
            command("tasks", "science-question", str(publication))
            publication.write_text(json.dumps({"id": "compare-control", "task": "native-probe", "question": "native-selection", "stop": "one acquisition",
                "intervention": "compare exact current control", "controls": {"positive": "193 mm", "negative": "201 mm"},
                "outcomes": ["pass", "fail"], "predictions": {"within": ["pass"], "outside": ["fail"]},
                "upper": {"seconds": 5, "quota": 0, "gpu_seconds": 0}, "evidence": [["control", 1]]}), encoding="utf-8")
            command("tasks", "science-experiment", str(publication))
            command("tasks", "approve", "native-probe")
            donor = directory / "donor"
            donor.mkdir()
            command("tasks", "submit", str(plan), project=donor)
            command("tasks", "knowledge-enroll", "author", "--initialize", project=donor)
            command("tasks", "knowledge-enroll", "receiver")
            method_release = release_method(donor)
            private_evidence = donor / "private-basis.txt"
            private_evidence.write_text(PRIVATE_DONOR, encoding="ascii")
            publication.write_text(json.dumps({"id": "private-basis", "expected": 0, "category": "negative", "subject": "weighted basis",
                "unit": "dimensionless", "acquisition": "independent-basis", "path": private_evidence.name,
                "sha256": sha256(private_evidence.read_bytes()).hexdigest(), "lines": [1, 1]}), encoding="utf-8")
            command("tasks", "evidence-publish", str(publication), project=donor)
            publication.write_text(json.dumps({"id": "basis-control", "expected": 0, "kind": "counterexample", "title": "Unequal-basis rank control",
                "statement": SKB_BODY, "conditions": "Euclidean rotations under unequal weights", "falsifier": "Weighted Gram invariance",
                "audience": ["receiver"], "evidence": [["private-basis", 1]], "requires": [["binary-method", 1]]}), encoding="utf-8")
            command("tasks", "knowledge-publish", str(publication), project=donor)
            with closing(sqlite3.connect(profile / "knowledge.sqlite")) as db:
                private_digests = {value for digest, body in db.execute("SELECT digest,body FROM revisions")
                                   for value in (digest, json.loads(body)["source"]["digest"])}
            sessions = directory / "journals"
            sessions.mkdir()
            term = Terminal([*ru, "launch", "--context-offload", "--", "--no-title", "--no-lsp", "--no-rules", "--no-context-files",
                             "--no-skills", "--session-dir", str(sessions)], work, env)
            try:
                term.see("Alt+X 打开", timeout=12)
                term.type(MAIN + "\r")
                try:
                    term.see("Background job completed [task] measure", timeout=16)
                except AssertionError as error:
                    observed = [[(item.get("type"), item.get("role"), item.get("name"), CHILD in json.dumps(item))
                                 for item in payload.get("input", [])] for payload in hits]
                    raise AssertionError(f"{error}\nLocal request shapes: {observed!r}") from None
                term.type("/research language en\r")
                term.see("Control Center language: English")
                with closing(sqlite3.connect(work / ".ru-tasks" / "state.sqlite")) as db:
                    idle_actor, = db.execute("SELECT id FROM ru_participants WHERE depth=1").fetchone()
                phases[IDLE_SEND] = [("research_project", {"operation": "send", "data": {"to": idle_actor, "key": "idle-control",
                    "text": IDLE_BODY, "priority": 2}})]
                term.type(IDLE_SEND + "\r")
                term.see(finished_phases[IDLE_SEND], timeout=10)
                term.wait(lambda: "idle_wake" in phase_inputs, "idle subagent receives the native mailbox pointer", timeout=8)
                term.type("/research todo native-probe\r")
                try:
                    term.see("native-probe  [queued]", timeout=7)
                except AssertionError as error:
                    outcomes = [item["output"][:400] for body in hits for item in body.get("input", [])
                                if item.get("type") == "function_call_output"]
                    raise AssertionError(f"{error}\nLocal tool outcomes: {outcomes!r}") from None
                term.type("q")
                term.wait(lambda: not term.screen.alternate, "closing Work returns to the composer")
                term.type("/research team\r")
                term.see("Agent tree")
                term.type("/measure.replicate.control\r")
                term.wait(lambda: any(line.strip().startswith(("›", "▾", "▸", "└")) and "measure.replicate.control" in line
                                      for line in term.screen.display), "exact nested Agent in the recursive tree")
                term.type("m")
                term.see("Task evidence and knowledge transfer")
                term.type("q")
                term.wait(lambda: not term.screen.alternate, "closing Team returns to the composer")
                term.type(OFFLOAD + "\r")
                term.see("Offload check finished.", timeout=12)
                projected = phase_inputs["projected"]
                retained = phase_inputs["retained"]
                term.type(RECLAIM + "\r")
                term.see("Reclaim check finished.", timeout=12)
                restored = hits[-1]["input"]
                command("tasks", "evidence-withdraw", "private-basis", "1", "source observation was withdrawn", project=donor)
                publication.write_text('{"id":"basis-control","version":1}', encoding="ascii")
                assert "evidence version is not current: private-basis@1" in command(
                    "tasks", "knowledge-open", str(publication), project=donor, expected=2)
                term.type(STALE + "\r")
                term.see(finished_phases[STALE], timeout=10)
                term.type(NEAR + "\r")
                term.see(finished_phases[NEAR], timeout=10)
                term.type(RECOVER + "\r")
                term.see(finished_phases[RECOVER], timeout=12)
                before_advance = len(hits)
                term.type(ADVANCE + "\r")
                term.see(finished_phases[ADVANCE], timeout=12)
                term.wait(lambda: any("scheduler exit 0" in json.dumps(request.get("input", []))
                                     and "native-probe" in json.dumps(request.get("input", []))
                                     for request in hits[before_advance:]), "adaptive wave reaches its native owner", timeout=12)
                assert (work / "decision.txt").read_text(encoding="ascii") == "True"
                with closing(sqlite3.connect(work / ".ru-tasks" / "state.sqlite")) as db:
                    recipient, = db.execute("SELECT id FROM ru_participants WHERE depth=0").fetchone()
                    session, root, native, parent = db.execute("""SELECT c.session,c.root,c.native,p.native
                        FROM ru_participants c JOIN ru_participants p ON p.id=c.parent WHERE c.depth=1""").fetchone()
                origin = {"session": session, "root": root, "native": native, "parent": parent,
                          "depth": 1, "role": "research-collaborator"}

                def collaborator(action, **data):
                    sent = subprocess.run([*ru, "tasks", "collaborate"], cwd=work, env=env,
                        input=json.dumps({"origin": origin, "action": action, "data": data}),
                        capture_output=True, encoding="utf-8", timeout=6)
                    assert sent.returncode == 0, sent.stderr
                    return json.loads(sent.stdout)

                def mailbox_prompt(marker):
                    start = len(hits)
                    term.type(marker + "\r")
                    term.see(finished_phases[marker], timeout=10)
                    request, = hits[start:]
                    return json.dumps(request["input"])

                before_mail = len(hits)
                collaborator("send", to=recipient, key="late-control", text=MAIL_TEXT)
                assert len(hits) == before_mail
                first_mail = mailbox_prompt(MAIL)

                before_notice = len(hits)
                task = "notice-fixture"
                collaborator("define", tasks=[{"id": task, "work": "Inspect the transferred reference tuple."}])
                fence = collaborator("claim", task=task)["fence"]
                collaborator("transfer", task=task, fence=fence, to=recipient)
                assert len(hits) == before_notice
                notice = mailbox_prompt(MAIL_NOTICE)

                collaborator("send", to=recipient, key="next-control", text=NEXT_MAIL_TEXT)
                assert len(hits) == before_notice + 1
                next_mail = mailbox_prompt(MAIL_NEXT)
                follow = mailbox_prompt(MAIL_FOLLOW)
                mail_requests = [first_mail, notice, next_mail, follow]
                mail_count = first_mail.count(MAIL_TIP)
                notice_count = first_mail.count(NOTICE_TIP)
                assert mail_count >= 1
                assert [view.count(MAIL_TIP) for view in mail_requests] == [mail_count, mail_count, mail_count + 1, mail_count + 1]
                assert [view.count(NOTICE_TIP) for view in mail_requests] == [notice_count, notice_count + 1, notice_count + 1, notice_count + 1]
                assert all(MAIL_TEXT not in view and NEXT_MAIL_TEXT not in view and task not in view for view in mail_requests)
                term.type("/quit\r")
            finally:
                term.close()
            snapshot = command("tasks", "status")
            row = next(task for task in snapshot["tasks"] if task["id"] == "compare")
            assert row["state"] == "succeeded" and row["attestations"] == [], row
            replica = next(task for task in snapshot["tasks"] if task["id"] == "replica")
            assert replica["state"] == "succeeded" and replica["parent"] == "compare", replica
            members = snapshot["collaboration"]["members"]
            leaf_member, = [member for member in members if member["depth"] == 3]
            leaf_parent, = [member for member in members if member["id"] == leaf_member["parent"]]
            parent, = [member for member in members if member["id"] == leaf_parent["parent"]]
            assert leaf_parent["depth"] == 2 and parent["depth"] == 1 and leaf_member["role"] == "research-collaborator", members
            assert leaf_parent["role"] == "research-challenger"
            assert any(body["model"] == "gpt-6.2-astra" and NESTED in json.dumps(body["input"]) for body in hits)
            assert any(depth == 3 and {"research_project", "research_lookup"} <= names and "task" not in names
                       for depth, names in child_rosters), child_rosters
            assert next(task for task in snapshot["tasks"] if task["id"] == "leaf")["state"] == "succeeded"
            assert next(task for task in snapshot["tasks"] if task["id"] == "reserve-check")["state"] == "succeeded"
            events = command("tasks", "audit")["events"]
            [actual] = [event for event in events if event["task"] == "native-probe" and event["name"] == "spawned"]
            assert actual["data"]["research_step"]["test"] == "compare-control"
            assert any(event["task"] == "replica" and event["name"] == "research_task_parked" for event in events)
            assert any(evidence_text.strip() in json.dumps(body) for body in hits)
            first_project = next(body for body in hits if any(MAIN in text(item) for item in body.get("input", [])
                                                               if item.get("role") == "user"))
            assert SKB_BODY not in json.dumps(first_project)
            search_ids = {item["call_id"] for body in hits for item in body.get("input", []) if item.get("type") == "function_call" and
                          item.get("name") == "research_lookup" and json.loads(item["arguments"]).get("operation") == "knowledge_search"}
            search_outputs = [item["output"] for body in hits for item in body.get("input", []) if
                              item.get("type") == "function_call_output" and item.get("call_id") in search_ids]
            assert search_outputs and all("basis-control" in output and SKB_BODY not in output for output in search_outputs)
            assert any(SKB_BODY in str(item.get("output")) and '"carry"' in str(item.get("output")) for item in projected)
            assert all(PRIVATE_DONOR not in json.dumps(body) and "private-basis.txt" not in json.dumps(body) for body in hits)
            def results(operation, **data):
                ids = {item["call_id"] for body in hits for item in body.get("input", []) if item.get("type") == "function_call"
                       and (args := json.loads(item["arguments"])).get("operation") == operation
                       and all(args.get("data", {}).get(key) == value for key, value in data.items())}
                outputs = [json.loads(item["output"]) for body in hits for item in body.get("input", [])
                           if item.get("type") == "function_call_output" and item.get("call_id") in ids]
                assert outputs, (operation, data)
                return outputs
            peer_board = next(board for board in results("join") if board["actor"] == parent["id"])
            assert next(task["work"] for task in peer_board["tasks"] if task["id"] == "compare") == "compare instrument"
            inbox = results("inbox")[0]
            assert {(m["sender"], m["body"]) for m in inbox["messages"]} == {
                (leaf_member["id"], DIRECT_MAIL), (leaf_member["id"], COALESCED_BODY), (leaf_member["id"], TEAM_MAIL)}
            assert set(results("ack")[0]["acked"]) == {m["id"] for m in inbox["messages"]}
            urgent = results("send", key="direct-control")[0]
            coalesced = results("send", key="coalesced-control")[0]
            reply = results("send", key="reply-control")[0]
            idle = results("send", key="idle-control")[0]
            assert urgent["live"] is True and urgent["wake"] == "injected", urgent
            assert coalesced["live"] is False and coalesced["wake"] == "coalesced", coalesced
            assert reply["live"] is False and reply["wake"] == "durable_only", reply
            assert idle["live"] is True and idle["wake"] == "woken", idle
            wait_wire = json.dumps(phase_inputs["interrupted_wait"])
            idle_wire = json.dumps(phase_inputs["idle_wake"])
            assert f"{URGENT_POINTER}{urgent['message']}." in wait_wire
            assert f"{URGENT_POINTER}{coalesced['message']}." not in wait_wire
            assert DIRECT_MAIL not in wait_wire and COALESCED_BODY not in wait_wire
            assert f"{URGENT_POINTER}{idle['message']}." in idle_wire and IDLE_BODY not in idle_wire
            assert next(message for message in inbox["messages"] if message["id"] == urgent["message"])["evidence"] == [["control", 1]]
            leaf_view = results("board", task="leaf")[0]
            assert [(t["id"], t["parent"], t["state"], t["evidence"]) for t in leaf_view["tasks"]] == [
                ("leaf", "replica", "succeeded", [["control", 1]])]
            assert leaf_view["tasks"][0]["deps"] == [{"task": "compare", "require": "execution"}]
            with closing(sqlite3.connect(work / ".ru-tasks" / "state.sqlite")) as db:
                deliveries = db.execute("""SELECT m.request,d.recipient FROM ru_delivery d JOIN ru_messages m ON m.id=d.message
                    WHERE m.sender=? AND m.request IN ('direct-control','team-control')""", (leaf_member["id"],)).fetchall()
            main_actor = next(m["id"] for m in members if m["depth"] == 0)
            assert set(deliveries) == {("direct-control", leaf_parent["id"]), ("team-control", leaf_parent["id"]),
                                       ("team-control", parent["id"]), ("team-control", main_actor)}

            method = results("knowledge_open", id="binary-method")[0]
            assert method["review"] == "accepted-contrast" and method["digest"] == method_release["digest"]
            assert set(method) == {"id", "version", "digest", "kind", "project", "collection", "requires", "review",
                                   "title", "statement", "conditions", "falsifier", "method"}, method
            assert method["method"] == {"cue": "arithmetic", "context": "nonnegative inputs", "component": "composition"}
            source_card = next(row for row in results("knowledge_open", id="basis-control") if "statement" in row)
            assert source_card["dependencies"] == [method]
            assert source_card["requires"] == [[method["id"], method["version"], method["digest"]]]
            packet = next(row for row in results("packet", task="phase") if "records" in row)
            carry = results("claim", task="phase")[0]["carry"]
            for evidence in (packet, carry):
                linked, = [row for row in evidence["records"] if row["id"] == "metric-guard"]
                assert json.loads(linked["text"]) == source_card, linked
                assert linked["shared"] == [source_card[key] for key in ("collection", "id", "version", "digest")]
                assert linked["sha256"] == sha256(linked["text"].encode("utf-8")).hexdigest()
            for operation, data in (("knowledge_open", {"id": "basis-control"}), ("packet", {"task": "phase"})):
                errors = [reply for reply in results(operation, **data) if "error" in reply]
                assert errors and all(error == {"error": "Research Ultra: shared knowledge source is no longer valid"} for error in errors), errors
            assert any(result.get("carry") == {"status": "unverified_or_insufficient_headroom"} and result.get("fence") == 1
                       for result in results("claim", task="reserve-check"))
            waits = {item["call_id"] for body in hits for item in body.get("input", []) if item.get("type") == "function_call" and item.get("name") == "wait"}
            assert any(item.get("type") == "function_call_output" and item.get("call_id") in waits and LEAF_RESULT in item["output"]
                       for body in hits for item in body.get("input", [])), waits
            assert "accept-control" in json.dumps(phase_inputs[RECOVER]) and "investigate-exceedance" not in json.dumps(phase_inputs[RECOVER])
            assert len(handoffs) == 1, handoffs
            journal = next(path for path in sessions.glob("*.jsonl") if NEAR in path.read_text(encoding="utf-8"))
            entries = list(map(json.loads, journal.read_text(encoding="utf-8").splitlines()))
            assert any(entry["type"] == "compaction" and entry.get("method") == "handoff" for entry in entries), entries[-12:]
            observations = [sha256(str(bit).encode("ascii") + b"\n").hexdigest() for bit in (0, 1)]
            forbidden = observations + [sha256(json.dumps(f"bytes:{digest}").encode("ascii")).hexdigest() for digest in observations]
            forbidden.append(sha256(json.dumps("acquisition:private-binary-series").encode("ascii")).hexdigest())
            forbidden.extend(private_digests)
            for request in hits:
                wire = json.dumps(request)
                assert all(value not in wire for value in forbidden), "private binary fingerprint in prepared request"
                assert "private-bit.txt" not in wire and "private-binary-series" not in wire
            claim_ids = {item["call_id"] for body in hits for item in body.get("input", []) if item.get("type") == "function_call" and
                         item.get("name") == "research_project" and json.loads(item["arguments"]) == {"operation": "claim", "data": {"task": "compare", "reserve": 9000}}}
            claim_results = [json.loads(item["output"]) for body in hits for item in body.get("input", [])
                             if item.get("type") == "function_call_output" and item.get("call_id") in claim_ids]
            assert any(result.get("carry", {}).get("status") == "ready" and
                       any(record["id"] == "measurement" and record["version"] == 1 and record["text"] == evidence_text
                           for record in result["carry"]["records"]) for result in claim_results), claim_results
            old_call = next(item["call_id"] for body in hits for item in body.get("input", []) if item.get("type") == "function_call" and
                            item.get("name") == "research_lookup" and json.loads(item["arguments"]).get("data", {}).get("task") == "archive")
            prior = [item for body in hits for item in body.get("input", []) if item.get("type") == "function_call_output" and item.get("call_id") == old_call]
            original_packet = next((item["output"] for item in prior if OLD_TEXT in item["output"]), None)
            assert original_packet, prior
            assert any(item.get("type") == "function_call" and item.get("call_id") == old_call for item in projected)
            projected_packet, = [item["output"] for item in projected if item.get("type") == "function_call_output" and item.get("call_id") == old_call]
            assert "Offloaded project evidence old@1" in projected_packet, projected[-12:]
            assert all(OLD_TEXT not in json.dumps(item) for item in projected) and evidence_text.strip() in json.dumps(projected)
            protected_call = next(item["call_id"] for item in projected if item.get("type") == "function_call" and
                                  item.get("name") == "research_lookup" and json.loads(item["arguments"]).get("data", {}).get("task") == "protected")
            assert any(item.get("type") == "function_call_output" and item.get("call_id") == protected_call and
                       CURRENT_CONTROL in str(item.get("output")) for item in projected)
            assert any("Preserve the current task's evidence." in str(item.get("output")) for item in projected)
            assert any(item.get("type") == "function_call" and item.get("call_id") == old_call for item in restored)
            restored_packet, = [item["output"] for item in restored if item.get("type") == "function_call_output" and item.get("call_id") == old_call]
            assert restored_packet == original_packet
            assert any(item.get("type") == "function_call_output" and item.get("call_id") == old_call and item["output"] == original_packet
                       for item in retained), retained[-6:]
            assert any(OLD_TEXT in path.read_text(encoding="utf-8") for path in sessions.glob("*.jsonl")), sessions
            enrollment = work / "blind.json"
            enrollment.write_text(json.dumps({"id": "pair", "question": BLIND, "evidence": [["measurement", 1]],
                                              "outputTokens": 2048, "wallSeconds": 180}), encoding="utf-8")
            command("tasks", "blind-enroll", str(enrollment))
            assert "must be sealed" in command("tasks", "blind-reveal", "pair", expected=2)
            before = len(hits)
            assert command("tasks", "blind-run", "pair", "--loopback", f"http://127.0.0.1:{server.server_port}/v1")["state"] == "sealed"
            assert "already started" in command("tasks", "blind-run", "pair", "--loopback", f"http://127.0.0.1:{server.server_port}/v1", expected=2)
            blind = hits[before:]
            assert [request["model"] for request in blind] == list(SEALED), blind
            for request in blind:
                wire = json.dumps(request)
                assert not request.get("tools") and BLIND in wire and evidence_text.strip() in wire, wire
                assert SKB_BODY not in wire and "private-basis.txt" not in wire
                assert not any(secret in wire for secret in SEALED.values()), wire
                assert request.get("reasoning", {}).get("effort") == "max", wire
            assert command("tasks", "blind-status", "pair")["reports"] == [
                {"role": role, "state": "sealed"} for role in ("sol", "astra")]
            release = command("tasks", "blind-reveal", "pair")
            assert release["state"] == "released" and [r["text"] for r in release["reports"]] == list(SEALED.values()), release
            assert all(r["receipt"]["runtime"]["wall_seconds_configured"] == 180 for r in release["reports"]), release
            print(json.dumps({"native_child_claim": row["state"], "tool_evidence_visible": True, "loopback_requests": len(hits),
                              "blind_reports_released": len(blind), "offloaded_packet_pair_preserved": True, "protected_control_preserved": True,
                              "shared_knowledge_found_opened_linked_and_carried": True,
                              "binary_method_public_fields_checked": True,
                              "original_packet_restored_on_new_claim": True,
                              "restored_packet_on_new_checkpoint": True, "native_handoff_requests": len(handoffs),
                              "idle_mail_pointer_appended_once": True,
                              "idle_mail_and_notice_cursors_coalesced_independently": True,
                              "urgent_mail_interrupts_wait": True, "urgent_mail_wakes_idle_subagent": True,
                              "urgent_mail_coalesces_and_exact_reply_is_durable": True,
                              "default_simple_turn_has_no_team": True, "shared_todo_updated_by_child": True,
                              "native_peer_and_team_delivery": True, "astra_challenger_joined": True,
                              "native_adaptive_task": actual["task"], "checkpoint_carry_used_after_handoff": True,
                              "threshold_refetch_action": "accept-control", "receiver_withdrawal_redacted": True,
                              "offload_result_utf8_bytes": {"original": len(original_packet.encode("utf-8")),
                                                            "projected": len(projected_packet.encode("utf-8"))},
                              "observed_project_depth": max(m["depth"] for m in snapshot["collaboration"]["members"])}))
        finally:
            server.shutdown()
            thread.join(timeout=2)


if __name__ == "__main__":
    with tempfile.TemporaryDirectory(prefix="ru-native-collab-", ignore_cleanup_errors=True) as temporary:
        verify(Path(temporary).resolve())
