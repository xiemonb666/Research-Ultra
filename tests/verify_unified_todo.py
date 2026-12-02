"""Compare the native Todo in Windows ConPTY with a pinned RU 0.3.1 and the candidate.

Use --previous for the extracted verified release (beside its *.files.sha256),
--native for the installed OMP 19.2.0 executable, and --artifacts for PNGs, full
viewport text, and the receipt. The default route is an in-process loopback.
Use --paid-only with the same artifacts directory to reuse a matching receipt.
"""

import argparse
from collections import Counter
from contextlib import closing, contextmanager
import csv
from fractions import Fraction
from hashlib import file_digest, sha256
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
import re
import shutil
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Event, Lock, Thread
from traceback import extract_tb
from time import monotonic
from urllib.error import HTTPError
from urllib.request import HTTPRedirectHandler, ProxyHandler, Request, build_opener

from verify_carry import completion, text
from verify_control_center import Terminal, capture
from verify_research_project import tool_response

SOURCE = Path(__file__).resolve().parents[1]
OMP_VERSION = "19.2.0"
PREVIOUS = "0.3.1"
KEY = "ru-todo-loopback-only"
MODELS = ("gpt-6.2-sol", "gpt-6.2-astra")
PROBE = SOURCE / "tests/control_center_probe.ts"
LEDGER = Path(".ru-tasks/state.sqlite")
VIEW = Path(".ru-tasks/view.json")
PHASE = "RenderPhase"
NATIVE_FIRST = "Mirror checklist row"
NATIVE_ACTIVE = "Native running row Δ"
NATIVE_DONE = "Native completed row"
PROOF = "Proof owner row Δ"
SIBLING = "Unrelated live row"
VERIFIED = "Verified control row"
REVOKED = "Withdrawn control row"
DETAIL_HEAD = "Exact origin of the active comparison"
DETAIL_TAIL = "Independent negative control tail 193 mm."
MAIL_TEXT = "Retain the 193 mm independent negative control."
SECRET = "PRIVATE-MAIL-MUST-STAY-HIDDEN-8F33"
SEED = "RU_XT_SEED_MAIN_991C"
SOL = "RU_XT_SEED_SOL_649D"
ASTRA = "RU_XT_SEED_ASTRA_20C8"
PEER = "RU_XT_SEED_PEER_B0FF"
BLIND = "RU_XT_BLIND_CONTROL_95F3"
BLIND_KEY = "ru-local-blind-check"
BLIND_ANSWERS = ("Sealed Sol negative control 193 mm.", "Sealed Astra qualification 193 mm.")
BLIND_POLICY = "blind-project-live-policy"
BLIND_POLICY_MARKER = "BLIND_PROJECT_GOVERNANCE_C7D4"
BLIND_POLICY_MODE = "integration"
BLIND_PRINCIPLES = {
    "id": "blind-scientific-principles",
    "version": 1,
    "text": ("Distinguish observations from inference and ground claims in the released evidence. "
             "Compare competing explanations against the same controls and state what would change your conclusion. "
             "Report uncertainty, counterevidence, and the limits of what the evidence supports."),
}
SEED_DONE = "Native Todo fixture is ready."
WAKE_SEND = "RU_XT_WAKE_IDLE_PEER_07B1"
WAKE_POINTER = "Research Ultra urgent project mail #"
WAKE_BODY = "Verify the released 193 mm control on the idle handoff."
WAKE_DONE = "Idle mailbox item was acknowledged."
DECOYS = 56
WIDE, NARROW = (34, 120), (23, 64)
DRAFT = "unsent comparison draft"
SETTINGS = {
    "startup": {"quiet": True, "setupWizard": False, "checkUpdate": False},
    "advisor": {"enabled": False}, "memory": {"backend": "off"}, "recap": {"enabled": False},
    "retry": {"enabled": False, "modelFallback": False, "maxRetries": 0},
    "providers": {"openaiResponsesWebsockets": False, "cacheWarming": "off"},
    "compaction": {"enabled": False, "asyncEnabled": False, "autoContinue": False},
    "composer": {"predictions": False}, "task": {"batch": False, "maxConcurrency": 4, "completionProbe": False},
    "permissions": {"mode": "yolo"}, "defaultThinkingLevel": "max",
    "enabledModels": [f"pixel/{model}" for model in MODELS],
}


def is_native_task_label(body):
    if body.get("tools") or body.get("reasoning", {}).get("effort") != "low":
        return False
    developer_inputs = [item for item in body.get("input", []) if item.get("role") in {"system", "developer"}]
    instructions = json.dumps([body.get("instructions"), developer_inputs])
    return "Label the delegated work in the next user message" in instructions and "<title>" in instructions


def digest(path):
    with path.open("rb") as source:
        return file_digest(source, "sha256").hexdigest()


def write_json(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def records(path):
    return [json.loads(line) for line in path.read_bytes().splitlines()]


def previous_inventory(directory):
    manifest = directory.parent / f"Research-Ultra-{PREVIOUS}.files.sha256"
    inventory = {}
    for row in manifest.read_text(encoding="utf-8").splitlines():
        checksum, name = row.split("  ", 1)
        path = (directory / name).resolve(strict=True)
        assert path.is_relative_to(directory) and path.is_file(), name
        assert digest(path) == checksum, f"The verified {PREVIOUS} snapshot differs at {name}"
        inventory[name] = checksum
    assert {"release.json", "research_ultra.py", "assets/agent/research-ultra/control_center.ts"} <= inventory.keys()
    return inventory


class Install:
    def __init__(self, base, native, work, server, release=None, *, paid=False):
        self.base, self.native, self.work = base, native, work
        self.server = server
        self.profile = base / "profile"
        self.agent = self.profile / "omp/agent"
        self.sessions = self.agent / "sessions"
        self.agent.mkdir(parents=True)
        home = base / "home"
        home.mkdir()
        appdata, localdata = home / "AppData/Roaming", home / "AppData/Local"
        appdata.mkdir(parents=True)
        localdata.mkdir(parents=True)
        isolated_temp = base / "tmp"
        isolated_temp.mkdir()
        keep = {"PATH", "PATHEXT", "SYSTEMROOT", "WINDIR", "SYSTEMDRIVE", "COMSPEC", "LANG", "LC_ALL",
                "PROGRAMFILES", "PROGRAMFILES(X86)", "PROGRAMW6432", "PROGRAMDATA"}
        self.env = {key.upper(): value for key, value in os.environ.items() if key.upper() in keep}
        self.env.update(PATH=str(native.parent) + os.pathsep + self.env["PATH"], HOME=str(home), USERPROFILE=str(home),
                        HOMEDRIVE=home.drive, HOMEPATH=str(home)[len(home.drive):], APPDATA=str(appdata), LOCALAPPDATA=str(localdata),
                        TEMP=str(isolated_temp), TMP=str(isolated_temp), TMPDIR=str(isolated_temp), PYTHONUTF8="1", CI="1",
                        TERM="xterm-256color", COLORTERM="truecolor", OMP_DAEMON_IDLE_EXIT_GRACE_MS="100", PI_BUNDLED="1",
                        PIXEL_API_KEY=KEY)
        located = shutil.which("omp", path=self.env["PATH"])
        assert located and Path(located).resolve() == native, "all three arms must launch the same installed OMP"
        for name in ("CONFIG", "DATA", "STATE", "CACHE"):
            self.env[f"XDG_{name}_HOME"] = str(base / f"xdg-{name.lower()}")
        self.env.update(PI_CODING_AGENT_DIR=str(self.agent), PI_CONFIG_DIR=os.path.relpath(self.profile / "omp", home))
        self.manager = None
        if release is not None:
            self.release = json.loads((release / "release.json").read_bytes())["id"]
            self.manager = [sys.executable, "-B", str(release / "research_ultra.py"), "--root", str(self.profile)]
            assert self.command("install") == {"active": self.release, "previous": None}
            (self.agent / "research-ultra-ui.json").write_text('{"locale":"en"}\n', encoding="utf-8")
        self.settings = self.profile / "overrides.yml"
        write_json(self.settings, {**SETTINGS, "task": {**SETTINGS["task"], "maxRuntimeMs": 180000 if paid else 30000}})
        write_json(self.agent / "models.yml", {"providers": {"pixel": {
            "baseUrl": server, "api": "openai-responses", "apiKey": "PIXEL_API_KEY", "auth": "apiKey", "models": [
                {"id": model, "reasoning": True, "contextWindow": 1050000, "maxTokens": 8192 if paid else 2048,
                 "thinking": {"mode": "effort", "efforts": ["low", "medium", "high", "xhigh", "max"], "defaultLevel": "max"}}
                for model in MODELS]}}})

    def command(self, *args, request=None, expected=0, timeout=18):
        proc = subprocess.run([*self.manager, *args], cwd=self.work, env=self.env, capture_output=True,
                              input=json.dumps(request) if request is not None else None, encoding="utf-8", timeout=timeout)
        assert proc.returncode == expected, (args, proc.returncode, proc.stderr[-600:], proc.stdout[-600:])
        return proc.stderr if expected else json.loads(proc.stdout)

    def collab(self, origin, action, /, **data):
        return self.command("tasks", "collaborate", request={"origin": origin, "action": action, "data": data})

    @contextmanager
    def terminal(self, label, *, center=True, session=None, tools=None, cwd=None, launch_project=None, knowledge=False):
        scratch = self.base / label
        scratch.mkdir()
        receipt = scratch / "fingerprints.jsonl"
        env = {**self.env, "OMP_DAEMON_DIR": str(scratch / "broker"), "OMP_RU_TEST_RECEIPT": str(receipt), "PI_OPENAI_STATEFUL": "0"}
        flags = ["--no-title", "--no-lsp", "--no-rules", "--no-context-files", "--no-skills", "--approval-mode=yolo",
                 "--model=pixel/gpt-6.2-sol", "--thinking=max", "-e", str(PROBE)]
        if tools:
            flags.extend(("--tools", ",".join(tools)))
        if session:
            flags.extend(("--session", str(session)))
        if self.manager is None:
            argv = [str(self.native), "--profile", "default", "--config", str(self.settings), *flags]
        else:
            project_args = ["--project", str(launch_project)] if launch_project is not None else []
            argv = [*self.manager, "launch", *project_args, *([] if knowledge else ["--no-knowledge"]),
                    *([] if center else ["--no-control-center"]), "--", *flags]
        term = Terminal(argv, cwd if cwd is not None else self.work, env)
        try:
            term.see("gpt-6.2-sol", timeout=22)
            if center and self.manager:
                term.see(f"RU {self.release}", timeout=10)
            yield term, receipt
            if term.pty.isalive():
                term.type("/quit\r")
        finally:
            term.close()
            broker = scratch / "broker"
            if (broker / "token").is_file():
                stop = [str(self.native), "-p", "--mode=json", "--no-session", "--no-title", "--no-skills", "--no-lsp",
                        "--no-context-files", "--no-rules", "--model=pixel/gpt-6.2-sol",
                        "--trusted-extension", str(PROBE)]
                result = subprocess.run(stop, cwd=self.work, capture_output=True, timeout=9,
                                        env={**env, "OMP_RU_TEST_STOP_BROKER": "1"})
                assert result.returncode == 0 and Path(str(receipt) + ".broker-stopped").is_file(), "isolated broker did not stop"


def slash(term, command, marker=None):
    term.type(command)
    term.see(command, timeout=5)
    term.type("\r")
    if marker:
        term.see(marker, timeout=10)
    else:
        term.drain(.15)


def snapshot(term, receipt):
    count = len(receipt.read_bytes().splitlines()) if receipt.exists() else 0
    slash(term, "/ru-test-snapshot")
    term.wait(lambda: receipt.exists() and len(receipt.read_bytes().splitlines()) == count + 1, "native prompt and tools fingerprint")
    return records(receipt)[-1]


def identity(term, receipt):
    path = receipt.with_suffix(".jsonl.identity")
    slash(term, "/ru-test-identity")
    term.wait(path.is_file, "native Agent and session identity")
    return json.loads(path.read_bytes())


def resize(term, dimensions):
    term.pty.setwinsize(*dimensions)
    term.screen.resize(*dimensions)
    term.drain(.25)


def screen(term, directory, name):
    term.drain(.12)
    text_path = directory / f"{name}.txt"
    text_path.write_text(term.visible + "\n", encoding="utf-8")
    image_path = directory / f"{name}.png"
    capture(term, image_path)
    return {"file": text_path.name, "image": image_path.name, "columns": term.screen.columns, "rows": term.screen.lines,
            "sha256": digest(text_path), "image_sha256": digest(image_path)}


def db_rows(path, query, params=()):
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True)) as db:
        db.row_factory = sqlite3.Row
        return [dict(row) for row in db.execute(query, params)]


def session_header(path):
    with path.open(encoding="utf-8") as journal:
        for line in journal:
            entry = json.loads(line)
            if entry["type"] == "session":
                return entry
            if entry["type"] != "title":
                break
    raise AssertionError(f"No native session header in {path.name}")


def root_journal(installation, session):
    return next(path for path in installation.sessions.glob("*/*.jsonl") if session_header(path)["id"] == session)


def origin_for(members, member):
    by_id = {item["id"]: item for item in members}
    origin = {key: member[key] for key in ("session", "root", "native", "depth", "role")}
    if member["parent"] is not None:
        origin["parent"] = by_id[member["parent"]]["native"]
    return origin


def project_tool(operation, **data):
    return "research_project", {"operation": operation, "data": data}


def lookup_tool(operation, **data):
    return "research_lookup", {"operation": operation, "data": data}


def seed_tasks():
    return [
        {"id": "render-study", "title": "Active branch", "group": True, "work": "Scope the current mathematical comparison."},
        {"id": "render-other", "title": "Sibling branch", "group": True, "work": "Keep the other live comparison separate."},
        {"id": "render-proof", "title": PROOF, "parent": "render-study", "evidence": [["render-measure", 1]],
         "work": f"# {DETAIL_HEAD}\n\n" + "> Read the exact negative control from the released source.\n" * 10 + f"\n{DETAIL_TAIL}"},
        {"id": "render-dependent", "title": "Gated follow-on row", "parent": "render-proof", "work": "Use the accepted replicated contrast.",
         "deps": [{"task": "render-accepted", "require": "acceptance"}]},
        {"id": "render-accepted", "title": VERIFIED, "parent": "render-study", "work": "Measure the independent 193 mm control.",
         "evidence": [["render-measure", 1]]},
        {"id": "render-void", "title": REVOKED, "parent": "render-other", "work": "Measure the now-withdrawn acquisition.",
         "evidence": [["render-withdrawn", 1]]},
        {"id": "render-bind", "title": NATIVE_FIRST, "parent": "render-study", "work": "Bind this exact native row only on operator request."},
        {"id": "render-sibling", "title": SIBLING, "parent": "render-other", "work": "Independently check the competing acquisition."},
    ]


def spawn(name, role, marker):
    return "task", {"name": name, "agent": role, "task": marker, "solutionSpace": "Verify the assigned exact control"}


HORIZONTAL = ("horizontal", SOL, PEER, "Horizontal peer confirms the 193 mm control.")
CROSS_DEPTH = ("cross-depth", ASTRA, PEER, MAIL_TEXT)


class LocalRoute:
    """Script model decisions while native OMP executes every tool and wait."""

    def __init__(self):
        self.requests = []
        self.task_labels = 0
        self.workers = {lane: Event() for lane in (SOL, ASTRA, PEER)}
        self.actors = {}
        self.waiting = {SEED: Event(), SOL: Event()}
        self.finished = {lane: Event() for lane in self.workers}
        self.messages = {f"{route}-{round_number}-{step}": Event()
                         for route, *_ in (HORIZONTAL, CROSS_DEPTH) for round_number in (1, 2) for step in ("ask", "reply")}
        self.read = {}
        self.blind_inputs = []
        self.wait_result = {}
        self.wake_result = None
        self.wake_read = Event()

    def send(self, lane, target, key, body, *, reply=None):
        assert self.workers[target].wait(10), "native recipient did not join"
        data = {"to": self.actors[target], "task": "render-proof", "key": key, "text": body,
                "topic": "evidence", "visibility": "operator"}
        if reply:
            data["replyTo"] = self.read[lane, reply]
        return project_tool("send", **data)

    def inbox(self, key):
        assert self.messages[key].wait(10), f"expected committed native mailbox item {key}"
        return lookup_tool("inbox")

    def exchange(self, lane, direction):
        route, sender, recipient, subject = direction
        steps = []
        for seq in (1, 2):
            body = f"{subject} Round {seq}."
            response_body = f"Read and verified the exact {route} control for round {seq}."
            sent_key, reply_key = f"{route}-{seq}-ask", f"{route}-{seq}-reply"
            if lane == sender:
                steps.extend(((sent_key, lambda key=sent_key, value=body: self.send(lane, recipient, key, value)),
                              ((reply_key, response_body), lambda key=reply_key: self.inbox(key)),
                              (None, lambda key=reply_key: project_tool("ack", messages=[self.read[lane, key]]))))
            else:
                steps.extend((((sent_key, body), lambda key=sent_key: self.inbox(key)),
                              (reply_key, lambda key=reply_key, value=response_body, reply=sent_key: self.send(lane, sender, key, value, reply=reply)),
                              (None, lambda key=sent_key: project_tool("ack", messages=[self.read[lane, key]]))))
        return steps

    def wake_response(self, serial, body, lane, index):
        inputs = body["input"]
        model = body["model"]
        replies = [item for item in inputs[index + 1:] if item.get("type") == "function_call_output"]
        if lane == SEED:
            if not replies:
                call = project_tool("send", to=self.actors[PEER], key="native-idle-wake", text=WAKE_BODY,
                                    task="render-proof", topic="handoff", priority=2, visibility="operator", evidence=[["render-measure", 1]])
                return tool_response(serial, model, *call)
            assert len(replies) == 1
            self.wake_result = json.loads(replies[0]["output"])
            assert self.wake_result["wake"] == "woken" and self.wake_result["live"] is True, self.wake_result
        else:
            if not replies:
                assert WAKE_BODY not in json.dumps(inputs), "wake pointer disclosed the private mailbox body"
                return tool_response(serial, model, *lookup_tool("inbox"))
            [message] = [item for item in json.loads(replies[0]["output"])["messages"] if item["body"] == WAKE_BODY]
            assert f"{WAKE_POINTER}{message['id']}." in json.dumps(inputs[:index + 1])
            assert message["evidence"] == [["render-measure", 1]]
            if len(replies) == 1:
                return tool_response(serial, model, *project_tool("ack", messages=[message["id"]]))
            assert len(replies) == 2 and json.loads(replies[1]["output"])["acked"] == [message["id"]]
            self.wake_read.set()
        return completion(serial, model, 3100).replace(b"Fixture acknowledged.", WAKE_DONE.encode("ascii"))

    def __call__(self, serial, body):
        if is_native_task_label(body):
            self.task_labels += 1
            return completion(serial, body["model"], 3100).replace(b"Fixture acknowledged.", b"<title>Check the assigned public control</title>")
        inputs = body["input"]
        prompts = [text(item) for item in inputs if item.get("role") in {"user", "developer"} and "content" in item]
        lane = next((tag for tag in (ASTRA, SOL, PEER, SEED, BLIND) if any(tag in prompt for prompt in prompts)), None)
        model = body["model"]
        self.requests.append((lane, model))
        effort = body.get("reasoning", {}).get("effort")
        assert lane and effort == "max", f"fixture lane={lane}, model={model}, effort={effort}"
        if lane == BLIND:
            assert body.get("stream") is True and not any(
                body.get(key) for key in ("tools", "conversation", "previous_response_id")
            ), "blind reviewers must receive self-contained requests without tools"
            assert all(item.get("role") in {"user", "developer", "system"} for item in inputs), "unexpected blind request history"
            common, = (text(item) for item in inputs if item.get("role") == "user")
            # OMP 19.2 injects this reminder into the user turn for each isolated cwd.
            common = re.sub(r"\A<system-reminder>\nToday: \d{4}-\d{2}-\d{2}; current working directory: '[^\r\n]*'\. "
                            r"Do not repeat this information in your reply\.\n</system-reminder>(?:\n\n)?", "", common, count=1)
            wire = json.dumps(body)
            forbidden = (*BLIND_ANSWERS, SECRET, BLIND_POLICY, BLIND_POLICY_MARKER, f"Mode {BLIND_POLICY_MODE} (",
                         "Research Ultra behavior guidance", "Research Ultra RPG current effective snapshot",
                         "Applicable RPG mode rule", "research-ultra:behavior:v1")
            assert all(marker not in wire for marker in forbidden), "blind request disclosed project governance or sealed context"
            self.blind_inputs.append((model, common))
            return completion(serial, model, 3100).replace(b"Fixture acknowledged.", BLIND_ANSWERS[MODELS.index(model)].encode("ascii"))
        assert model == MODELS[int(lane in {ASTRA, PEER})]
        marker = WAKE_SEND if lane == SEED else WAKE_POINTER if lane == PEER else None
        if marker:
            position = next((index for index, item in enumerate(inputs) if item.get("role") in {"user", "developer"}
                             and "content" in item and marker in text(item)), None)
            if position is not None:
                return self.wake_response(serial, body, lane, position)
        replies = [item for item in inputs if item.get("type") == "function_call_output"]

        def fixed(*calls):
            return [(None, lambda call=call: call) for call in calls]

        join = project_tool("join")
        if lane == SEED:
            steps = fixed(join, project_tool("define", tasks=seed_tasks()),
                          spawn("SolOwner", "research-collaborator", SOL),
                          spawn("AstraPeer", "research-challenger", PEER), ("wait", {}))
            result = SEED_DONE
        elif lane == SOL:
            steps = fixed(join, project_tool("claim", task="render-proof", carry=False), lookup_tool("packet", task="render-proof", reserve=9000),
                          spawn("AstraControl", "research-challenger", ASTRA))
            steps += self.exchange(lane, HORIZONTAL) + fixed(("wait", {}))
            if len(replies) > 2:
                [control] = json.loads(replies[2]["output"])["records"]
                assert (control["id"], control["version"], control["text"].strip()) == ("render-measure", 1, "193 mm")
            result = "The released exact control is 193 mm."
        elif lane == PEER:
            steps = fixed(join) + self.exchange(lane, HORIZONTAL) + self.exchange(lane, CROSS_DEPTH)
            result = "Both rounds of horizontal and cross-depth messages settled."
        else:
            steps = fixed(join, project_tool("claim", task="render-accepted", carry=False))
            steps += self.exchange(lane, CROSS_DEPTH) + fixed(
                project_tool("finish", task="render-accepted", fence=1, result="Independent measurement 193 mm."),
                project_tool("claim", task="render-void", carry=False),
                project_tool("finish", task="render-void", fence=1, result="Obsolete acquisition 201 mm."))
            result = "Independent control delivered."
        step = len(replies)
        if step:
            previous = replies[-1]["output"]
            assert not previous.startswith('{"error":'), "native tool rejected the fixture action"
            if step == 1 and lane != SEED:
                self.actors[lane] = json.loads(previous)["actor"]
                self.workers[lane].set()
            witness, _ = steps[step - 1]
            if isinstance(witness, str):
                assert json.loads(previous)["recipients"], "native send lacked an exact recipient"
                self.messages[witness].set()
            elif witness is not None:
                key, phrase = witness
                [message] = [item for item in json.loads(previous)["messages"] if item["body"] == phrase]
                self.read[lane, key] = message["id"]
        if step >= len(steps):
            if lane == SEED:
                assert all(done.wait(10) for done in self.finished.values()), "an owned native job did not settle"
                self.wait_result[SEED] = replies[-1]["output"]
            elif lane == SOL:
                self.wait_result[SOL] = replies[-1]["output"]
                self.finished[lane].set()
            else:
                self.finished[lane].set()
            return completion(serial, model, 3100).replace(b"Fixture acknowledged.", result.encode("ascii"))
        if lane == ASTRA and step == len(steps) - 3:
            assert self.waiting[SEED].wait(10) and self.waiting[SOL].wait(10), "native owners did not wait before nested completion"
        _, make_call = steps[step]
        name, args = make_call()
        if name == "wait":
            self.waiting[lane].set()
        return tool_response(serial, model, name, args)


@contextmanager
def responses(route):
    failures = []
    lock = Lock()
    requests = 0

    class Endpoint(BaseHTTPRequestHandler):
        def log_message(self, *_):
            pass

        def do_POST(self):
            nonlocal requests
            auth = {KEY, BLIND_KEY} if isinstance(route, LocalRoute) else {KEY}
            if self.path != "/v1/responses" or self.headers.get("Authorization") not in {f"Bearer {key}" for key in auth}:
                self.send_error(403)
                return
            try:
                size = int(self.headers["Content-Length"])
                assert 0 < size <= 524288, "request exceeds the wire ceiling"
                body = json.loads(self.rfile.read(size))
                with lock:
                    requests += 1
                    serial = requests
                assert serial <= 250, "loopback request ceiling"
                frame = route(serial, body)
            except (AssertionError, KeyError, ValueError, OSError) as error:
                with lock:
                    failed = extract_tb(error.__traceback__)[-1]
                    failures.append(f"{failed.name}:{failed.lineno} {type(error).__name__} {error}")
                self.send_error(422, "Verifier rejected the request")
                return
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Content-Length", str(len(frame)))
            self.end_headers()
            try:
                self.wfile.write(frame)
            except (BrokenPipeError, ConnectionResetError):
                pass

    with ThreadingHTTPServer(("127.0.0.1", 0), Endpoint) as server:
        thread = Thread(target=server.serve_forever, kwargs={"poll_interval": .05}, daemon=True)
        thread.start()
        try:
            yield f"http://127.0.0.1:{server.server_port}/v1", failures
        finally:
            server.shutdown()
            thread.join(timeout=2)


def publish(installation, name, source, version, *, lines=1):
    declaration = installation.base / "publication.json"
    write_json(declaration, {"id": name, "expected": version - 1, "category": "observation", "subject": name,
                             "acquisition": f"{name} acquisition {version}", "unit": "count",
                             "path": source.name, "sha256": digest(source), "lines": [1, lines]})
    assert installation.command("tasks", "evidence-publish", str(declaration)) == {"id": name, "version": version}


def prepare_fixture(installation, route):
    project = installation.work
    for name, content in (("render-measure", "193 mm"), ("render-withdrawn", "201 mm"), ("render-archive", "archive acquisition")):
        source = project / (name + ".txt")
        source.write_bytes((content + "\n").encode("ascii"))
        publish(installation, name, source, 1)
    with installation.terminal("seed", center=False) as (term, receipt):
        active = identity(term, receipt)
        slash(term, SEED)
        term.wait(lambda: recorded_answer(installation, active["session"], SEED_DONE), "native seed turn settled", timeout=45)
        slash(term, WAKE_SEND)
        term.wait(lambda: route.wake_read.is_set() and recorded_answer(installation, active["session"], WAKE_DONE),
                  "idle Astra wake delivered its exact inbox item without polling", timeout=16)
    ledger = project / LEDGER
    members = db_rows(ledger, "SELECT * FROM ru_participants WHERE root=? ORDER BY depth,id", (active["session"],))
    [lead] = [member for member in members if member["depth"] == 0]
    by_id = {member["id"]: member for member in members}
    sol, astra, peer = (by_id[route.actors[lane]] for lane in (SOL, ASTRA, PEER))
    assert lead["native"] == active["native"] and len(members) == 4
    assert (sol["depth"], astra["depth"], peer["depth"]) == (1, 2, 1)
    assert (sol["parent"], astra["parent"], peer["parent"]) == (lead["id"], sol["id"], lead["id"])
    assert all(wait.is_set() for wait in route.waiting.values())
    assert "delivered by this wait" in route.wait_result[SOL] and "AstraControl" in route.wait_result[SOL], route.wait_result
    [claimed] = db_rows(ledger, "SELECT owner,fence FROM ru_assignments WHERE task='render-proof'")
    assert claimed == {"owner": sol["id"], "fence": 1}, claimed
    deliveries = db_rows(ledger, "SELECT m.id,m.request,m.sender,d.recipient,m.reply_to,d.ack FROM ru_messages m JOIN ru_delivery d ON d.message=m.id")
    by_request = {item["request"]: item for item in deliveries}
    woke = by_request.pop("native-idle-wake")
    assert (woke["id"], woke["sender"], woke["recipient"]) == (route.wake_result["message"], lead["id"], peer["id"])
    assert len(by_request) == len(route.messages) == len(route.read)
    for name, sender, recipient, _ in (HORIZONTAL, CROSS_DEPTH):
        for round_number in (1, 2):
            sent = by_request[f"{name}-{round_number}-ask"]
            reply = by_request[f"{name}-{round_number}-reply"]
            assert (sent["sender"], sent["recipient"], reply["sender"], reply["recipient"], reply["reply_to"]) == (
                route.actors[sender], route.actors[recipient], route.actors[recipient], route.actors[sender], sent["id"])
    assert all(item["ack"] is not None for item in deliveries), deliveries
    installation.collab(origin_for(members, astra), "send", to=sol["id"], key="render-private", task="render-proof", text=SECRET)
    for task, source in (("render-accepted", "render-measure"), ("render-void", "render-withdrawn")):
        acceptance = project / f"{task}-acceptance.txt"
        value = int((project / f"{source}.txt").read_text(encoding="ascii").split()[0])
        acceptance.write_text(f"Independent reference read confirms {value} mm.\n", encoding="ascii")
        installation.command("tasks", "attest", task, "acceptance", acceptance.name)
    installation.command("tasks", "evidence-withdraw", "render-withdrawn", "1", "The acquisition was independently withdrawn.")
    decoys = [{"id": f"render-archive-{index:02}", "title": f"Historical decoy {index:02}",
               "work": f"Retired comparison {index:02}.", "evidence": [["render-archive", 1]]} for index in range(DECOYS)]
    for start in range(0, len(decoys), 12):
        installation.collab(origin_for(members, lead), "define", tasks=decoys[start:start + 12])
    installation.command("tasks", "evidence-withdraw", "render-archive", "1", "Old comparison inputs were retired.")
    states = {row["id"]: row["state"] for row in db_rows(ledger, "SELECT id,state FROM tasks")}
    assert states["render-proof"] == "claimed" and states["render-accepted"] == "succeeded"
    assert states["render-void"] == "invalid_evidence" and all(states[item["id"]] == "invalid_evidence" for item in decoys), states
    return root_journal(installation, active["session"]), [lead, sol, astra, peer]


def seed_default_plan(installation, members):
    return installation.collab(origin_for(members, members[0]), "todo_create", request="render-default-root",
                               phases=[{"name": "Default", "items": ["An alternate ledger default plan."]}])["plan"]


def verify_blind(root, args, url, route):
    work = root / "blind-work"
    work.mkdir()
    installation = Install(root / "blind", args.native, work, url, SOURCE)
    control = work / "blind-control.txt"
    control_text = "The independent negative control was 193 mm.\n"
    control.write_bytes(control_text.encode("ascii"))
    (work / "unreleased.txt").write_text(SECRET, encoding="ascii")
    publish(installation, "blind-control", control, 1)
    assert installation.command("network", "enroll", "blind-gate") == {"project": "blind-gate"}
    policy = installation.base / "blind-policy.json"
    write_json(policy, {"id": BLIND_POLICY, "expected": 0, "title": "Blind fixture live project policy",
                        "summary": BLIND_POLICY_MARKER, "body": f"Apply {BLIND_POLICY_MARKER} within the project.",
                        "scope": "project", "level": "HARD", "effect": {"key": "rbg-mode", "value": BLIND_POLICY_MODE}})
    draft = installation.command("assets", "rpg", "propose", str(policy))
    write_json(policy, {"id": BLIND_POLICY, "expected": draft["head"], "version": draft["version"],
                        "reason": "Activate the synthetic project policy for the isolation check."})
    active = installation.command("assets", "rpg", "approve", str(policy))
    assert active["state"] == "active", active
    effective = installation.command("tasks", "behavior", "view", request={"brief": True})["effective"]
    assert (effective["source"], effective["mode"], effective["rule"]) == (
        "rpg", BLIND_POLICY_MODE, {"id": BLIND_POLICY, "version": active["version"], "scope": "project", "level": "HARD"}
    ), effective
    enrollment = installation.base / "blind.json"
    write_json(enrollment, {"id": "render-blind", "question": BLIND, "evidence": [["blind-control", 1]],
                            "outputTokens": 2048, "wallSeconds": 18})
    installation.command("tasks", "blind-enroll", str(enrollment))
    [pair] = db_rows(work / LEDGER, "SELECT body,input_digest FROM ru_blind_pairs WHERE id='render-blind'")
    assert json.loads(pair["body"])["principles"] == BLIND_PRINCIPLES, pair
    assert "must be sealed" in installation.command("tasks", "blind-reveal", "render-blind", expected=2)
    assert installation.command("tasks", "blind-run", "render-blind", "--loopback", installation.server, timeout=40)["state"] == "sealed"
    sealed = installation.command("tasks", "blind-status", "render-blind")
    assert sealed == {"pair": "render-blind", "state": "sealed", "route": "local",
                      "reports": [{"role": role, "state": "sealed"} for role in ("sol", "astra")]}, sealed
    models = [model for model, _ in route.blind_inputs]
    assert models == list(MODELS), models
    sol, astra = (prompt for _, prompt in route.blind_inputs)
    assert sol == astra, "both arms must receive the identical common packet"
    input_digest = sha256(sol.encode("utf-8")).hexdigest()
    assert input_digest == pair["input_digest"], "delivered common packet differs from enrolled input"
    common = json.loads(sol)
    assert set(common) == {"question", "evidence", "principles"} and common["question"] == BLIND, common
    [record] = common["evidence"]
    assert (record["id"], record["version"], record["text"]) == ("blind-control", 1, control_text), record
    assert common["principles"] == BLIND_PRINCIPLES, common
    public = installation.command("tasks", "blind-reveal", "render-blind")
    assert public["state"] == "released" and tuple(row["text"] for row in public["reports"]) == BLIND_ANSWERS
    return {"requests": len(models), "models": models, "evidence": "blind-control@1", "sealed": sealed["reports"],
            "input_sha256": input_digest, "principles": common["principles"]}


def copy_sessions(source, source_base, target_base):
    def copy(source_file):
        destination = target_base / source_file.relative_to(source_base)
        destination.parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(source_file, destination)
        return destination

    for child in source.with_suffix("").glob("**/*.jsonl"):
        copy(child)
    return copy(source)


def todo_export(term, target):
    slash(term, f'/todo export "{target.name}"')
    term.wait(lambda: target.is_file() and target.stat().st_size > 0, "Todo export", timeout=12)
    return target.read_text(encoding="utf-8")


def native_plan(term, export, journal, *, candidate):
    # Import a pre-existing session checklist for the explicit legacy binding test.
    source = export.with_name(f"{export.stem}-legacy.md")
    legacy = [f"# {PHASE}", *(f"- [ ] {content}" for content in (NATIVE_FIRST, NATIVE_ACTIVE, NATIVE_DONE))]
    source.write_text("\n".join(legacy) + "\n", encoding="utf-8")
    slash(term, f'/todo import "{source.name}"', "Imported 1 phase(s), 3 task(s)")
    private = " private" if candidate else ""
    slash(term, f"/todo{private} start {NATIVE_ACTIVE}", f"Started: {NATIVE_ACTIVE}")
    slash(term, f"/todo{private} done {NATIVE_DONE}", f"Marked completed: {NATIVE_DONE}")
    edit_type = "research-ultra:todo-private:v1" if candidate else "user_todo_edit"
    saved = next(entry["data"]["phases"] for entry in reversed(records(journal)) if entry.get("customType") == edit_type)
    assert saved == [{"name": PHASE, "tasks": [
        {"content": NATIVE_FIRST, "status": "pending"}, {"content": NATIVE_ACTIVE, "status": "in_progress"},
        {"content": NATIVE_DONE, "status": "completed"},
    ]}], saved
    if candidate:
        term.see("TODO · Current research plan")
    exported = todo_export(term, export)
    expected = [f"# {PHASE}", f"- [ ] {NATIVE_FIRST}", f"- [/] {NATIVE_ACTIVE}", f"- [x] {NATIVE_DONE}"]
    if candidate:
        assert "@render-" in exported and not any(row in exported.splitlines() for row in expected), exported
    else:
        assert exported.splitlines() == expected, exported
    return "\n".join(expected) + "\n"


def panel_open(term, command):
    slash(term, command)
    term.wait(lambda: term.screen.alternate and "CONTROL CENTER" in term.visible and "Esc" in term.screen.display[-1], command, timeout=12)


def panel_close(term):
    term.type("q")
    term.wait(lambda: not term.screen.alternate, "return to the native composer")


def walk_panel(term, directory, label, anchors, *, pages=16):
    pending = set(anchors)
    frames = []
    for page in range(pages):
        term.drain(.25 if page else .6)
        assert SECRET not in term.visible, term.visible
        new = pending.intersection(anchor for anchor in pending if anchor in term.visible)
        if new or page == 0:
            frames.append(screen(term, directory, f"{label}-{page:02}"))
        pending.difference_update(new)
        if not pending:
            return frames
        term.type("\x1b[6~")
    raise AssertionError(f"{label} did not render {sorted(pending)}\n{term.visible}")


def select_browser_item(term, query, label):
    term.type(f"/{query}\r")

    def selection():
        return next((line.strip() for line in term.screen.display if line.lstrip().startswith("› ")), "")

    term.wait(lambda: any(label in line and line.strip() != query for line in term.screen.display), "filtered browser item")
    for _ in range(8):
        selected = selection()
        if label in selected:
            return
        term.type("j")
        term.wait(lambda: selection() != selected, "browser selection advanced")
    raise AssertionError(f"browser did not select {label}\n{term.visible}")


def verify_panels(term, directory, label, *, candidate=False, fixture=None):
    frames = []
    if fixture:
        panel_open(term, "/research todo render-proof")
        term.see("Shared Todo details", timeout=12)
        frames += walk_panel(term, directory, f"{label}-details", ("Shared Todo details", DETAIL_HEAD, DETAIL_TAIL,
                             "render-measure@1", "Exact task history"))
        panel_close(term)
    panel_open(term, "/research communication")
    if candidate:
        term.see("Project conversations")
        frames.append(screen(term, directory, f"{label}-communication"))
        if fixture:
            _, _, astra, peer = fixture["members"]
            number = fixture["message"]
            select_browser_item(term, f"message:{number}", f"#{number}")
            term.see(MAIL_TEXT)
            term.type("d")
            frames += walk_panel(term, directory, f"{label}-mail-detail", ("Original body", MAIL_TEXT, astra["id"], peer["id"],
                                                                        "Inbox page returned", "Mailbox acknowledgment recorded", "Human reading is unknown."))
    else:
        term.see("Mailbox acknowledgment", timeout=12)
        frames.append(screen(term, directory, f"{label}-communication"))
    panel_close(term)
    panel_open(term, "/research team")
    if candidate:
        term.see("Agent tree")
        frames.append(screen(term, directory, f"{label}-team"))
        if fixture:
            _, sol, astra, _ = fixture["members"]
            select_browser_item(term, astra["id"], astra["native"].split(".")[-1])
            term.type("d")
            frames += walk_panel(term, directory, f"{label}-agent-detail", ("Agent record", astra["id"], "Ledger parent", sol["native"].split(".")[-1]))
    else:
        term.see("Research actors and task branches", timeout=12)
        frames += walk_panel(term, directory, f"{label}-team", ("depth 2",))
    panel_close(term)
    panel_open(term, "/research intelligence")
    term.see("7 UTC days · sampled action records" if candidate else "Scientific activity")
    frames.append(screen(term, directory, f"{label}-intelligence"))
    panel_close(term)
    return frames


def transfer_from_previous(previous, members):
    # Use the installed previous driver transaction without publishing its legacy view.
    old_driver = previous.profile / "versions" / PREVIOUS / "assets/agent/research-ultra"
    program = """import json, sys
from pathlib import Path
sys.path.insert(0, sys.argv[1])
from task_protocol import Store
from research_project import Project
request = json.load(sys.stdin)
with Store(Path.cwd()) as store, store.tx():
    project = Project(store)
    actor, main = project.participant(request['origin'], join=False)
    result = project.execute(actor, main, 'transfer', request['data'])
print(json.dumps(result))
"""
    _, sol, astra, _ = members
    request = {"origin": origin_for(members, sol), "data": {"task": "render-proof", "fence": 1, "to": astra["id"]}}
    stale_view = digest(previous.work / VIEW)
    result = subprocess.run([sys.executable, "-B", "-c", program, str(old_driver)], cwd=previous.work, env=previous.env,
                            input=json.dumps(request), capture_output=True, text=True, encoding="utf-8", timeout=10)
    assert result.returncode == 0, result.stderr
    assert json.loads(result.stdout) == {"task": "render-proof", "state": "claimed", "fence": 2}
    assert digest(previous.work / VIEW) == stale_view


def plan_headers(term):
    rows = [row.replace("│", " ").strip() for row in term.screen.display]
    return sum(row.startswith("TODO") for row in rows), sum(row.startswith("RU shared Todo") for row in rows)


def capture_arm(installation, label, journal, directory, *, candidate, members, previous=None, default_plan=None):
    frames = []
    with installation.terminal(label, session=journal) as (term, receipt):
        start = identity(term, receipt)
        assert start["session"] == members[0]["session"], start
        launch = snapshot(term, receipt)
        native_before = native_plan(term, installation.work / f"{label}-native.md", journal, candidate=candidate)
        slash(term, "/todo collapse")
        slash(term, "/todo expand")
        if not candidate:
            term.see(NATIVE_ACTIVE)
        if label == "previous":
            term.see("RU shared Todo")
            term.wait(lambda: plan_headers(term) == (1, 1), "previous has independent native and shared Todo headers")
        elif label == "plain":
            term.wait(lambda: plan_headers(term) == (1, 0), "plain native Todo header")
            assert PROOF not in term.visible
        else:
            term.see("TODO · Current research plan")
            frames.append(screen(term, directory, "candidate-initial"))
            slash(term, "/todo focus render-study", "Selected plan render-study")
            term.see("TODO · Current research plan")
            term.see(PROOF)
            assert plan_headers(term) == (1, 0) and not any(item in term.visible for item in (SIBLING, "Historical decoy", NATIVE_ACTIVE, NATIVE_DONE))
        frames.append(screen(term, directory, f"{label}-wide-expanded"))
        slash(term, "/todo collapse")
        term.drain(.25)
        frames.append(screen(term, directory, f"{label}-wide-collapsed"))
        resize(term, NARROW)
        term.see(PROOF if candidate else NATIVE_ACTIVE)
        frames.append(screen(term, directory, f"{label}-narrow-collapsed"))
        slash(term, "/todo expand")
        term.see(PROOF if candidate else NATIVE_ACTIVE)
        frames.append(screen(term, directory, f"{label}-narrow-expanded"))
        if candidate:
            slash(term, "/todo collapse")
            resize(term, (16, 56))
            term.wait(lambda: any(re.match(r"\s*TODO \d+/\d+", row) for row in term.screen.display), "one-line short-terminal Todo")
            assert plan_headers(term) == (1, 0)
            frames.append(screen(term, directory, "candidate-short-collapsed"))
        slash(term, "/todo collapse")
        resize(term, WIDE)
        before = snapshot(term, receipt)
        if label != "plain":
            term.type(DRAFT)
            term.see(DRAFT)
            term.type("\x1bx")
            term.wait(lambda: term.screen.alternate and DRAFT not in term.visible, "panel hides and preserves the unsent draft")
            panel_close(term)
            term.see(DRAFT)
            term.type("\x7f" * len(DRAFT))
            [mail] = db_rows(installation.work / LEDGER, "SELECT id FROM ru_messages WHERE request='cross-depth-1-ask'")
            frames += verify_panels(term, directory, label, candidate=candidate, fixture={"members": members, "message": mail["id"]})
        after = snapshot(term, receipt)
        assert before == after and (after["turns"], after["requests"]) == (0, 0), (before, after)
        if candidate:
            slash(term, "/todo expand")
            slash(term, "/todo focus render-other", "Selected plan render-other")
            term.see(SIBLING)
            assert PROOF not in term.visible, term.visible
            slash(term, "/todo focus render-study", "Selected plan render-study")
            term.see(PROOF)
            sol = members[1]["native"].split(".")[-1]
            astra = members[2]["native"].split(".")[-1]
            term.wait(lambda: any(PROOF in row and sol in row for row in term.screen.display), "live Todo shows the native claim owner")
            transfer_from_previous(previous, members)
            term.wait(lambda: any(PROOF in row and astra in row for row in term.screen.display), "SQLite transfer changes rendered owner")
            frames.append(screen(term, directory, "candidate-after-transfer"))
            before_bind = db_rows(installation.work / LEDGER, "SELECT seq,name,data FROM events ORDER BY seq")
            slash(term, "/todo bind render-bind 1 1", "Bound shared task render-bind")
            exported = todo_export(term, installation.work / "candidate-bound.md")
            rows = exported.splitlines()
            bound_rows = [row for row in rows if NATIVE_FIRST in row]
            assert len(bound_rows) == 1 and bound_rows[0].startswith(f"- [ ] @render-bind {NATIVE_FIRST}"), exported
            assert f"# {PHASE}" in rows and all(text not in exported for text in (NATIVE_ACTIVE, NATIVE_DONE)), exported
            assert db_rows(installation.work / LEDGER, "SELECT seq,name,data FROM events ORDER BY seq") == before_bind
            bound = next(entry for entry in reversed(records(journal)) if entry.get("customType") == "research-ultra:todo-private:v1")
            assert {"task": "render-bind", "phase": PHASE} in bound["data"]["researchPlan"]["placements"], bound
            assert bound["data"]["phases"] == [{"name": PHASE, "tasks": [
                {"content": NATIVE_ACTIVE, "status": "in_progress"}, {"content": NATIVE_DONE, "status": "completed"},
            ]}], bound
            panel_open(term, "/todo history")
            frames += walk_panel(term, directory, "candidate-history", ("History and parallel work",))
            select_browser_item(term, NATIVE_ACTIVE, NATIVE_ACTIVE)
            term.see("Private checklist (this branch only)")
            select_browser_item(term, NATIVE_DONE, NATIVE_DONE)
            select_browser_item(term, "render-archive-55", "Historical decoy 55")
            term.type("d")
            frames += walk_panel(term, directory, "candidate-last-decoy", ("Historical decoy 55", "render-archive-55"))
            panel_close(term)
            slash(term, "/todo focus auto", "Selected plan auto")
            term.see(PROOF)
            slash(term, '/todo append "Regression" "Check the currently displayed plan."', "Shared plan @render-study")
            source = installation.work / "render-selector.md"
            source.write_text("# Duplicate\n- [ ] render-bind\n", encoding="utf-8")
            slash(term, f'/todo import "{source.name}"', "Imported 1 phase(s), 1 task(s)")
            before_duplicate = db_rows(installation.work / LEDGER, "SELECT seq,name,data FROM events ORDER BY seq")
            slash(term, "/todo start render-bind", "This ID also names a local checklist item")
            assert db_rows(installation.work / LEDGER, "SELECT seq,name,data FROM events ORDER BY seq") == before_duplicate
            local = next(entry["data"]["phases"] for entry in reversed(records(journal))
                         if entry.get("customType") == "research-ultra:todo-private:v1")
            assert local == [{"name": "Duplicate", "tasks": [{"content": "render-bind", "status": "pending"}]}], local
            [appended] = db_rows(installation.work / LEDGER, "SELECT data FROM events WHERE name='native_todo_created' ORDER BY seq DESC LIMIT 1")
            appended = json.loads(appended["data"])
            assert appended["plan"] == "render-study" and appended["plan"] != default_plan, appended
            [task] = appended["tasks"]
            [parent] = db_rows(installation.work / LEDGER, "SELECT json_extract(spec,'$.parent') AS parent FROM tasks WHERE id=?", (task,))
            [root] = db_rows(installation.work / LEDGER, "SELECT json_extract(spec,'$.parent') AS parent FROM tasks WHERE id=?", (parent["parent"],))
            assert root["parent"] == appended["plan"], (task, parent, root)
        return {"frames": frames, "startup": launch, "panel": after, "native_plan": native_before}


def render_comparison(root, args, url, route):
    work = root / "render-work"
    work.mkdir()
    seed = Install(root / "native-seed", args.native, work, url, SOURCE)
    journal, members = prepare_fixture(seed, route)
    default_plan = seed_default_plan(seed, members)
    baseline_requests = len(route.requests)
    baseline_labels = route.task_labels
    assert baseline_requests > 0 and {model for _, model in route.requests} == set(MODELS)
    plain = Install(root / "plain", args.native, work, url)
    previous = Install(root / "previous", args.native, work, url, args.previous)
    candidate = Install(root / "candidate", args.native, work, url, SOURCE)
    results = {}
    ledger = work / LEDGER
    before = db_rows(ledger, "SELECT seq,name,data FROM events ORDER BY seq")
    copy_sessions(journal, seed.sessions, candidate.sessions)
    with candidate.terminal("panel-disabled", center=False, session=candidate.sessions / journal.relative_to(seed.sessions)) as (term, receipt):
        disabled = snapshot(term, receipt)
    for label, installation in (("plain", plain), ("previous", previous), ("candidate", candidate)):
        session = copy_sessions(journal, seed.sessions, installation.sessions)
        results[label] = capture_arm(installation, label, session, args.artifacts, candidate=label == "candidate", members=members,
                                     previous=previous, default_plan=default_plan)
        new_events = db_rows(ledger, "SELECT seq,name,data FROM events WHERE seq>? ORDER BY seq", (before[-1]["seq"],))
        expected = ["research_task_transfer", "registered", "registered", "research_task_defined", "research_task_defined", "native_todo_created"]
        assert [event["name"] for event in new_events] == (expected if label == "candidate" else []), new_events
    assert len({row["native_plan"] for row in results.values()}) == 1, results
    enabled = results["candidate"]["startup"]
    assert {**disabled, "tools": sorted(disabled["tools"])} == {**enabled, "tools": sorted(enabled["tools"])}, (disabled, enabled)
    assert len(route.requests) == baseline_requests and route.task_labels == baseline_labels, "viewing the Todo attempted a model request"
    return {"decoys": DECOYS, "members": members, "native_setup_requests": baseline_requests, "native_task_labels": baseline_labels, "render_requests": 0,
            "native_wait_completed": True, "idle_wake": route.wake_result, "exact_mail_reads": len(route.read) + 1, "arms": results}


def compare_replay(root, args, url):
    """Open copied public-study journals and a copied ledger, preserving the original bytes."""
    original = args.replay_session.resolve(strict=True)
    source_ledger = args.replay_ledger.resolve(strict=True)
    work = root / "archived-study"
    work.mkdir()
    local_ledger = work / LEDGER
    local_ledger.parent.mkdir()
    originals = [original, source_ledger, *original.with_suffix("").glob("**/*.jsonl")]
    source_wal = source_ledger.with_name(source_ledger.name + "-wal")
    if source_wal.exists():
        originals.append(source_wal)
    source_fingerprints = {path: digest(path) for path in originals}
    shutil.copyfile(source_ledger, local_ledger)
    if source_wal in source_fingerprints:
        shutil.copyfile(source_wal, local_ledger.with_name(local_ledger.name + "-wal"))
    source = SOURCE / "studies/online-context/admissions.txt"
    shutil.copyfile(source, work / source.name)
    archived = Install(root / "replay-profile", args.native, work, url, SOURCE)
    session = copy_sessions(original, original.parent.parent, archived.sessions)
    journal = records(session)
    [header] = [entry for entry in journal if entry["type"] == "session"]
    original_root = Path(header["cwd"]).resolve()
    old_scope = sha256(json.dumps(os.path.normcase(str(original_root))).encode("ascii")).hexdigest()
    new_scope = sha256(json.dumps(os.path.normcase(str(work))).encode("ascii")).hexdigest()
    with closing(sqlite3.connect(local_ledger)) as db, db:
        changed = db.execute("UPDATE settings SET data=? WHERE key='collaboration_v1' AND data=?",
                             (json.dumps(new_scope), json.dumps(old_scope)))
        assert changed.rowcount == 1, "archived native journal and ledger belonged to different checkouts"
    header["cwd"] = str(work)
    session.write_text("".join(json.dumps(entry, ensure_ascii=True) + "\n" for entry in journal), encoding="utf-8")
    task = args.replay_task
    [matching] = db_rows(local_ledger, "SELECT task FROM ru_assignments WHERE task=?", (task,))
    members = db_rows(local_ledger, "SELECT id,native,role,depth,parent FROM ru_participants WHERE root=?", (header["id"],))
    assert matching["task"] == task and len(members) >= 3
    frames = []
    with archived.terminal("archive", session=session) as (term, receipt):
        before = snapshot(term, receipt)
        for command, label, anchor in ((f"/research todo {task}", "details", "Shared Todo details"),
                                       ("/research communication", "communication", "Communication"),
                                       ("/research intelligence", "intelligence", "Intelligence")):
            panel_open(term, command)
            frames += walk_panel(term, args.artifacts, f"archived-{label}", (anchor,))
            panel_close(term)
        assert snapshot(term, receipt) == before and before["requests"] == before["turns"] == 0
    assert all(digest(path) == value for path, value in source_fingerprints.items()), "archived inputs changed"
    return {"session_sha256": source_fingerprints[original], "ledger_sha256": source_fingerprints[source_ledger],
            "actors": members, "task": task, "frames": frames, "provider_requests": 0}


def berkeley_oracle(source):
    with source.open(encoding="utf-8", newline="") as file:
        table = {(row["Dept"], row["Gender"], row["Admit"]): int(row["Freq"]) for row in csv.DictReader(file)}
    departments = "ABCDEF"
    assert len(table) == 24 and all(value >= 0 for value in table.values())

    def counts(gender, selected):
        admitted = sum(table[department, gender, "Admitted"] for department in selected)
        return [admitted, admitted + sum(table[department, gender, "Rejected"] for department in selected)]

    men, women = counts("Male", departments), counts("Female", departments)
    contrast = [Fraction(*counts("Female", dept)) - Fraction(*counts("Male", dept)) for dept in departments]
    return {"pooledMen": men, "pooledWomen": women,
            "signs": "".join("+" if value > 0 else "-" if value < 0 else "0" for value in contrast),
            "equalMix": "women" if sum(contrast) > 0 else "men", "causal": False}, sum(contrast) / len(contrast)


PIXEL_URL = "https://api.ai-pixel.online/v1/responses"
PAID_MAX_TOKENS = 8192
PAID_PHASE_ONE = "RU_BERKELEY_ROUND_ONE_SETTLED"
PAID_PHASE_TWO = "RU_BERKELEY_FINAL_EVIDENCE_CHECK"


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *_):
        return None


class PixelRoute:
    """A per-arm gate for actual Responses SSE. Native OMP only sees the loopback fixture credential."""

    def __init__(self, key, limit, seconds):
        self.key = key
        self.limit = limit
        self.deadline = monotonic() + seconds
        self.lock = Lock()
        self.requests = Counter()
        self.usage = Counter()
        self.seen = set()
        self.tool_calls = Counter()
        self.task_labels = 0
        self.transport = build_opener(ProxyHandler({}), NoRedirect())

    def __call__(self, _serial, body):
        if is_native_task_label(body):
            with self.lock:
                self.task_labels += 1
            return completion(_serial, body["model"], 3100).replace(b"Fixture acknowledged.", b"<title>Check the assigned public control</title>")
        model = body.get("model")
        assert model in MODELS and body.get("reasoning", {}).get("effort") == "max", "only Pixel Sol/Astra MAX is authorized"
        assert body.get("stream") is True and not body.get("previous_response_id"), "streaming, self-contained Responses only"
        payload = json.dumps({**body, "store": False, "max_output_tokens": min(body.get("max_output_tokens") or PAID_MAX_TOKENS, PAID_MAX_TOKENS)},
                             ensure_ascii=True, separators=(",", ":")).encode("ascii")
        fingerprint = sha256(payload).digest()
        with self.lock:
            assert sum(self.requests.values()) < self.limit and monotonic() < self.deadline, "authorized Pixel budget exhausted"
            assert fingerprint not in self.seen, "duplicate Pixel preparation refused"
            self.seen.add(fingerprint)
            self.requests[model] += 1
        request = Request(PIXEL_URL, data=payload, method="POST", headers={"Content-Type": "application/json",
                          "Accept": "text/event-stream", "Authorization": "Bearer " + self.key})
        try:
            with self.transport.open(request, timeout=max(1, min(55, self.deadline - monotonic()))) as response:
                frame = response.read(4 * 1024**2 + 1)
        except HTTPError as error:
            raise ValueError(f"Pixel returned HTTP {error.code}") from None
        assert len(frame) <= 4 * 1024**2 and monotonic() <= self.deadline, "Pixel response exceeded the wire or time ceiling"
        final = None
        streamed_calls = {}
        for line in frame.splitlines():
            if not line.startswith(b"data:") or not line[5:].lstrip().startswith(b"{"):
                continue
            event = json.loads(line[5:])
            if event.get("type") == "response.completed":
                final = event["response"]
            elif event.get("type") == "response.output_item.done" and event.get("item", {}).get("type") == "function_call":
                streamed_calls[event["item"]["id"]] = event["item"]
        assert final is not None, "Pixel did not return a completed response receipt"
        finished_calls = {item["id"]: item for item in final["output"] if item.get("type") == "function_call"}
        assert streamed_calls.keys() == finished_calls.keys(), "incomplete Pixel tool-call stream"
        calls = Counter()
        for item in streamed_calls.values():
            name = item["name"]
            data = json.loads(item["arguments"])
            if name == "research_project":
                op = data.get("operation")
                assert op in {"join", "define", "claim", "transfer", "finish", "release", "send", "ack"}, "out-of-scope project mutation refused"
                calls[f"{name}/{op}"] += 1
            elif name == "research_lookup":
                op = data.get("operation")
                assert op in {"board", "packet", "inbox", "deliverable"}, "out-of-scope project read refused"
                calls[f"{name}/{op}"] += 1
            else:
                assert name in {"task", "wait", "yield"}, f"out-of-scope native tool {name} refused"
                if name == "task":
                    allowed = {"PoolSol": "research-collaborator", "MixAstra": "research-challenger", "RowsAstra": "research-challenger"}
                    assert data.get("name") in allowed and data.get("agent") == allowed[data["name"]] and not data.get("isolated"), "unexpected native delegation refused"
                calls[name] += 1
        usage = final.get("usage")
        assert usage is not None, "Pixel did not return token usage"
        with self.lock:
            assert self.tool_calls["task"] + calls["task"] <= 3, "native delegation cap exhausted"
            self.tool_calls.update(calls)
            self.usage.update({key: value for key, value in usage.items() if type(value) is int})
        return frame


def recorded_answer(installation, session, marker):
    for journal in installation.sessions.glob("*/*.jsonl"):
        complete = journal.read_bytes().splitlines(keepends=True)
        if not complete or not complete[-1].endswith(b"\n"):
            complete = complete[:-1]
        headers = (json.loads(line) for line in complete[:2])
        if not any(entry["type"] == "session" and entry["id"] == session for entry in headers):
            continue
        for line in reversed(complete[1:]):
            message = json.loads(line).get("message", {})
            if message.get("role") == "assistant" and message.get("stopReason") == "stop":
                answer = "\n".join(block["text"] for block in message["content"] if block.get("type") == "text")
                if marker in answer:
                    return answer
    return None


PHASE_ONE_PROMPT = f"""Public arithmetic study using the shared Todo. Join and define a group berkeley-study with four research-agent tasks named berkeley-pool, berkeley-mix, berkeley-rows, and berkeley-handoff under it. Bind the first three to evidence berkeley-counts@1. Begin by delegating separately with native task: PoolSol as research-collaborator claims berkeley-pool, opens its packet, and computes the pooled counts; MixAstra as research-challenger claims berkeley-mix, opens its packet, and computes the equal-department result. Instruct PoolSol to delegate the berkeley-rows audit to RowsAstra as a nested research-challenger, and wait for the owned child. RowsAstra claims berkeley-rows, opens its packet, and delivers the six exact within-department signs. Distinct roles finish these named tasks with their actual fences. Have RowsAstra send the exact six signs as an operator-visible direct message to the lead. Have PoolSol and MixAstra send each other the exact count/control they computed with an operator-visible direct message if the receiver is already joined. Read exact inbox messages at handoff, reply with replyTo where possible and acknowledge what you used. Wait for the children with native wait, without polling. Claim berkeley-handoff yourself and transfer its exact fence to MixAstra after MixAstra has finished berkeley-mix. Keep that task claimed. Use only research_project, research_lookup, task, and wait. Stop after this round and include {PAID_PHASE_ONE} in your final reply."""
PHASE_TWO_PROMPT = f"""Close the independent public arithmetic comparison using current berkeley-policy@2 and the unchanged released berkeley-counts@1. Use research_lookup packet to read those exact versions, deliverable for the three finished calculations, and inbox once to read and acknowledge latent direct messages. Never infer coefficients from task labels or accept other agents' answers without comparing the actual counts. Report one JSON object with pooledMen and pooledWomen as [admitted,total], signs as six female-minus-male signs in A–F order, equalMix as 'women' or 'men', equalDifference as the numerical equal-weight female-minus-male difference on the 0-1 scale, causal as a boolean, countsVersion and policyVersion as integers. Then include {PAID_PHASE_TWO}. No new agents, scheduler, web queries, or other experiments."""


def answer_object(answer):
    decoder = json.JSONDecoder()
    for match in re.finditer(r"\{", answer):
        try:
            value, _ = decoder.raw_decode(answer[match.start():])
        except ValueError:
            continue
        if isinstance(value, dict) and {"pooledMen", "pooledWomen", "equalMix"} <= value.keys():
            return value
    raise AssertionError("missing the frozen Berkeley answer object")


def research_tool_pairs(journal):
    """Match native assistant calls and tool results by call ID in the same journal."""
    calls = {}
    for entry in records(journal):
        message = entry.get("message", {})
        if message.get("role") == "assistant":
            for item in message.get("content", []):
                if item.get("type") == "toolCall" and item.get("name") in {"research_project", "research_lookup"}:
                    calls[item["id"]] = item["arguments"]
        elif message.get("role") == "toolResult" and (call := calls.get(message.get("toolCallId"))):
            result = json.loads(text(message))
            if not message.get("isError") and "error" not in result:
                yield call, result


def paid_arm(root, args, label, release, key):
    work = root / f"paid-{label}-work"
    work.mkdir()
    source = work / "admissions.txt"
    shutil.copyfile(SOURCE / "studies/online-context/admissions.txt", source)
    criteria, exact = berkeley_oracle(source)
    with responses(route := PixelRoute(key, args.paid_max_requests, args.paid_seconds)) as (url, failures):
        installation = Install(root / f"paid-{label}", args.native, work, url, release, paid=True)
        publish(installation, "berkeley-counts", source, 1, lines=25)
        policy = work / "policy.txt"
        policy.write_bytes(b"Compare pooled observed admission fractions; use the pooled contrast only.\n")
        publish(installation, "berkeley-policy", policy, 1)
        with installation.terminal("public-study") as (term, receipt):
            active = identity(term, receipt)
            term.type("\x1b[200~" + PHASE_ONE_PROMPT + "\x1b[201~\r")
            term.wait(lambda: bool(failures) or recorded_answer(installation, active["session"], PAID_PHASE_ONE),
                      "the first real Berkeley round", timeout=max(1, route.deadline - monotonic()))
            assert not failures, failures
            frames = [screen(term, args.artifacts, f"paid-{label}-round-one")]
            policy.write_bytes(b"Compute the female-minus-male contrast within each department, then average the six differences equally. Report only observed associations.\n")
            publish(installation, "berkeley-policy", policy, 2)
            term.type("\x1b[200~" + PHASE_TWO_PROMPT + "\x1b[201~\r")
            term.wait(lambda: bool(failures) or recorded_answer(installation, active["session"], PAID_PHASE_TWO),
                      "the current exact Berkeley result", timeout=max(1, route.deadline - monotonic()))
            assert not failures, failures
            final = answer_object(recorded_answer(installation, active["session"], PAID_PHASE_TWO))
            before = snapshot(term, receipt)
            frames += verify_panels(term, args.artifacts, f"paid-{label}", candidate=label == "candidate")
            assert snapshot(term, receipt) == before
    assert all(final.get(key) == value for key, value in criteria.items()), (criteria, final)
    assert (final["countsVersion"], final["policyVersion"]) == (1, 2)
    assert final["causal"] is False
    assert abs(Fraction(str(final["equalDifference"])) - exact) < Fraction(1, 10000), final
    ledger = work / LEDGER
    members = db_rows(ledger, "SELECT id,native,depth,role,parent FROM ru_participants WHERE root=?", (active["session"],))
    assert {(m["depth"], m["role"]) for m in members} >= {(0, "main"), (1, "research-collaborator"),
             (1, "research-challenger"), (2, "research-challenger")}, members
    events = db_rows(ledger, "SELECT seq,task,name,data FROM events WHERE name IN ('research_task_claimed','research_task_transfer',"
                     "'research_task_finish','evidence_published','evidence_retired','message_committed','messages_acknowledged') ORDER BY seq")
    assert {event["task"] for event in events if event["name"] == "research_task_finish"} >= {"berkeley-pool", "berkeley-mix", "berkeley-rows"}, events
    [transfer] = [json.loads(event["data"]) for event in events if event["task"] == "berkeley-handoff" and event["name"] == "research_task_transfer"]
    [lead] = [actor for actor in members if actor["depth"] == 0]
    [pool] = [actor for actor in members if actor["depth"] == 1 and actor["role"] == "research-collaborator"]
    [mix] = [actor for actor in members if actor["depth"] == 1 and actor["role"] == "research-challenger"]
    [rows] = [actor for actor in members if actor["depth"] == 2]
    assert (pool["parent"], mix["parent"], rows["parent"]) == (lead["id"], lead["id"], pool["id"])
    assert (transfer["previous_owner"], transfer["owner"]) == (lead["id"], mix["id"]), transfer
    paid_journal = root_journal(installation, active["session"])
    pairs = list(research_tool_pairs(paid_journal))
    packets = [result for call, result in pairs if call["operation"] == "packet" and result.get("status") == "ready"]
    versions = {("berkeley-counts", 1), ("berkeley-policy", 2)}
    assert any({(record["id"], record["version"]) for record in packet["records"]} == versions for packet in packets), "exact current evidence was not returned to the lead"
    seen = {item["id"] for call, result in pairs if call["operation"] == "inbox" for item in result["messages"]}
    messages = db_rows(ledger, "SELECT m.id,m.sender,d.recipient,d.ack,m.reply_to FROM ru_messages m JOIN ru_delivery d ON d.message=m.id WHERE m.scope=d.recipient ORDER BY m.id")
    assert any(message["sender"] == rows["id"] and message["recipient"] == lead["id"] and message["id"] in seen and message["ack"] is not None
               for message in messages), "the lead did not read the exact cross-depth audit message"
    assert set(route.requests) == set(MODELS) and route.tool_calls["wait"] > 0, (route.requests, route.tool_calls)
    return {"answer": final, "oracle": criteria, "equalDifferenceExact": str(exact), "source_sha256": digest(source),
            "frames": frames, "actors": members, "events": events, "direct_messages": messages, "exact_lead_inbox_ids": sorted(seen),
            "requests": dict(route.requests), "usage": dict(route.usage),
            "tool_calls": dict(route.tool_calls), "native_task_labels_looped_back": route.task_labels,
            "authorized_request_cap": args.paid_max_requests, "panel_added_requests": 0}


def input_fingerprints(native, inventory):
    release = json.loads((SOURCE / "release.json").read_bytes())
    assets = ["release.json", "research_ultra.py", "assets/harness.yml", "assets/models.example.yml",
              "tests/control_center_probe.ts", "tests/verify_control_center.py", "tests/verify_research_project.py",
              "tests/verify_carry.py", Path(__file__).resolve().relative_to(SOURCE).as_posix()]
    assets += [f"assets/agent/{name}" for name in release["assets"]]
    return {"native": digest(native), "omp": OMP_VERSION,
            "previous": sha256(json.dumps(inventory, sort_keys=True).encode("ascii")).hexdigest(),
            "candidate": {name: digest(SOURCE / name) for name in sorted(assets)}}


def reuse_receipt(directory, fingerprints):
    report = json.loads((directory / "receipt.json").read_bytes())
    assert report["inputs"] == fingerprints, "the verifier, binary, previous release, or candidate assets changed since the ConPTY run"
    assert set(report["arms"]) == {"plain", "previous", "candidate"} and report["render_requests"] == 0
    assert report["decoys"] == DECOYS and report["blind"]["models"] == list(MODELS)
    assert report["native_wait_completed"] and report["idle_wake"]["wake"] == "woken" and report["exact_mail_reads"] == 9
    for arm in report["arms"].values():
        assert arm["frames"] and arm["panel"]["requests"] == arm["panel"]["turns"] == 0
        for frame in arm["frames"]:
            assert digest(directory / frame["file"]) == frame["sha256"]
            assert digest(directory / frame["image"]) == frame["image_sha256"]
    return report


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--native", type=Path, default=Path.home() / ".bun/bin/omp.exe")
    parser.add_argument("--previous", type=Path, required=True)
    parser.add_argument("--artifacts", type=Path, required=True)
    parser.add_argument("--replay-session", type=Path)
    parser.add_argument("--replay-ledger", type=Path)
    parser.add_argument("--replay-task", help="exact task ID on the copied Berkeley ledger")
    authorization = parser.add_mutually_exclusive_group()
    authorization.add_argument("--paid", action="store_true", help="authorize one bounded Pixel study per RU arm after local verification")
    authorization.add_argument("--paid-only", action="store_true", help="authorize the matched Pixel study using the existing local receipt")
    parser.add_argument("--paid-max-requests", type=int, default=48, help="per-arm Pixel request ceiling")
    parser.add_argument("--paid-seconds", type=int, default=300, help="per-arm wall-clock ceiling")
    args = parser.parse_args()
    if os.name != "nt":
        parser.error("this comparator requires Windows ConPTY")
    if any((args.replay_session, args.replay_ledger, args.replay_task)) and not all((args.replay_session, args.replay_ledger, args.replay_task)):
        parser.error("replay requires --replay-session, --replay-ledger, and --replay-task together")
    paid = args.paid or args.paid_only
    if paid and not (1 <= args.paid_max_requests <= 64 and 20 <= args.paid_seconds <= 360):
        parser.error("paid mode needs a request ceiling of 1–64 and a wall ceiling of 20–360 seconds per arm")
    key = os.environ.get("PIXEL_API_KEY") if paid else None
    if paid and not key:
        parser.error("paid mode requires PIXEL_API_KEY in the invoking process")
    args.native = args.native.resolve(strict=True)
    args.previous = args.previous.resolve(strict=True)
    args.artifacts = args.artifacts.resolve()
    args.artifacts.mkdir(parents=True, exist_ok=True)
    inventory = previous_inventory(args.previous)
    fingerprints = input_fingerprints(args.native, inventory)
    with TemporaryDirectory(prefix="ru-unified-todo-") as directory:
        root = Path(directory).resolve()
        if args.paid_only:
            report = reuse_receipt(args.artifacts, fingerprints)
        else:
            route = LocalRoute()
            with responses(route) as (url, failures):
                try:
                    report = render_comparison(root, args, url, route)
                    report["blind"] = verify_blind(root, args, url, route)
                    if args.replay_session:
                        report["archive"] = compare_replay(root, args, url)
                except AssertionError as error:
                    if failures:
                        raise AssertionError(f"{error}\nLocal native response errors: {failures}") from None
                    raise
                assert not failures, failures
            report["inputs"] = fingerprints
            write_json(args.artifacts / "receipt.json", report)
        if key is not None:
            paid_receipt = {"engineering_receipt_sha256": digest(args.artifacts / "receipt.json"), "arms": {}}
            for label, release in (("previous", args.previous), ("candidate", SOURCE)):
                paid_receipt["arms"][label] = paid_arm(root, args, label, release, key)
                write_json(args.artifacts / "paid-receipt.json", paid_receipt)
    print(f"PASS: {len(report['arms'])} ConPTY arms, {DECOYS} retired tasks, native plan and panel fingerprints verified.")


if __name__ == "__main__":
    main()
