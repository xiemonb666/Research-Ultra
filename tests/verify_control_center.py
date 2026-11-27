"""Exercise the delivered Control Center in a Windows ConPTY, with local-only model routes."""
import argparse
from contextlib import ExitStack, closing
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
from time import monotonic, time_ns

import pyte
from winpty import PtyProcess

from verify_carry import completion


SOURCE = Path(__file__).resolve().parents[1]


class Screen(pyte.Screen):
    def __init__(self, columns, lines):
        super().__init__(columns, lines)
        self.alternate = False

    def set_mode(self, *modes, **kwargs):
        if kwargs.get("private") and 1049 in modes:
            self.alternate = True
            self.erase_in_display(2)
            self.cursor_position()
        super().set_mode(*modes, **kwargs)

    def reset_mode(self, *modes, **kwargs):
        if kwargs.get("private") and 1049 in modes:
            self.alternate = False
            self.erase_in_display(2)
            self.cursor_position()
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
    font = ImageFont.truetype(str(Path(os.environ["WINDIR"]) / "Fonts" / "consola.ttf"), 15)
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
                draw.text((left, top + 1), cell.data, font=font, fill=fg)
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
    memory_label = "VRAM N/A" if mib is None else f"{mib:g} MiB VRAM"
    terminal.see(f"PID {pid} · {memory_label}")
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
        assert pid in devices[key]["compute_pids"], devices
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
        installed = release_step(manager, "install")
        assert installed == {"active": current, "previous": previous}
        assert (model_catalog.read_bytes(), overrides.read_bytes()) == personal

        plan = workspace / "workflow.json"
        plan.write_text(json.dumps({"schema": 1, "limits": {"cpu": 1, "ram_mib": 128}, "tasks": [{
            "id": "train", "kind": "linear-fit", "argv": [sys.executable, "-B", str(SOURCE / "tests/task_payload.py"), "train", "fit.txt", ".18"],
            "resources": {"cpu": 1, "ram_mib": 64}, "artifacts": ["fit.txt"], "timeout": 12,
        }]}), encoding="utf-8")
        for options in (("submit", str(plan)), ("approve", "train")):
            subprocess.run([*manager, "tasks", *options], cwd=workspace, env=env, capture_output=True, check=True, timeout=6)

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
            terminal.see("Alt+X open", timeout=16)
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
            terminal.wait(lambda: terminal.screen.alternate and "CONTROL CENTER" in terminal.visible, "fullscreen Control Center")
            assert "unsent draft" not in terminal.visible
            terminal.see("Context budget")
            open_ms = (monotonic() - opening) * 1000
            terminal.type("\x1b[120;3:2u\x1b[D")
            terminal.see("CPU · host")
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
            terminal.see("Dev contrast · sol")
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
            terminal.see("Background jobs · /jobs")
            terminal.wait(lambda: any("Background jobs · /jobs" in line and "│" in line and "Project queue" in line
                                      for line in terminal.screen.display), "Work shows jobs and project queue side by side")
            terminal.see("train  [queued]")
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
            terminal.wait(lambda: "Esc close" in terminal.screen.display[-1], "exit hint stays at the bottom in 28 columns")
            terminal.type("4")
            terminal.wait(lambda: "Background jobs · /jobs" in terminal.visible and "Project queue" in terminal.visible
                          and "│" not in terminal.visible, "narrow Work stacks jobs and queue")
            terminal.type("\x1b[6~")
            terminal.wait(lambda: "Background jobs · /jobs" not in terminal.visible
                          and "Esc close" in terminal.screen.display[-1], "page scroll keeps the footer visible")
            terminal.type("\x1b[H")
            terminal.see("Background jobs · /jobs")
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
            terminal.type("\x15/ru-test-confirm\r")
            terminal.see("Release safety confirmation")
            terminal.type("\x1bx")
            terminal.wait(lambda: terminal.screen.alternate and "CONTROL CENTER" in terminal.visible,
                          "Alt+X opens even from a focused native confirmation")
            terminal.type("\x1bx")
            terminal.wait(lambda: not terminal.screen.alternate and "Release safety confirmation" in terminal.visible,
                          "Alt+X restores the native confirmation")
            terminal.type("\x1b")
            answer = Path(str(receipt) + ".answer")
            terminal.wait(answer.is_file, "native confirmation settled")
            assert json.loads(answer.read_bytes()) is False
            terminal.type("/research work\r")
            terminal.see("Project queue")
            terminal.type("q")
            terminal.wait(lambda: not terminal.screen.alternate and f"/jobs · RU {current}" in terminal.visible,
                          "q restores the main view after slash-command entry")
            terminal.type("/ru-test-snapshot\r")
            terminal.wait(lambda: receipt.read_text().count("\n") >= 2, "final fingerprint")
            snapshot, final = map(json.loads, receipt.read_text().splitlines())
            assert snapshot == final and final["turns"] == final["requests"] == 0, (snapshot, final)
            assert not OfflineModel.hits and not control_requests, (control_requests, OfflineModel.hits)
            for field in ("prompt", "tools", "requests", "turns"):
                assert control_fingerprint[field] == snapshot[field], field
            assert fingerprint(private) == before
            print(health)
            print(f"ConPTY fullscreen open={open_ms:.1f} ms, Alt+X close after source reads={close_ms:.1f} ms")
            print("PASS: fullscreen Alt+X, arrows, Work, timeline drilldown, evidence pages, hardware, native confirmation, and draft editing.")
            print("PASS: no provider requests or turns from UI; prompt, journal, tool fingerprints and profile files match.")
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
            terminal.type("/quit\r")
        finally:
            terminal.close()

        keybindings = agent / "keybindings.yml"
        keybindings.write_text("tui.editor.cursorLeft: [left, alt+x]\n", encoding="utf-8")
        collision = Terminal(command, workspace, env)
        try:
            collision.see("/research open", timeout=12)
            collision.type("reserved draft")
            collision.see("reserved draft")
            collision.type("\x1bx!")
            collision.see("reserved draf!t")
            assert not collision.screen.alternate
            collision.type("\x1b[F\x15/research help\r")
            collision.see("Keyboard")
            collision.type("q")
            collision.wait(lambda: not collision.screen.alternate, "q closes the dashboard when Alt+X is reserved")
            collision.type("/quit\r")
        finally:
            collision.close()
        assert keybindings.read_text(encoding="utf-8") == "tui.editor.cursorLeft: [left, alt+x]\n"
        print("PASS: OMP's remapped Alt+X still edits the draft, and /research help opens the fullscreen dashboard.")

        if previous is not None:
            restored = {"active": previous, "previous": current}
            rolled_back = release_step(manager, "rollback")
            assert rolled_back == restored
            assert release_step(manager, "status") == restored
            assert model_catalog.read_bytes() == personal[0] and overrides.read_text(encoding="utf-8") == tui_settings
            print(f"PASS: rollback to {previous} verified the restored snapshot and preserved personal configuration.")


if __name__ == "__main__":
    main()
