"""Exercise the workstation queue and training telemetry in native OMP terminals."""

import argparse
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack
from datetime import UTC, datetime
import json
from math import ceil
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import time

from verify_control_center import SOURCE, Terminal, capture


STEPS = 20
P95_BOUND_MS = 3_000


def first_visible(terminal, expected, label):
    observed = None

    def match():
        nonlocal observed
        if not terminal.screen.alternate:
            return False
        screen = terminal.visible.splitlines()
        lines = {}
        for field, text in expected.items():
            line = next((line.strip() for line in screen if text in line), None)
            if line is None:
                return False
            lines[field] = line
        observed = {"monotonic_ns": time.monotonic_ns(), "utc_ns": time.time_ns(), "lines": lines}
        return True

    terminal.wait(match, label, timeout=7)
    return observed


def training_latency(root, register, open_terminal, call, screens):
    project, observer = root / "Training", root / "Observer"
    project.mkdir()
    observer.mkdir()
    control = project / "training-control"
    control.mkdir()
    task, artifact = "optimizer-probe", "optimizer-probe.out"
    register(project, [{"id": task, "kind": "training", "telemetry": "training",
                        "argv": [sys.executable, "-B", str(SOURCE / "tests/task_payload.py"),
                                 "training", artifact, str(STEPS), str(control)],
                        "timeout": 150, "resources": {"cpu": 1, "ram_mib": 48}, "artifacts": [artifact]}], 1)
    work, queue = open_terminal(project), open_terminal(observer)
    for terminal in (work, queue):
        terminal.see("Alt+X open", timeout=16)
    work.type(f"/research run {task}\r")
    work.see("registered with OMP")
    work.type("/research work\r")
    queue.type("/research queue\r")
    queue.see(f"{project.name} / {task}")
    queue.type("\r")
    for terminal in (work, queue):
        terminal.see("Awaiting first telemetry event")

    wave, = call(project, "tasks", "queue")["waves"]
    queued, = wave["data"]["tasks"]
    attempt = call(project, "tasks", "inspect", task)
    assert Path(wave["project"]) == project and wave["state"] == "running" and wave["data"]["targets"] == [task], wave
    assert queued["id"] == task and attempt["approved"] and attempt["started"] is not None, attempt
    for row in (queued, attempt):
        assert (row["state"], row["started"], row["telemetry_source"]) == ("running", attempt["started"], "training"), row
        assert (row["telemetry"] or {}).get("last_event") is None, row
        assert not row["allocation"]["gpus"], row
    started_utc = datetime.fromtimestamp(int(attempt["started"] * 1000) / 1000, UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")
    attempt_text = f"Attempt started {started_utc}"
    views = {
        "queue": (queue, {"wave": f"Queue ID {wave['id']}", "task": f"{task} · running", "attempt": attempt_text}),
        "work": (work, {"task": f"{task}  [running]", "attempt": attempt_text}),
    }
    for terminal, identity in views.values():
        first_visible(terminal, identity, f"running {task} attempt {started_utc}")

    samples = []
    with ThreadPoolExecutor(max_workers=2) as observers:
        for step in range(1, STEPS + 1):
            # Stagger releases across the one-second panel refresh interval.
            time.sleep(.1 * (step * 7 % 10))
            loss = step**2
            expected = {
                "progress": {"done": step, "total": STEPS, "unit": "optimizer steps"}, "split": "train",
                "metrics": {"loss": {"value": loss, "unit": "squared error"},
                            "learning_rate": {"value": .25, "unit": "ratio"}},
            }
            display = {"progress": f"{100 * step // STEPS}% {step}/{STEPS} optimizer steps",
                       "loss": f"train/loss {loss} squared error", "learning_rate": "train/learning_rate 0.25 ratio"}
            pending = {name: observers.submit(first_visible, terminal, {**identity, **display},
                                              f"{name} optimizer step {step}/{STEPS} with metrics")
                       for name, (terminal, identity) in views.items()}
            (control / str(step)).touch()
            seen = {name: future.result() for name, future in pending.items()}
            samples.append({"step": step, "expected": expected, "first_visible": seen})

    if screens:
        capture(queue, screens / "training-latency-queue.png")
        capture(work, screens / "training-latency-work.png")
    (control / "finish").touch()
    queue.see(f"Queue ID {wave['id']} · priority 0 · finished")
    final = call(project, "tasks", "inspect", task)
    assert (final["state"], final["started"], final["exit_code"]) == ("succeeded", attempt["started"], 0), final
    assert float((project / artifact).read_text(encoding="ascii")) == STEPS * (STEPS + 1) / 4

    emitted = [json.loads(line) for line in (control / "emissions.jsonl").read_text(encoding="ascii").splitlines()]
    assert len(emitted) == STEPS == len(samples), (len(emitted), len(samples))
    event_file = project / ".ru-tasks" / "runs" / task / "events.jsonl"
    events = [json.loads(line) for line in event_file.read_text(encoding="ascii").splitlines()]
    assert events == [{"v": 1, "rank": 0, "phase": "training", **sample["expected"]} for sample in samples], events
    previous_visible = 0
    for sample, emission in zip(samples, emitted, strict=True):
        step = sample["step"]
        assert (emission["task"], emission["step"], Path(emission["event_file"])) == (task, step, event_file), emission
        assert emission["pid"] == emitted[0]["pid"], emission
        emitted_ns = emission["monotonic_ns"]
        times = {name: hit["monotonic_ns"] for name, hit in sample["first_visible"].items()}
        assert previous_visible < emitted_ns <= min(times.values()), (sample, emission)
        previous_visible = max(times.values())
        sample["emission"] = {key: emission[key] for key in ("monotonic_ns", "utc_ns")}
        sample["latency_ms"] = {name: (at - emitted_ns) / 1e6 for name, at in times.items()}
        sample["latency_ms"]["both"] = (previous_visible - emitted_ns) / 1e6

    rank = ceil(.95 * len(samples))
    p95 = {view: sorted(sample["latency_ms"][view] for sample in samples)[rank - 1] for view in (*views, "both")}
    report = {
        "attempt": {"project": str(project), "task": task, "started_epoch_s": attempt["started"], "started_utc": started_utc,
                    "wave": wave["id"], "native_job": wave["native_job"], "pid": emitted[0]["pid"], "event_file": str(event_file)},
        "terminals": {name: terminal.pty.pid for name, (terminal, _) in views.items()},
        "clock": "Latency uses Windows monotonic nanoseconds from just before recorder append to the first matching ConPTY screen. UTC is Unix epoch nanoseconds.",
        "emitted_count": len(emitted), "p95_nearest_rank": rank, "p95_ms": p95, "bound_ms": P95_BOUND_MS, "samples": samples,
    }
    if screens:
        (screens / "training-latency.json").write_text(json.dumps(report, indent=2) + "\n", encoding="utf-8")
    print("RU_TRAINING_LATENCY", json.dumps(report), flush=True)
    assert p95["both"] <= P95_BOUND_MS, f"both views p95 {p95['both']:.1f} ms exceeds {P95_BOUND_MS} ms"
    print(f"PASS: {len(emitted)} optimizer callbacks reached both native views at p95 {p95['both']:.1f} ms.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--screens", type=Path)
    parser.add_argument("--training-latency", action="store_true", help="run only the 20-sample Queue and Work latency gate")
    args = parser.parse_args()
    if args.screens:
        args.screens.mkdir(parents=True, exist_ok=True)
    native = Path.home() / ".bun/bin/omp.exe"
    with tempfile.TemporaryDirectory(prefix="ru-workstation-") as temp, ExitStack() as cleanup:
        root = Path(temp).resolve()
        profile = root / "profile"
        (profile / "omp/agent").mkdir(parents=True)
        (profile / "overrides.yml").write_text("startup:\n  quiet: true\n  setupWizard: false\n  checkUpdate: false\nadvisor:\n  enabled: false\n", encoding="utf-8")
        (profile / "omp/agent/models.yml").write_text(json.dumps({"providers": {"pixel": {
            "baseUrl": "http://127.0.0.1:1/v1", "api": "openai-responses", "apiKey": "PIXEL_API_KEY", "auth": "apiKey",
            "models": [{"id": "gpt-6.2-sol", "contextWindow": 1050000, "maxTokens": 2048, "reasoning": True}]}}}), encoding="utf-8")
        home = root / "home"
        home.mkdir()
        env = {**os.environ, "HOME": str(home), "USERPROFILE": str(home), "OMP_DAEMON_DIR": str(root / "broker"),
               "PATH": str(native.parent) + os.pathsep + os.environ["PATH"], "PI_CODING_AGENT_DIR": str(profile / "omp/agent"),
               "PIXEL_API_KEY": "local-fixture-only", "PYTHONIOENCODING": "utf-8", "CI": "1", "OMP_DAEMON_IDLE_GRACE_MS": "0"}
        manager = [sys.executable, "-B", str(SOURCE / "research_ultra.py"), "--root", str(profile)]

        def call(cwd, *argv):
            result = subprocess.run([*manager, *argv], cwd=cwd, env=env, encoding="utf-8", capture_output=True, timeout=12)
            assert result.returncode == 0, result.stdout + result.stderr
            return json.loads(result.stdout)

        call(root, "install")
        if args.training_latency:
            (profile / "omp/agent/research-ultra-ui.json").write_text('{"locale":"en"}', encoding="ascii")
        threads = os.process_cpu_count() or 1
        command = [*manager, "launch", "--no-project-tools", "--no-observatory", "--", "--no-session", "--no-title", "--no-rules",
                   "--no-context-files", "--no-skills", "--no-lsp", "--model", "pixel/gpt-6.2-sol"]

        def register(project, tasks, cpu):
            plan = project / "plan.json"
            plan.write_text(json.dumps({"schema": 1, "limits": {"cpu": cpu, "ram_mib": 128}, "tasks": tasks}), encoding="utf-8")
            call(project, "tasks", "submit", str(plan))
            call(project, "tasks", "approve", *(task["id"] for task in tasks))

        def open_terminal(project):
            terminal = Terminal(command, project, env)
            cleanup.callback(terminal.close)
            return terminal

        if args.training_latency:
            training_latency(root, register, open_terminal, call, args.screens)
            return

        projects = [root / "Training", root / "Evaluation"]
        for project in projects:
            project.mkdir()
            inventory = ["train-probe", "train-followup"] if project == projects[0] else ["normal-eval", "high-value"]
            tasks = [{"id": task, "kind": "training" if project == projects[0] else "evaluation",
                      "priority": 1 if task == "train-probe" else 0,
                      "argv": [sys.executable, "-B", str(SOURCE / "tests/task_payload.py"),
                               "barrier", f"{task}.out"], "timeout": 25,
                      "resources": {"cpu": threads, "ram_mib": 48}, "artifacts": [f"{task}.out"]} for task in inventory]
            register(project, tasks, threads)
        lead, peer = (open_terminal(project) for project in projects)
        lead.see("Alt+X 打开", timeout=16)
        peer.see("Alt+X 打开", timeout=16)
        lead.type("/research run --priority 0 train-probe train-followup\r")
        lead.see("已登记到 OMP")
        lead.type("/research queue\r")
        lead.see("3/8 records")
        lead.type("q")
        lead.wait(lambda: not lead.screen.alternate, "return from the running wave's queue")
        peer.type("/research run normal-eval\r")
        peer.see("已登记到 OMP")
        peer.type("/research run --priority 90 high-value\r")
        peer.see("已登记到 OMP")
        peer.type("/research queue\r")
        peer.see("本机调度队列")
        peer.see("#1 · Evaluation / high-value")
        peer.see("#2 · 待派发 train-followup")
        peer.see("#3 · Evaluation / normal-eval")
        peer.see("Training / train-probe")
        peer.see("3/8 records")
        peer.type("jj{")
        peer.see("#1 · Evaluation / normal-eval")
        peer.see("#2 · Evaluation / high-value")
        peer.see("#3 · 待派发 train-followup")
        peer.type("}")
        peer.see("#1 · Evaluation / high-value")
        peer.see("#2 · 待派发 train-followup")
        peer.see("#3 · Evaluation / normal-eval")
        if args.screens:
            capture(peer, args.screens / "workstation-queue.png")
        peer.type("kkr\r")
        peer.see("throughput")
        peer.see("4.5 records/s")
        if args.screens:
            capture(peer, args.screens / "workstation-progress.png")
        lead.type("/research harness\r")
        lead.see("正常待命")
        lead.see("未选择开发 Lab，日常科研可正常运行")
        if args.screens:
            capture(lead, args.screens / "workstation-harness.png")
        for project in projects:
            (project / "release").touch()
        peer.type("b")
        peer.wait(lambda: "#1 · Evaluation / high-value" not in peer.visible and
                  (projects[1] / "normal-eval.out").is_file(), "both queued payloads finished")
        status = call(projects[1], "tasks", "status")
        rows = {row["id"]: row for row in status["tasks"]}
        training = {row["id"]: row for row in call(projects[0], "tasks", "status")["tasks"]}
        assert training["train-probe"]["stopped"] <= rows["high-value"]["started"]
        assert rows["high-value"]["stopped"] <= training["train-followup"]["started"]
        assert training["train-followup"]["stopped"] <= rows["normal-eval"]["started"]
        print("PASS: native terminals rendered the pending rank of a running wave and dispatched train-probe → high-value → train-followup → normal-eval.")


if __name__ == "__main__":
    main()
