"""Exercise the delivered Control Center in a Windows ConPTY, with local-only model routes."""
import argparse
from contextlib import ExitStack, closing
from copy import copy
import csv
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
from queue import Empty, Queue
import sqlite3
import subprocess
import sys
import tempfile
from threading import Thread
from time import monotonic, sleep, time_ns

import pyte
from winpty import PtyProcess
from wcwidth import wcwidth

from verify_carry import completion


SOURCE = Path(__file__).resolve().parents[1]


class Screen(pyte.Screen):
    def __init__(self, columns, lines):
        super().__init__(columns, lines)
        self.alternate = False
        self.primary = None

    @property
    def display(self):
        lines = []
        for y in range(self.lines):
            row = self.buffer[y]
            text = []
            x = 0
            while x < self.columns:
                glyph = row[x].data
                # A partial redraw can erase a wide glyph and leave its empty continuation cell.
                text.append(glyph or " ")
                x += 2 if glyph and wcwidth(glyph[0]) == 2 else 1
            lines.append("".join(text))
        return lines

    def set_mode(self, *modes, **kwargs):
        if kwargs.get("private") and 1049 in modes and not self.alternate:
            # DECSET 1049 switches buffers and saves the primary cursor. Some ConPTY
            # versions redraw only the changed rows after resetting the mode.
            self.primary = (self.buffer, self.cursor, self.margins, self.savepoints, self.lines, self.columns)
            self.buffer = copy(self.buffer)
            self.buffer.clear()
            self.cursor = copy(self.cursor)
            self.savepoints = []
            self.alternate = True
            self.cursor_position()
        super().set_mode(*modes, **kwargs)

    def reset_mode(self, *modes, **kwargs):
        if kwargs.get("private") and 1049 in modes and self.alternate:
            dimensions = self.lines, self.columns
            self.buffer, self.cursor, self.margins, self.savepoints, self.lines, self.columns = self.primary
            self.primary = None
            self.alternate = False
            self.resize(*dimensions)
            self.dirty.update(range(self.lines))
        super().reset_mode(*modes, **kwargs)


class OfflineModel(BaseHTTPRequestHandler):
    hits = []

    def do_POST(self):
        payload = json.loads(self.rfile.read(int(self.headers.get("Content-Length", "0"))) or b"{}")
        self.hits.append((self.path.split("?", 1)[0], tuple(sorted(payload)),
                          payload.get("model"), payload.get("max_output_tokens"), "ru-wave-" in json.dumps(payload)))
        frame = completion(len(self.hits), payload["model"], 3100)
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream")
        self.send_header("Content-Length", str(len(frame)))
        self.end_headers()
        self.wfile.write(frame)

    def log_message(self, *_):
        pass


class Terminal:
    def __init__(self, argv, cwd, env):
        self.screen = Screen(120, 34)
        self.stream = pyte.Stream(self.screen)
        self.pty = PtyProcess.spawn(argv, cwd=str(cwd), env=env, dimensions=(34, 120))
        self.events = Queue()
        self.bytes_seen = 0
        self.reader = Thread(target=self._read, daemon=True)
        self.reader.start()

    def _read(self):
        try:
            while text := self.pty.read(65_536):
                self.events.put(text)
        except (EOFError, OSError):
            pass
        finally:
            self.events.put(None)

    @property
    def visible(self):
        return "\n".join(line.rstrip() for line in self.screen.display)

    def wait(self, predicate, label, timeout=8):
        deadline = monotonic() + timeout
        while True:
            if predicate():
                return
            remaining = deadline - monotonic()
            if remaining <= 0:
                raise AssertionError(f"{label}\n{self.visible}")
            try:
                event = self.events.get(timeout=min(remaining, .10))
            except Empty:
                continue
            if event is None:
                raise AssertionError(f"OMP stopped waiting for {label}\n{self.visible}")
            self.bytes_seen += len(event.encode("utf-8"))
            self.stream.feed(event)

    def see(self, text, timeout=8):
        self.wait(lambda: text in self.visible, text, timeout)

    def drain(self, seconds):
        end = monotonic() + seconds
        while (remaining := end - monotonic()) > 0:
            try:
                event = self.events.get(timeout=remaining)
            except Empty:
                break
            if event is None:
                break
            self.stream.feed(event)

    def type(self, text):
        self.pty.write(text)

    def close(self):
        self.reader.join(timeout=.7)
        if self.pty.isalive():
            subprocess.run(["taskkill.exe", "/T", "/F", "/PID", str(self.pty.pid)],
                           capture_output=True, timeout=5, check=False)
        try:
            self.pty.close(force=True)
        finally:
            self.reader.join(timeout=2)


def capture(terminal, path):
    from PIL import Image, ImageDraw, ImageFont

    columns, lines = terminal.screen.columns, terminal.screen.lines
    cell_x, cell_y, margin = 10, 20, 16
    image = Image.new("RGB", (columns * cell_x + 2 * margin, lines * cell_y + 2 * margin), "#151820")
    draw = ImageDraw.Draw(image)
    fonts = Path(os.environ["WINDIR"]) / "Fonts"
    font = ImageFont.truetype(str(fonts / "consola.ttf"), 15)
    cjk_path = fonts / "msyh.ttc"
    cjk = ImageFont.truetype(str(cjk_path), 17) if cjk_path.is_file() else font
    palette = {"default": "#e5e9f0", "black": "#20242b", "red": "#ef6b75", "green": "#a9d67c",
               "yellow": "#eac571", "blue": "#81a9ed", "magenta": "#c99de7", "cyan": "#7fd4e3", "white": "#e5e9f0",
               "brightblack": "#8c96a8", "brightwhite": "#f5f5f5"}
    for y, row in terminal.screen.buffer.items():
        for x, cell in row.items():
            if not cell.data or cell.data == " " and cell.bg == "default" and not cell.reverse:
                continue
            fg = palette.get(cell.fg, "#" + cell.fg if len(cell.fg) == 6 else palette["default"])
            bg = None if cell.bg == "default" else palette.get(cell.bg, "#" + cell.bg if len(cell.bg) == 6 else None)
            if cell.reverse:
                fg, bg = bg or "#151820", fg
            left, top = margin + x * cell_x, margin + y * cell_y
            if bg:
                draw.rectangle((left, top, left + cell_x - 1, top + cell_y - 1), fill=bg)
            if cell.data in "▁▂▃▄▅▆▇█":
                height = round(cell_y * ("▁▂▃▄▅▆▇█".index(cell.data) + 1) / 8)
                draw.rectangle((left, top + cell_y - height, left + cell_x - 1, top + cell_y - 1), fill=fg)
            elif cell.data == "░":
                for dy in range(1, cell_y, 3):
                    for dx in range(1 + dy % 2, cell_x, 3):
                        draw.point((left + dx, top + dy), fill=fg)
            else:
                glyph_font = cjk if any("\u2e80" <= char <= "\uffef" for char in cell.data) else font
                draw.text((left, top + 1), cell.data, font=glyph_font, fill=fg)
    image.save(path)


def fingerprint(profile):
    files = ("state.json", "overrides.yml", "omp/agent/config.yml", "omp/agent/models.yml", "omp/agent/WATCHDOG.yml")
    return {name: hashlib.sha256((profile / name).read_bytes()).hexdigest() for name in files if (profile / name).is_file()}


def compare_live_gpu(terminal, manager, cwd, env, home, tools, pid, screens):
    # The original program is already running; every NVIDIA command below is a one-shot read.
    terminal.see(f"PID {pid}", timeout=7)
    started = monotonic()
    exe = str(Path(env["SYSTEMROOT"]) / "System32" / "nvidia-smi.exe")

    def vendor(query):
        argv = [exe, query, "--format=csv,noheader,nounits"]
        proc = subprocess.run(argv, env=env, capture_output=True, text=True, check=True, timeout=3)
        assert not proc.stderr.strip(), proc.stderr
        return list(csv.reader(proc.stdout.splitlines(), skipinitialspace=True))

    raw_devices = vendor("--query-gpu=uuid,index,driver_model.current,utilization.gpu,memory.used,memory.free,memory.total,temperature.gpu,power.draw")
    raw_apps = vendor("--query-compute-apps=gpu_uuid,pid,used_gpu_memory")
    uuid, raw_pid, memory = next(row for row in raw_apps if int(row[1]) == pid)
    native = next(row for row in raw_devices if row[0] == uuid)
    value = subprocess.run([*manager, "tasks", "resources"], cwd=cwd, env=env, capture_output=True, check=True, timeout=5)
    snapshot = json.loads(value.stdout)
    sid = snapshot["gpu_sample"]["id"]
    row = snapshot["gpus"][uuid.lower()]
    assert snapshot["gpu_sample"]["queries"]["compute"]["state"] == "ok", snapshot["gpu_sample"]
    assert str(row["index"]) == native[1] and row["driver_model"] == native[2] and row["total_mib"] == int(native[6])
    process = next(p for p in row["processes"] if p["pid"] == int(raw_pid))
    assert process["used_mib"] == (None if memory.strip("[]") == "N/A" else float(memory)), process
    terminal.type("r")
    terminal.see(f"#{sid}", timeout=3)
    mib = process["used_mib"]
    terminal.see(f"PID {pid}" if mib is None else f"PID {pid} · {mib:g} MiB VRAM")
    if mib is None and row["driver_model"] == "WDDM":
        terminal.see("per-process VRAM unavailable")
    terminal.see(f"{row['busy_pct']:g}% busy · {row['used_mib']:g}/{row['total_mib']:g} MiB used")

    # Feed that exact unmodified observation into the real admission policy, without a plan or dispatch.
    sys.path.insert(0, str(tools))
    try:
        from gpu_telemetry import admission_devices
        from task_schedule import Supply
        db_path = home / ".research-ultra-workstation" / "gpu-v1.sqlite"
        with closing(sqlite3.connect(db_path.as_uri() + "?mode=ro", uri=True, timeout=2)) as db:
            frame = next(f for (text,) in db.execute("SELECT frame FROM samples") if (f := json.loads(text))["id"] == sid)
        devices = admission_devices(frame)
        key = uuid.lower()
        assert any(p["pid"] == pid and p["state"] == "compute" for p in devices[key]["processes"]), devices
        request = {"resources": {"cpu": 1, "ram_mib": 64}, "gpu": {"devices": [key], "count": 1, "slots": 1, "vram_mib": 64, "shared": False}}
        caps = {"limits": request["resources"], "gpus": {key: {"slots": 1, "vram_mib": 128}}}
        allocation, reason, _ = Supply(caps, snapshot["host"], devices, []).choose(request)
        assert allocation is None and reason.startswith("GPU:"), (allocation, reason)
    finally:
        sys.path.pop(0)
    proof = {"source": snapshot["gpu_sample"], "elapsed_ms": round((monotonic() - started) * 1000, 2),
             "native": {"busy_pct": float(native[3]), "used_mib": int(native[4]), "free_mib": int(native[5]),
                        "total_mib": int(native[6]), "temperature_c": float(native[7]), "watts": float(native[8])},
             "shared": {k: row[k] for k in ("busy_pct", "used_mib", "free_mib", "total_mib", "temperature_c", "watts", "driver_model")},
             "pid": pid, "process_memory_mib": process["used_mib"], "admission": reason, "native_pid_count": len(raw_apps)}
    if screens:
        capture(terminal, screens / "gpu-live.png")
    print("RU_GPU_LIVE", json.dumps(proof))


def upgrade_with_running_work(seed, manager, env, checkout, previous, current, release_step):
    checkout.mkdir()
    plan = checkout / "workflow.json"
    worker = [sys.executable, "-B", str(SOURCE / "tests/task_payload.py"), "barrier", "preserved.txt"]
    plan.write_text(json.dumps({"schema": 1, "limits": {"cpu": 1, "ram_mib": 128}, "tasks": [
        {"id": "preserved", "argv": worker, "timeout": 40, "resources": {"cpu": 1, "ram_mib": 64},
         "artifacts": ["preserved.txt"]}]}), encoding="utf-8")
    for arguments in (["submit", str(plan)], ["approve", "preserved"]):
        subprocess.run([*seed, "tasks", *arguments], cwd=checkout, env=env, check=True, capture_output=True, timeout=8)

    def attempt():
        with closing(sqlite3.connect(checkout / ".ru-tasks/state.sqlite")) as db:
            return (db.execute("SELECT state,started FROM tasks WHERE id='preserved'").fetchone(),
                    db.execute("SELECT count(*) FROM events WHERE task='preserved' AND name='spawned'").fetchone()[0])

    with subprocess.Popen([*seed, "tasks", "run", "--until", "preserved"], cwd=checkout, env=env,
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE, encoding="utf-8") as runner:
        try:
            deadline = monotonic() + 8
            before = attempt()
            while before[1] != 1:
                assert runner.poll() is None and monotonic() < deadline, before
                sleep(.04)
                before = attempt()
            assert before[0][0] == "running" and before[0][1] is not None
            installed = release_step(manager, "install")
            assert installed == {"active": current, "previous": previous} and attempt() == before
            assert release_step(manager, "rollback") == {"active": previous, "previous": current}
            assert attempt() == before and runner.poll() is None
            assert release_step(manager, "install") == installed and attempt() == before
        finally:
            (checkout / "release").touch()
        stdout, stderr = runner.communicate(timeout=10)
        assert runner.returncode == 0, stderr
        assert json.loads(stdout)["targets"] == {"preserved": "succeeded"}
        assert attempt() == (("succeeded", before[0][1]), 1)
        assert (checkout / "preserved.txt").read_text(encoding="ascii") == "released"
    print("PASS: live CPU attempt survived isolated upgrade, rollback and reinstall with one spawned event.")
    return installed


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--native", type=Path, default=Path.home() / ".bun/bin/omp.exe")
    parser.add_argument("--screens", type=Path)
    parser.add_argument("--gpu-pid", type=int, help="cross-check an already running NVIDIA compute PID (read-only)")
    parser.add_argument("--upgrade-from", type=Path, help="installed release snapshot to seed the temporary profile before upgrading")
    args = parser.parse_args()
    keep = {"PATH", "PATHEXT", "SYSTEMROOT", "WINDIR", "SYSTEMDRIVE", "COMSPEC", "TEMP", "TMP", "TMPDIR",
            "HOME", "USERPROFILE", "APPDATA", "LOCALAPPDATA", "LANG", "LC_ALL", "HOMEDRIVE", "HOMEPATH", "PROGRAMFILES",
            "PROGRAMFILES(X86)", "PROGRAMW6432", "PROGRAMDATA"}
    env = {k: v for k, v in os.environ.items() if k.upper() in keep}
    env.update(PATH=str(args.native.resolve().parent) + os.pathsep + env["PATH"], PIXEL_API_KEY="offline-verification",
               PYTHONIOENCODING="utf-8", TERM="xterm-256color", COLORTERM="truecolor", CI="1", OMP_DAEMON_IDLE_GRACE_MS="0")
    with (tempfile.TemporaryDirectory(prefix="ru-control-center-") as directory,
          ThreadingHTTPServer(("127.0.0.1", 0), OfflineModel) as server, ExitStack() as shutdown):
        worker = Thread(target=server.serve_forever, daemon=True)
        worker.start()
        shutdown.callback(server.shutdown)
        temp = Path(directory)
        private = temp / "profile"
        workspace = temp / "work"
        broker = temp / "broker"
        env["OMP_DAEMON_DIR"] = str(broker)
        home = temp / "home"
        home.mkdir()
        env.update(HOME=str(home), USERPROFILE=str(home))
        lab = temp / "development.sqlite"
        with sqlite3.connect(lab) as conn:
            conn.executescript("""
                PRAGMA user_version=1;
                CREATE TABLE suites(id,split,size); INSERT INTO suites VALUES(1,'dev',2);
                CREATE TABLE contrasts(id,suite,holdout,model,baseline,candidates,status,repeats,revision,created_ns,report);
                CREATE TABLE experience(id,contrast,candidate,created_ns);
                CREATE TABLE stable(model,revision); INSERT INTO stable VALUES('sol',1);
                CREATE TABLE revisions(id,model,kind,created_ns);
                CREATE TABLE observations(contrast,repeat,slot,receipt);
            """)
            conn.execute("INSERT INTO contrasts VALUES(?,1,NULL,'sol',?,'[]','incomplete',2,1,?,NULL)",
                         ("a" * 32, "b" * 64, time_ns()))
        conn.close()
        env["OMP_RU_LAB_STATE"] = str(lab)
        workspace.mkdir()
        receipt = temp / "probe.jsonl"
        env["OMP_RU_TEST_RECEIPT"] = str(receipt)
        manager = [sys.executable, "-B", str(SOURCE / "research_ultra.py"), "--root", str(private)]
        current = json.loads((SOURCE / "release.json").read_bytes())["id"]

        def release_step(argv, action):
            result = subprocess.run([*argv, action], cwd=workspace, env=env, encoding="utf-8", capture_output=True, timeout=20)
            assert result.returncode == 0, result.stderr
            return json.loads(result.stdout)

        previous = None
        if args.upgrade_from is not None:
            snapshot = args.upgrade_from.resolve(strict=True)
            previous = json.loads((snapshot / "release.json").read_bytes())["id"]
            seed = [sys.executable, "-B", str(snapshot / "research_ultra.py"), "--root", str(private)]
            seeded = release_step(seed, "install")
            assert seeded == {"active": previous, "previous": None}
            old_manifest = private / "versions" / previous / "integrity.json"
            assert json.loads(old_manifest.read_bytes()) == json.loads((snapshot / "integrity.json").read_bytes())

        agent = private / "omp/agent"
        agent.mkdir(parents=True, exist_ok=True)
        models = {
            "providers": {"pixel": {"baseUrl": f"http://127.0.0.1:{server.server_port}/v1", "api": "openai-responses",
                "apiKey": "PIXEL_API_KEY", "auth": "apiKey", "models": [
                    {"id": f"gpt-6.2-{role}", "contextWindow": 1050000, "maxTokens": 2048, "reasoning": True,
                     "thinking": {"mode": "effort", "efforts": ["low", "medium", "high", "xhigh", "max"], "defaultLevel": "max"}}
                    for role in ("sol", "astra")]}},
        }
        model_catalog = agent / "models.yml"
        model_catalog.write_text(json.dumps(models), encoding="utf-8")
        overrides = private / "overrides.yml"
        settings = ("startup:\n  quiet: true\n  setupWizard: false\n  checkUpdate: false\n"
                    "retry:\n  enabled: false\n  modelFallback: false\n  maxRetries: 0\n"
                    "providers:\n  openaiResponsesWebsockets: false\n")
        overrides.write_text(settings, encoding="utf-8")
        personal = (model_catalog.read_bytes(), overrides.read_bytes())
        if previous and previous.startswith("0.4."):
            installed = upgrade_with_running_work(seed, manager, env, temp / "live-upgrade", previous, current, release_step)
        else:
            installed = release_step(manager, "install")
        assert installed == {"active": current, "previous": previous}
        assert (model_catalog.read_bytes(), overrides.read_bytes()) == personal

        plan = workspace / "workflow.json"

        def task_step(*options, expected=0, request=None):
            result = subprocess.run([*manager, "tasks", *options], cwd=workspace, env=env, encoding="utf-8",
                                    input=json.dumps(request) if request is not None else None, capture_output=True, timeout=8)
            assert result.returncode == expected, result.stderr + result.stdout
            return json.loads(result.stdout) if expected == 0 else result.stderr

        def register(*tasks):
            plan.write_text(json.dumps({"schema": 1, "limits": {"cpu": 1, "ram_mib": 128}, "tasks": tasks}), encoding="utf-8")
            task_step("submit", str(plan))

        def local_task(name, op, artifact, *params, **extra):
            return {"id": name, "kind": op, "argv": [sys.executable, "-B", str(SOURCE / "tests/task_payload.py"), op, artifact, *params],
                    "resources": {"cpu": 1, "ram_mib": 64}, "artifacts": [artifact], "timeout": 12, **extra}

        review = [{"task": "producer", "require": kind} for kind in ("acceptance", "decision")]
        register(local_task("train", "train", "fit.txt", ".18"), local_task("producer", "env", "source.txt"),
                 local_task("review-one", "env", "first.txt", deps=review))
        task_step("approve", "train", "producer", "review-one")
        nested = workspace / "nested-checkout"
        (nested / ".git").mkdir(parents=True)
        nested_plan = nested / "workflow.json"
        nested_plan.write_text(json.dumps({"schema": 1, "limits": {"cpu": 1, "ram_mib": 128},
                                          "tasks": [local_task("train", "env", "foreign.txt")]}), encoding="utf-8")
        for argv in (["submit", str(nested_plan)], ["approve", "train"]):
            subprocess.run([*manager, "tasks", *argv], cwd=nested, env=env, check=True, capture_output=True, timeout=8)
        wave = task_step("run", "--until", "review-one")
        assert wave["targets"] == {"review-one": "queued"} and "harness" not in wave
        register(local_task("review-two", "env", "second.txt", deps=review))
        task_step("approve", "review-two")
        advice, = task_step("status")["harness"]["actions"]
        assert advice["target"] == "review-two" and advice["from_task"] == "review-one"
        task_step("run", "--until", "review-two")
        harness_trials = task_step("audit")["harness"]["trials"]
        assert [trial["outcome"] for trial in harness_trials] == ["retained", "reused"]

        def stop_broker():
            if not (broker / "token").exists():
                return
            argv = [*manager, "launch", "--", "-p", "--mode=json", "--no-session", "--no-title",
                    "--no-lsp", "--no-skills", "--no-context-files", "--no-rules",
                    "--trusted-extension", str(SOURCE / "tests/control_center_probe.ts")]
            result = subprocess.run(argv, cwd=workspace, env={**env, "OMP_RU_TEST_STOP_BROKER": "1"},
                                    capture_output=True, text=True, timeout=9)
            assert result.returncode == 0, result.stderr
            assert receipt.with_suffix(".jsonl.broker-stopped").is_file(), "Test broker shutdown did not finish"

        shutdown.callback(stop_broker)
        if previous is not None:
            doctor = release_step(manager, "doctor")
            assert doctor["ok"] is True
            assert not OfflineModel.hits, OfflineModel.hits
            print(f"PASS: isolated {previous} -> {current} upgrade, preserved personal configuration, native doctor.")
        tui_settings = settings + "advisor:\n  enabled: false\n"
        overrides.write_text(tui_settings, encoding="utf-8")
        before = fingerprint(private)
        command = [*manager, "launch", "--", "--no-session", "--no-title", "--no-rules", "--no-context-files", "--no-skills",
                   "--no-lsp", "-e", str(SOURCE / "tests/control_center_probe.ts")]

        control = Terminal([*manager, "launch", "--no-control-center", *command[len(manager)+1:]], workspace, env)
        try:
            control.see("gpt-6.2-sol", timeout=12)
            control.type("/ru-test-snapshot\r")
            control.wait(lambda: receipt.is_file() and receipt.read_text().count("\n") >= 1, "panel-disabled fingerprint")
            control_fingerprint = json.loads(receipt.read_text())
            control.type("unsent draft")
            control.see("unsent draft")
            control.type("\x15/quit\r")
        finally:
            control.close()
        control_requests = list(OfflineModel.hits)
        OfflineModel.hits.clear()
        receipt.unlink()

        terminal = Terminal(command, workspace, env)
        try:
            terminal.see("Alt+X 打开", timeout=16)
            terminal.see(f"/jobs · RU {current}")
            if args.screens:
                args.screens.mkdir(parents=True, exist_ok=True)
                capture(terminal, args.screens / "control-center-startup.png")
            terminal.type("/ru-test-snapshot\r")
            terminal.wait(lambda: receipt.is_file() and receipt.read_text().count("\n") >= 1, "baseline fingerprint")
            terminal.type("unsent draft")
            terminal.see("unsent draft")
            opening = monotonic()
            terminal.type("\x1bx")
            terminal.wait(lambda: terminal.screen.alternate and "控制中心" in terminal.visible, "default Chinese fullscreen Control Center")
            terminal.see("上下文预算")
            open_ms = (monotonic() - opening) * 1000
            preference = agent / "research-ultra-ui.json"
            assert not preference.exists(), "opening the panel created a preference"
            if args.screens:
                capture(terminal, args.screens / "control-center-zh-CN.png")
            terminal.type("i")
            terminal.see("科研行为")
            terminal.type("?v")
            terminal.see("Keyboard")
            terminal.wait(lambda: preference.is_file() and json.loads(preference.read_bytes()) == {"locale": "en"}, "English preference persisted")
            terminal.type("1")
            terminal.see("CONTROL CENTER")
            assert "unsent draft" not in terminal.visible
            terminal.see("Context budget")
            terminal.type("\x1b[120;3:2u\x1b[D")
            terminal.see("RKG · Research knowledge graph")
            terminal.type("\x1b[C")
            terminal.see("Context budget")
            terminal.type("\x1b[C")
            terminal.see("Advisor  /  runtime")
            terminal.type("x\x1b[200~modal paste\x1b[201~")
            terminal.type("1")
            terminal.see("Context budget")
            if args.screens:
                capture(terminal, args.screens / "control-center-overview.png")
            terminal.type("3")
            terminal.see("Historical cache")
            terminal.see("TTFT p50/p95")
            if args.screens:
                capture(terminal, args.screens / "control-center-usage.png")
            terminal.type("h")
            terminal.see("1 retained · 1 reused")
            terminal.see("Review gates · review-two")
            terminal.see("Dev contrast · sol")
            if args.screens:
                capture(terminal, args.screens / "control-center-harness.png")
            terminal.type("t")
            terminal.see("Filter: kind:harness")
            terminal.see("Review gates · review-two")
            terminal.type("\r")
            terminal.see("Earlier trial: review-one")
            terminal.type("/\x1bv")
            terminal.see("筛选：kind:harness")
            terminal.type("\x1bv\x1b")
            terminal.see("Filter: kind:harness")
            terminal.see("Existing gate check: 2")
            if args.screens:
                capture(terminal, args.screens / "control-center-harness-detail.png")
            print("PASS: project Harness and explicit Lab coexist; Timeline links issued advice to its prior checked wave.")
            start_close = monotonic()
            terminal.type("\x1b[120;3u")
            terminal.wait(lambda: not terminal.screen.alternate and "unsent draft" in terminal.visible,
                          "CSI-u Alt+X returns to the original draft after evidence reads", timeout=1.5)
            close_ms = (monotonic() - start_close) * 1000
            terminal.type("\x1b[D!")
            terminal.see("unsent draf!t")
            terminal.type("\x7f\x1b[C\x1b[120;3u")
            terminal.wait(lambda: terminal.screen.alternate and "CONTROL CENTER" in terminal.visible, "CSI-u Alt+X opens")
            terminal.type("4")
            terminal.see("Session jobs · /jobs")
            terminal.wait(lambda: any("Session jobs · /jobs" in line and "│" in line and "Project queue" in line
                                      for line in terminal.screen.display), "Work shows jobs and project queue side by side")
            terminal.see("train  [ready]")
            if args.gpu_pid:
                compare_live_gpu(terminal, manager, workspace, env, home, agent / "research-ultra", args.gpu_pid, args.screens)
            if args.screens:
                capture(terminal, args.screens / "control-center-work.png")
            terminal.type("t")
            terminal.see("Filter: task:train")
            terminal.see("approved")
            terminal.type("\r")
            terminal.see("source: ledger")
            terminal.see("Ledger sequence")
            if args.screens:
                capture(terminal, args.screens / "control-center-timeline.png")
            terminal.type("g")
            terminal.see("CPU · host")
            terminal.see("RAM · host")
            terminal.wait(lambda: any(left.strip().startswith("Load history") and sum(c in "▁▂▃▄▅▆▇█" for c in left) >= 2
                                      for left in (row.split("│", 1)[0] for row in terminal.screen.display)),
                          "two native Windows CPU measurements in the CPU column")
            terminal.wait(lambda: any((left := row.split("│", 1)[0]).strip().startswith("CPU busy") and "%" in left
                                      for row in terminal.screen.display), "CPU utilization displays a measured percentage")
            terminal.wait(lambda: "Windows Power API" in terminal.visible or "Current clock unavailable" in terminal.visible
                          or "Sampler unavailable" in terminal.visible, "settled CPU clock source")
            terminal.wait(lambda: ("GPU clock" in terminal.visible and "clocks pending" not in terminal.visible)
                          or "no readings" in terminal.visible or "Sampler unavailable" in terminal.visible, "settled GPU clock source")
            if args.screens:
                capture(terminal, args.screens / "control-center-hardware.png")
            terminal.type("c")
            terminal.see("Context composition")
            terminal.see("Evidence admission")
            terminal.type("m")
            terminal.see("Mnemopi · current project")
            terminal.type("6")
            terminal.see("Panel diagnostics")
            health = next(line.strip() for line in terminal.visible.splitlines() if "Synchronous sample" in line)
            terminal.type(" ")
            terminal.see("PAUSED")
            terminal.type("?")
            terminal.see("Keyboard")
            terminal.pty.setwinsize(16, 28)
            terminal.screen.resize(16, 28)
            terminal.type("v")
            terminal.see("快捷键")
            terminal.wait(lambda: "Esc 关闭" in terminal.screen.display[-1], "Chinese narrow exit hint stays on the last line")
            if args.screens:
                capture(terminal, args.screens / "control-center-narrow-zh-CN.png")
            terminal.type("v")
            terminal.wait(lambda: "Esc close" in terminal.screen.display[-1], "exit hint stays at the bottom in 28 columns")
            terminal.type("4")
            terminal.wait(lambda: "Session jobs · /jobs" in terminal.visible and "Project queue" in terminal.visible
                          and "│" not in terminal.visible, "narrow Work stacks jobs and queue")
            terminal.type("\x1b[6~")
            terminal.wait(lambda: "Session jobs · /jobs" not in terminal.visible
                          and "Esc close" in terminal.screen.display[-1], "page scroll keeps the footer visible")
            terminal.type("\x1b[H")
            terminal.see("Session jobs · /jobs")
            if args.screens:
                capture(terminal, args.screens / "control-center-narrow.png")
            terminal.type("?")
            terminal.see("Keyboard")
            terminal.type("\x1b")
            terminal.wait(lambda: not terminal.screen.alternate, "Esc exits directly from narrow Help")
            terminal.pty.setwinsize(34, 120)
            terminal.screen.resize(34, 120)
            terminal.type("!")
            terminal.see("unsent draft!")
            terminal.type("\x7f" * len("unsent draft!"))
            terminal.wait(lambda: "unsent draft!" not in terminal.visible, "clear the draft using ordinary editing keys")
            terminal.type("/ru-test-confirm")
            terminal.see("/ru-test-confirm")
            terminal.type("\r")
            terminal.see("Release safety confirmation")
            terminal.type("\x1bx")
            terminal.wait(lambda: terminal.screen.alternate and "CONTROL CENTER" in terminal.visible,
                          "Alt+X opens even from a focused native confirmation")
            terminal.type("\x1bx")
            terminal.wait(lambda: not terminal.screen.alternate and "Release safety confirmation" in terminal.visible,
                          "Alt+X restores the native confirmation")
            terminal.type("\x1b[120;3u")
            terminal.wait(lambda: terminal.screen.alternate and "CONTROL CENTER" in terminal.visible,
                          "CSI-u Alt+X opens from the restored native confirmation")
            terminal.type("\x1b[120;3u")
            terminal.wait(lambda: not terminal.screen.alternate and "Release safety confirmation" in terminal.visible,
                          "CSI-u Alt+X restores the native confirmation")
            terminal.type("\x1b")
            answer = Path(str(receipt) + ".answer")
            terminal.wait(answer.is_file, "native confirmation settled")
            assert json.loads(answer.read_bytes()) is False
            terminal.type("/research progress\r")
            terminal.see("Project queue")
            terminal.type("q")
            terminal.wait(lambda: not terminal.screen.alternate and f"/jobs · RU {current}" in terminal.visible,
                          "q restores the main view after slash-command entry")
            terminal.type("/ru-test-snapshot\r")
            terminal.wait(lambda: receipt.read_text().count("\n") >= 2, "final fingerprint")
            snapshot, final = map(json.loads, receipt.read_text().splitlines())
            assert snapshot == final and final["turns"] == final["requests"] == 0, (snapshot, final)
            assert not OfflineModel.hits and not control_requests, (control_requests, OfflineModel.hits)
            for field in ("prompt", "requests", "turns"):
                assert control_fingerprint[field] == snapshot[field], field
            # Keep the exact order in the same-session comparison, where a change can harm the cache.
            assert sorted(control_fingerprint["tools"]) == sorted(snapshot["tools"]), (
                list(set(map(tuple, control_fingerprint["tools"])) - set(map(tuple, snapshot["tools"]))),
                list(set(map(tuple, snapshot["tools"])) - set(map(tuple, control_fingerprint["tools"]))))
            assert fingerprint(private) == before
            assert json.loads(preference.read_bytes()) == {"locale": "en"}
            print(health)
            print(f"ConPTY Alt+X to first fullscreen Overview={open_ms:.1f} ms, close after source reads={close_ms:.1f} ms")
            print("PASS: fullscreen Alt+X, arrows, Work, timeline drilldown, evidence pages, hardware, native confirmation, and draft editing.")
            print("PASS: no provider requests or turns from UI; prompt, journal, tool fingerprints and profile files match.")
            terminal.type("/ru-test-foreign-wave\r")
            rejected = receipt.with_suffix(".jsonl.foreign-wave")
            terminal.wait(rejected.is_file, "cross-checkout dispatch decision")
            assert json.loads(rejected.read_bytes()) == {"state": "refused"}
            assert not (nested / "foreign.txt").exists()
            with closing(sqlite3.connect(nested / ".ru-tasks/state.sqlite")) as db:
                assert db.execute("SELECT state,started FROM tasks WHERE id='train'").fetchone() == ("queued", None)
                assert db.execute("SELECT count(*) FROM events WHERE name='spawned'").fetchone()[0] == 0
            assert not OfflineModel.hits
            terminal.type("/research run train\r")
            terminal.see("registered with OMP")
            terminal.wait(lambda: bool(OfflineModel.hits), "one native async-result wake to loopback", timeout=10)
            assert all(hit[-1] for hit in OfflineModel.hits), OfflineModel.hits
            terminal.see("Fixture acknowledged.", timeout=10)
            terminal.type("/ru-test-snapshot\r")
            terminal.wait(lambda: receipt.read_text().count("\n") >= 3, "wake turn fingerprint")
            woke = json.loads(receipt.read_text().splitlines()[-1])
            assert woke["turns"] == woke["requests"] == 1, woke
            terminal.type("/research work\r")
            terminal.see("bash  ·  completed")
            terminal.see("train  [succeeded]")
            terminal.type("8")
            terminal.see("▸ review-two")
            terminal.type("8")
            terminal.see("▸ train  [succeeded]")
            terminal.see("100%")
            assert len(OfflineModel.hits) == 1, OfflineModel.hits
            assert float((workspace / "fit.txt").read_text()) == 2.8125
            terminal.type("e")
            terminal.see("Native async result")
            terminal.type("4")
            terminal.see("Project queue")
            if args.screens:
                capture(terminal, args.screens / "control-center-training.png")
            print("PASS: owned native completion produced one deliberate loopback wake; no real provider requests.")
            terminal.type("q")
            terminal.wait(lambda: not terminal.screen.alternate and f"/jobs · RU {current}" in terminal.visible,
                          "return to the main view before quitting")
            terminal.type("/ru-test-identity\r")
            identity = Path(str(receipt) + ".identity")
            terminal.wait(identity.is_file, "capture the active native runtime identity")
            lead = json.loads(identity.read_bytes())
            lead.update(root=lead["session"], role="main", depth=0)
            peer = {"session": "todo-peer", "root": lead["root"], "native": "0-Calibrate", "parent": lead["native"],
                    "role": "research-collaborator", "depth": 1}
            nested = {"session": "todo-nested", "root": lead["root"], "native": "0.0-Challenge", "parent": peer["native"],
                      "role": "research-challenger", "depth": 2}

            def collaborate(actor, action, **data):
                return task_step("collaborate", request={"origin": actor, "action": action, "data": data})

            collaborate(lead, "join")
            owner = collaborate(peer, "join")["actor"]
            recipient = collaborate(nested, "join")["actor"]
            work = "缓存 Alpha-Raw\n\n" + "> Fix Δ under the independent negative control.\n" * 40 + "Exact tail 193 mm."
            collaborate(peer, "define", tasks=[{"id": "theory-phase", "title": "理论研究", "work": "Group the proof and counterexample.", "group": True},
                {"id": "theory-proof", "title": "Shared Δ check", "work": work, "parent": "theory-phase"}])
            assert collaborate(nested, "board", task="theory-proof")["tasks"][0]["work"] == work
            claim = collaborate(peer, "claim", task="theory-proof")
            message = collaborate(peer, "send", to=recipient, key="control-chat", task="theory-proof", topic="evidence_request",
                                  visibility="operator", text="反证：需保留 193 mm Δ control.")
            assert message["recipients"] == [recipient]
            assert collaborate(nested, "ack", messages=[message["message"]])["acked"] == [message["message"]]
            terminal.see("TODO · Current research plan")
            terminal.see("0-Calibrate")
            terminal.type('/todo append Theory "Check the control shelf"\r')
            terminal.see("Created @todo-task-")
            terminal.type("/todo focus theory-phase\r")
            terminal.see("Selected plan theory-phase")
            terminal.type("/todo expand\r")
            terminal.wait(lambda: sum("TODO · Current research plan" in row for row in terminal.screen.display) == 1
                          and any("Shared Δ check" in row and "0-Calibrate" in row for row in terminal.screen.display)
                          and "RU shared Todo" not in terminal.visible, "one native dock with the shared owner row")
            if args.screens:
                capture(terminal, args.screens / "control-center-shared-todo-native.png")
            terminal.type("/research communication\r")
            terminal.see("Project mailbox graph")
            terminal.wait(lambda: "0-Calibrate" in terminal.visible and "0.0-Challenge" in terminal.visible
                          and "193 mm Δ control" in terminal.visible
                          and "evidence request" in terminal.visible.casefold().replace("_", " "),
                          "conversation shows the route, topic, and excerpt")
            assert "message_read" not in terminal.visible
            if args.screens:
                capture(terminal, args.screens / "control-center-communication.png")
            terminal.type("q")
            terminal.wait(lambda: not terminal.screen.alternate, "return from communication detail")
            terminal.type("/todo private append Temporary private note\r")
            terminal.see("Private checklist updated.")
            terminal.type("/todo private rm Temporary private note\r")
            terminal.see("Private checklist updated.")
            task = collaborate(nested, "board", task="theory-proof")["tasks"][0]
            assert (task["owner"], task["fence"], task["state"]) == (owner, claim["fence"], "claimed")
            assert len(OfflineModel.hits) == 1, OfflineModel.hits
            print("PASS: one Todo dock, exact recorded ownership, and authorized peer conversation with separate acknowledgment.")
            terminal.type("/quit\r")
        finally:
            terminal.close()

        keybindings = agent / "keybindings.yml"
        keybindings.write_text("tui.editor.cursorLeft: [left, alt+x]\n", encoding="utf-8")
        empty = temp / "empty-project"
        empty.mkdir()
        no_lab = {k: v for k, v in env.items() if k != "OMP_RU_LAB_STATE"}
        collision = Terminal(command, empty, no_lab)
        try:
            collision.see("/research open", timeout=12)
            # Restart the same installed Center and profile after OMP recorded its startup verdict.
            collision.type("/todo focus auto\r")
            collision.see("Selected plan auto")
            collision.type("reserved draft")
            collision.see("reserved draft")
            collision.type("\x1bx!")
            collision.see("reserved draf!t")
            assert not collision.screen.alternate
            collision.type("\x1b[120;3u?")
            collision.see("reserved draf?!t")
            assert not collision.screen.alternate
            collision.type("\x1b[F\x15/research help\r")
            collision.see("Keyboard")
            collision.type("i")
            collision.wait(lambda: "Agent collaboration" in collision.visible and "Unobserved" in collision.visible,
                           "a fresh session has no recorded scientific operation")
            if args.screens:
                capture(collision, args.screens / "control-center-empty-activity.png")
            collision.type("h")
            collision.see("No project task ledger")
            collision.see("Optional · no Development Lab selected")
            assert not (empty / ".ru-tasks").exists() and not (empty / "research/lab.dev.sqlite").exists()
            collision.type("q")
            collision.wait(lambda: not collision.screen.alternate, "q closes the dashboard when Alt+X is reserved")
            collision.type("/ru-test-advisor-delivery\r")
            collision.see("Keep the matched control.")
            collision.type("/research team\r")
            collision.see("y opens delivered Advisor findings")
            collision.type("y")
            collision.see("Advisor delivery")
            collision.type("\r")
            collision.see("reviewer Offline Fixture")
            collision.see("保留配对对照 Δ。")
            if args.screens:
                collision.type("v")
                collision.see("审查员 Offline Fixture")
                capture(collision, args.screens / "control-center-advisor-fixture.png")
                collision.type("v")
                collision.see("reviewer Offline Fixture")
            collision.type("b")
            collision.see("y opens delivered Advisor findings")
            collision.type("q")
            collision.wait(lambda: not collision.screen.alternate, "return from Advisor detail")
            assert len(OfflineModel.hits) == 1, OfflineModel.hits
            collision.type("/quit\r")
        finally:
            collision.close()
        assert keybindings.read_text(encoding="utf-8") == "tui.editor.cursorLeft: [left, alt+x]\n"
        print("PASS: warm-start /todo interception, both remapped Alt+X encodings edit the draft, and /research help opens.")
        print("PASS: startup metadata stayed out of scientific activity. The current main branch exposed the delivered Advisor fixture without another request.")

        if previous is not None and tuple(map(int, previous.split("-", 1)[0].split("."))) >= (0, 2, 0):
            saved_preference = preference.read_bytes()
            assert release_step(manager, "rollback") == {"active": previous, "previous": current}
            assert release_step(manager, "status")["active"] == previous
            assert preference.read_bytes() == saved_preference
            assert model_catalog.read_bytes() == personal[0] and overrides.read_text(encoding="utf-8") == tui_settings
            assert release_step(manager, "install") == {"active": current, "previous": previous}
            persisted = Terminal(command, empty, no_lab)
            try:
                persisted.see("/research open", timeout=12)
                persisted.type("/research help\r")
                persisted.see("Keyboard")
                persisted.type("q/research language zh-CN\r")
                persisted.see("控制中心语言 简体中文")
                persisted.wait(lambda: json.loads(preference.read_bytes()) == {"locale": "zh-CN"}, "Chinese preference persisted")
                persisted.type("/quit\r")
            finally:
                persisted.close()
            assert release_step(manager, "rollback")["active"] == previous
            print(f"PASS: {previous} rollback preserved locale and user configuration, and reinstall read the preference.")
        if previous is not None and tuple(map(int, previous.split("-", 1)[0].split("."))) < (0, 2, 0):
            register(local_task("science-queued", "train", "science-queued.txt", ".01"),
                     local_task("science-complete", "train", "science-complete.txt", ".01"))
            task_step("approve", "science-queued", "science-complete")
            declaration = workspace / "discovery.json"
            declaration.write_text(json.dumps({"id": "rollback-probe", "question": "Can the old workflow bypass review?",
                "scope": "isolated upgrade and rollback", "hypotheses": [
                    {"id": "fenced", "mechanism": "ledger guard", "conditions": "old driver", "falsifier": "an old run starts"},
                    {"id": "bypass", "mechanism": "legacy admission", "conditions": "old driver", "falsifier": "legacy admission fails"}]}),
                encoding="utf-8")
            task_step("science-question", str(declaration))
            for target in ("science-queued", "science-complete"):
                declaration.write_text(json.dumps({"id": target, "question": "rollback-probe", "task": target,
                    "intervention": "run installed admission", "controls": {"positive": "candidate completes", "negative": "old driver blocked"},
                    "stop": "one attempt per condition", "outcomes": ["ran", "refused"],
                    "predictions": {"fenced": ["refused"], "bypass": ["ran"]},
                    "upper": {"seconds": 12, "quota": 0, "gpu_seconds": 0}}), encoding="utf-8")
                task_step("science-experiment", str(declaration))
            assert task_step("run", "--until", "science-complete")["targets"] == {"science-complete": "succeeded"}
            task_step("knowledge-enroll", "rollback-fixture", "--initialize")
            register(local_task("linked-complete", "train", "linked-complete.txt", ".01"))
            declaration.write_text(json.dumps({"id": "local-proof", "expected": 0, "category": "observation", "subject": "fit",
                "unit": "weight", "acquisition": "isolated-fixture", "path": "fit.txt", "lines": [1, 1],
                "sha256": hashlib.sha256((workspace / "fit.txt").read_bytes()).hexdigest()}), encoding="utf-8")
            task_step("evidence-publish", str(declaration))
            declaration.write_text(json.dumps({"id": "rollback-reference", "expected": 0, "kind": "evidence", "title": "Rollback witness",
                "statement": "Fixture regression agrees with the observed fit.", "conditions": "original comparison only",
                "falsifier": "measure a mismatched slope", "evidence": [["local-proof", 1]], "audience": ["rollback-fixture"]}), encoding="utf-8")
            task_step("knowledge-publish", str(declaration))
            declaration.write_text(json.dumps({"id": "rollback-reference", "version": 1, "local": "linked-proof", "expected": 0}), encoding="utf-8")
            task_step("knowledge-link", str(declaration))
            declaration.write_text(json.dumps({"task": "linked-complete", "evidence": [["linked-proof", 1]]}), encoding="utf-8")
            task_step("knowledge-bind", str(declaration))
            task_step("approve", "linked-complete")
            assert task_step("run", "--until", "linked-complete")["targets"] == {"linked-complete": "succeeded"}
            task_step("attest", "linked-complete", "acceptance", "fit.txt")
            restored = {"active": previous, "previous": current}
            rolled_back = release_step(manager, "rollback")
            assert rolled_back == restored
            assert release_step(manager, "status") == restored
            assert model_catalog.read_bytes() == personal[0] and overrides.read_text(encoding="utf-8") == tui_settings
            old_view = task_step("status")
            assert "harness" not in old_view and old_view["counts"]["succeeded"] == 4
            assert "IntegrityError" in task_step("run", "--until", "science-queued", expected=2)
            assert task_step("inspect", "science-queued")["state"] == "queued" and not (workspace / "science-queued.txt").exists()
            assert "IntegrityError" in task_step("attest", "science-complete", "acceptance", "source.txt", expected=2)
            register(local_task("linked-child", "env", "linked-child.txt", deps=[{"task": "linked-complete", "require": "execution"}]))
            task_step("approve", "linked-child")
            assert "IntegrityError" in task_step("run", "--until", "linked-child", expected=2)
            assert task_step("inspect", "linked-child")["state"] == "queued" and not (workspace / "linked-child.txt").exists()
            assert "IntegrityError" in task_step("attest", "linked-complete", "acceptance", "fit.txt", expected=2)
            with closing(sqlite3.connect(workspace / ".ru-tasks/state.sqlite")) as db:
                saved = db.execute("SELECT data FROM settings WHERE key='harness_operational_v1'").fetchone()
                assert json.loads(saved[0])["trials"] == harness_trials
                assert db.execute("SELECT 1 FROM gates WHERE task='science-complete'").fetchone() is None
            print(f"PASS: rollback to {previous} preserved personal configuration and fenced scientific and shared-knowledge dispatch and review.")


if __name__ == "__main__":
    main()
