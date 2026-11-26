"""Exercise the delivered Control Center in a Windows ConPTY, with local-only model routes."""
import argparse
from contextlib import ExitStack
import hashlib
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
import json
import os
from pathlib import Path
from queue import Empty, Queue
import subprocess
import sys
import tempfile
from threading import Thread
from time import monotonic

import pyte
from winpty import PtyProcess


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
                          payload.get("model"), payload.get("max_output_tokens"), monotonic()))
        self.send_error(503)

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
            draw.text((left, top + 1), cell.data, font=font, fill=fg)
    image.save(path)


def fingerprint(profile):
    files = ("state.json", "overrides.yml", "omp/agent/config.yml", "omp/agent/models.yml", "omp/agent/WATCHDOG.yml")
    return {name: hashlib.sha256((profile / name).read_bytes()).hexdigest() for name in files if (profile / name).is_file()}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--native", type=Path, default=Path.home() / ".bun/bin/omp.exe")
    parser.add_argument("--screens", type=Path)
    args = parser.parse_args()
    prod = Path.home() / ".research-ultra"
    prod_before = fingerprint(prod)
    keep = {"PATH", "PATHEXT", "SYSTEMROOT", "WINDIR", "SYSTEMDRIVE", "COMSPEC", "TEMP", "TMP", "TMPDIR",
            "HOME", "USERPROFILE", "APPDATA", "LOCALAPPDATA", "LANG", "LC_ALL", "HOMEDRIVE", "HOMEPATH", "PROGRAMFILES"}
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
        workspace.mkdir()
        receipt = temp / "probe.jsonl"
        env["OMP_RU_TEST_RECEIPT"] = str(receipt)
        manager = [sys.executable, "-B", str(SOURCE / "research_ultra.py"), "--root", str(private)]
        installed = subprocess.run([*manager, "install"], cwd=workspace, env=env, text=True, capture_output=True, check=True, timeout=12)
        assert json.loads(installed.stdout)["active"] == "0.1.15"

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
        agent = private / "omp/agent"
        models = {
            "providers": {"pixel": {"baseUrl": f"http://127.0.0.1:{server.server_port}/v1", "api": "openai-responses",
                "apiKey": "PIXEL_API_KEY", "auth": "apiKey", "models": [
                    {"id": f"gpt-6.2-{role}", "contextWindow": 1050000, "maxTokens": 2048, "reasoning": True,
                     "thinking": {"mode": "effort", "efforts": ["low", "medium", "high", "xhigh", "max"], "defaultLevel": "max"}}
                    for role in ("sol", "astra")]}},
        }
        (agent / "models.yml").write_text(json.dumps(models), encoding="utf-8")
        (private / "overrides.yml").write_text("startup:\n  quiet: true\n  setupWizard: false\n  checkUpdate: false\n", encoding="utf-8")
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
            control.drain(2)
            control.type("\x15/quit\r")
        finally:
            control.close()
        control_requests = [row[:-1] for row in OfflineModel.hits]
        OfflineModel.hits.clear()
        receipt.unlink()

        terminal = Terminal(command, workspace, env)
        try:
            terminal.see("local research control center", timeout=16)
            if args.screens:
                args.screens.mkdir(parents=True, exist_ok=True)
                capture(terminal, args.screens / "control-center-startup.png")
            terminal.type("/ru-test-snapshot\r")
            terminal.wait(lambda: receipt.is_file() and receipt.read_text().count("\n") >= 1, "baseline fingerprint")
            baseline_requests = [row[:-1] for row in OfflineModel.hits]
            terminal.type("unsent draft")
            opening = monotonic()
            terminal.type("\x1bx")
            terminal.see("CONTROL CENTER")
            terminal.see("Context budget")
            open_ms = (monotonic() - opening) * 1000
            if args.screens:
                capture(terminal, args.screens / "control-center-overview.png")
            terminal.type("3")
            terminal.see("Historical cache")
            terminal.see("TTFT p50/p95")
            if args.screens:
                capture(terminal, args.screens / "control-center-usage.png")
            terminal.type("5")
            terminal.see("Harness²")
            terminal.type("4")
            terminal.see("Host resources")
            terminal.type("2")
            terminal.see("Advisor  /  runtime")
            terminal.type("6")
            terminal.see("Panel diagnostics")
            terminal.wait(lambda: "Synchronous sample" in terminal.visible, "sample timing")
            health = next(line.strip() for line in terminal.visible.splitlines() if "Synchronous sample" in line)
            last_clock = next(line for line in terminal.visible.splitlines() if "HEALTH" in line and "LOCAL" in line)
            terminal.wait(lambda: any("HEALTH" in line and "LOCAL" in line and line != last_clock for line in terminal.visible.splitlines()), "live clock")
            terminal.type(" ")
            terminal.see("PAUSED")
            terminal.type("?")
            terminal.see("Keyboard")
            terminal.screen.resize(18, 66)
            terminal.pty.setwinsize(18, 66)
            terminal.see("1–6  Open a tab")
            terminal.type("\x1b")
            terminal.wait(lambda: "Keyboard" not in terminal.visible and "CONTROL CENTER" in terminal.visible, "help closed")
            terminal.type("\x1b")
            terminal.see("unsent draft")
            terminal.wait(lambda: "CONTROL CENTER" not in terminal.visible, "overlay closed")
            terminal.type("!")
            terminal.see("unsent draft!")
            terminal.type("\x15")
            terminal.type("/research\r")
            terminal.see("CONTROL CENTER")
            terminal.type("q")
            terminal.wait(lambda: "CONTROL CENTER" not in terminal.visible, "slash overlay closed")
            terminal.type("/ru-test-snapshot\r")
            terminal.wait(lambda: receipt.read_text().count("\n") >= 2, "final fingerprint")
            snapshot, final = map(json.loads, receipt.read_text().splitlines())
            assert snapshot == final and final["turns"] == final["requests"] == 0, (snapshot, final)
            new_requests = [row[:-1] for row in OfflineModel.hits[len(baseline_requests):]]
            assert not OfflineModel.hits and not control_requests, {
                "disabled": control_requests, "before_panel": baseline_requests, "after_baseline": new_requests,
            }
            for field in ("prompt", "tools", "requests", "turns"):
                assert control_fingerprint[field] == snapshot[field], field
            assert fingerprint(private) == before
            print(health)
            print(f"Alt+X to visible Overview in ConPTY: {open_ms:.1f} ms")
            print("PASS: native ConPTY startup, Alt+X, /research, all six tabs, refresh, pause, resize, help, and draft restoration.")
            print("PASS: zero provider requests and turns; prompt, branch, tool fingerprints and profile files match.")
            terminal.type("/quit\r")
        finally:
            terminal.close()
        assert fingerprint(prod) == prod_before


if __name__ == "__main__":
    main()
