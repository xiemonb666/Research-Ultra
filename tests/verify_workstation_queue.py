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
    queue.see(f"[running] {task} · CPU · {project.name}")
    queue.type("\r")
    queue.see("Back to batch")
    for terminal in (work, queue):
        terminal.see("Awaiting first telemetry event")

    wave, = call(project, "tasks", "queue")["waves"]
    queued, = wave["data"]["tasks"]
    attempt = call(project, "tasks", "inspect", task)
    assert Path(wave["project"]) == project and wave["state"] == "running" and wave["data"]["targets"] == [task], wave
    assert queued["id"] == task and attempt["approved"] and attempt["started"] is not None, attempt
    assert queued["admission"]["phase"] == "running", queued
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

    queue.type(" ")
    paused = first_visible(queue, {"pause": "PAUSED", "progress": "Awaiting first telemetry event"}, "paused training task")
    queue.type("b")
    queue.see("Enter exact task")
    queue.type("\r")
    reopened = first_visible(queue, {"pause": "PAUSED", "progress": "Awaiting first telemetry event", "back": "Back to batch"}, "paused attempt after reopening")
    assert paused["lines"]["progress"] == reopened["lines"]["progress"], reopened
    queue.type(" ")
    queue.wait(lambda: "PAUSED" not in queue.visible, "resume live queue samples")

    samples = []
    with ThreadPoolExecutor(max_workers=2) as observers:
        for step in range(1, STEPS + 1):
            # Stagger releases across the one-second panel refresh interval.
            time.sleep(.1 * (step * 7 % 10))
            loss = step**2
            top1 = step / STEPS
            progress = {"done": step, "total": STEPS, "unit": "optimizer steps"}
            expected = [
                {"progress": progress, "phase": "training", "split": "train", "metrics": {
                    "loss": {"value": loss, "unit": "squared error"}, "learning_rate": {"value": .25, "unit": "ratio"}}},
                {"progress": progress, "phase": "validation", "split": "validation", "metrics": {"top1": {"value": top1, "unit": "ratio"}}},
            ]
            display = {"progress": f"{100 * step // STEPS}% {step}/{STEPS} optimizer steps", "loss": f"train/loss {loss} squared error",
                       "learning_rate": "train/learning_rate 0.25 ratio", "top1": f"validation/top1 {top1:g} ratio",
                       "window": "window", "range": "min/max"}
            if step == STEPS:
                first = step - 15
                display.update(loss_range=f"{first**2} / {loss} squared error", top1_range=f"{first / STEPS:g} / {top1:g} ratio")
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
    assert events == [{"v": 1, "rank": 0, **frame} for sample in samples for frame in sample["expected"]], events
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


def mixed_task_projection(root, manager, env, register, open_terminal, call, screens):
    project = root / "task-states"
    project.mkdir()
    lead, follow, review, drop = targets = ("lead", "next", "verify", "drop")
    tasks = [{"id": task, "argv": [sys.executable, "-B", str(SOURCE / "tests/task_payload.py"),
                                  "barrier" if index == 0 else "env", f"{task}.out"],
              "timeout": 28 if index == 0 else 12, "resources": {"cpu": 1, "ram_mib": 48}, "artifacts": [f"{task}.out"],
              **({"deps": [{"task": lead, "require": "acceptance"}]} if index == 2 else {})}
             for index, task in enumerate(targets)]
    register(project, tasks, 2)
    terminal = open_terminal(project)
    terminal.see("Alt+X open", timeout=16)
    terminal.pty.setwinsize(34, 76)
    terminal.screen.resize(34, 76)
    until = [arg for target in targets for arg in ("--until", target)]
    with subprocess.Popen([*manager, "tasks", "run", "--policy", "serial", *until], env=env, cwd=project,
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE, encoding="utf-8") as worker:
        try:
            terminal.type("/research queue\r")
            expected = {"running": f"[running] {lead} · CPU", "ready": f"[ready] {follow} · CPU",
                        "blocked": f"[blocked] {review} · CPU", "cause": f"acceptance: {lead} is running"}
            first_visible(terminal, expected, "running, ready, and dependency-blocked rows in one batch")
            wave, = call(project, "tasks", "queue")["waves"]
            rows = {row["id"]: row for row in wave["data"]["tasks"]}
            assert rows[lead]["admission"]["phase"] == "running" and rows[lead]["started"] is not None, rows
            assert rows[follow]["admission"]["phase"] == "ready" and rows[follow]["started"] is None, rows
            assert rows[drop]["admission"]["phase"] == "ready" and wave["data"]["next_task"] == follow, rows
            assert rows[review]["admission"]["reason"]["task"] == lead, rows
            if screens:
                capture(terminal, screens / "workstation-task-states.png")
            terminal.type(f"/task:{review}\r")
            first_visible(terminal, {"filtered": expected["blocked"], "cause": expected["cause"]}, "filter the exact blocked task")
            terminal.wait(lambda: expected["running"] not in terminal.visible, "filter excludes other tasks in the batch")
            terminal.type("\r")
            terminal.see(f"Queue ID {wave['id']}")
            terminal.see(f"Related task · {lead} [acceptance]")
            terminal.type("bb")
            first_visible(terminal, {"filtered": expected["blocked"], "filter": f"task:{review}"}, "return to the exact filtered row")

            terminal.type("/" + "\x7f" * len(f"task:{review}") + f"task:{drop}\r")
            terminal.see(f"[ready] {drop} · CPU")
            terminal.type("p")
            terminal.see("New priority")
            terminal.wait(lambda: any(drop in line and "New priority" in line for line in terminal.visible.splitlines()),
                          "the task priority prompt identifies the selected non-head task")
            terminal.type("23\r")
            terminal.see("priority 0 → 23")
            prioritized, = call(project, "tasks", "queue")["waves"]
            pending = {row["id"]: row for row in prioritized["data"]["tasks"]}
            assert pending[drop]["priority"] == 23 and pending[follow]["priority"] == rows[follow]["priority"], pending
            assert prioritized["priority"] == wave["priority"], prioritized
            terminal.type("x")
            terminal.see("Task definition")
            terminal.wait(lambda: any(drop in line and "Withdraw" in line for line in terminal.visible.splitlines()),
                          "the task withdrawal prompt identifies the selected pending task")
            terminal.type("\r")
            terminal.see(f"Withdrawn {drop}")
            terminal.see(f"[withdrawn] {drop} · CPU")

            controlled, = call(project, "tasks", "queue")["waves"]
            pending = {row["id"]: row for row in controlled["data"]["tasks"]}
            assert controlled["id"] == wave["id"] and controlled["state"] == "running", controlled
            assert controlled["data"]["allocations"] == wave["data"]["allocations"], controlled
            for field in ("digest", "started", "allocation"):
                assert pending[lead][field] == rows[lead][field], pending
            assert pending[follow]["state"] == "queued" and pending[drop]["state"] == "withdrawn", pending
            if screens:
                capture(terminal, screens / "workstation-task-controls.png")
        finally:
            (project / "release").touch()
        out, err = worker.communicate(timeout=6)
        assert worker.returncode == 0, out + err
    resulting = {row["id"]: row for row in call(project, "tasks", "status")["tasks"]}
    assert resulting[lead]["stopped"] <= resulting[follow]["started"], resulting
    assert resulting[review]["admission"]["phase"] == "blocked" and resulting[review]["started"] is None, resulting
    assert "not signed" in resulting[review]["admission"]["reason"]["message"], resulting
    assert resulting[drop]["state"] == "queued" and resulting[drop]["approved"] and resulting[drop]["started"] is None, resulting
    assert resulting[drop]["digest"] == rows[drop]["digest"] and not (project / f"{drop}.out").exists(), resulting
    events = call(project, "tasks", "audit")["events"]
    spawned = [(event["task"], event["data"]["attempt"]) for event in events if event["name"] == "spawned"]
    assert spawned == [(task, f"{wave['id']}:{task}") for task in (lead, follow)], events
    terminal.type("q")
    terminal.wait(lambda: not terminal.screen.alternate, "return to the native prompt")
    terminal.type("/exit")
    terminal.see("/exit")
    terminal.type("\r")
    terminal.reader.join(timeout=8)
    assert not terminal.pty.isalive(), f"native queue terminal did not exit:\n{terminal.visible}"
    print("PASS: native Queue filtered mixed task states, updated and withdrew only the selected task, and preserved the running sibling's reservation and attempt.")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--screens", type=Path)
    case = parser.add_mutually_exclusive_group()
    case.add_argument("--training-latency", action="store_true", help="run only the 20-sample Queue and Work latency gate")
    case.add_argument("--task-states", action="store_true", help="verify task-level states, filtering and selected-task controls")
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
               "PIXEL_API_KEY": "local-fixture-only", "PYTHONIOENCODING": "utf-8", "CI": "1", "PI_BUNDLED": "1",
               "OMP_DAEMON_IDLE_EXIT_GRACE_MS": "100"}
        manager = [sys.executable, "-B", str(SOURCE / "research_ultra.py"), "--root", str(profile)]

        def stop_broker():
            if not (root / "broker/token").is_file():
                return
            receipt = root / "shutdown.jsonl"
            argv = [*manager, "launch", "--", "-p", "--mode=json", "--no-session", "--no-title", "--no-lsp",
                    "--no-skills", "--no-context-files", "--no-rules", "--trusted-extension", str(SOURCE / "tests/control_center_probe.ts")]
            done = subprocess.run(argv, cwd=root, env={**env, "OMP_RU_TEST_RECEIPT": str(receipt), "OMP_RU_TEST_STOP_BROKER": "1"},
                                  capture_output=True, timeout=10)
            assert done.returncode == 0 and receipt.with_suffix(".jsonl.broker-stopped").is_file(), done.stderr

        cleanup.callback(stop_broker)

        def call(cwd, *argv):
            result = subprocess.run([*manager, *argv], cwd=cwd, env=env, encoding="utf-8", capture_output=True, timeout=12)
            assert result.returncode == 0, result.stdout + result.stderr
            return json.loads(result.stdout)

        call(root, "install")
        if args.training_latency or args.task_states:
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
        if args.task_states:
            if threads < 2:
                parser.error("--task-states requires two logical CPUs")
            mixed_task_projection(root, manager, env, register, open_terminal, call, args.screens)
            return

        projects = [root / "Training", root / "Evaluation"]
        for project in projects:
            project.mkdir()
            inventory = ["train-probe", "train-followup"] if project == projects[0] else ["normal-eval", "high-value", "withdraw-me"]
            tasks = [{"id": task, "kind": "training" if project == projects[0] else "evaluation",
                      "priority": 1 if task == "train-probe" else 0,
                      "argv": [sys.executable, "-B", str(SOURCE / "tests/task_payload.py"),
                               "barrier", f"{task}.out"], "timeout": 40,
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
        peer.see("high-value · CPU · #1 · Evaluation")
        peer.see("train-followup · CPU · #2 · Training")
        peer.see("normal-eval · CPU · #3 · Evaluation")
        peer.see("train-probe · CPU · Training")
        peer.see("3/8 records")
        peer.type("jjj{")
        peer.see("normal-eval · CPU · #1 · Evaluation")
        peer.see("high-value · CPU · #2 · Evaluation")
        peer.see("train-followup · CPU · #3 · Training")
        peer.type("}")
        peer.see("high-value · CPU · #1 · Evaluation")
        peer.see("train-followup · CPU · #2 · Training")
        peer.see("normal-eval · CPU · #3 · Evaluation")
        normal = next(w for w in call(projects[1], "tasks", "queue")["waves"] if w["data"]["targets"] == ["normal-eval"])
        changed = call(projects[1], "tasks", "queue", "priority", normal["id"], "-7", "--expected-rank", "3")
        assert (changed["previous_priority"], changed["priority"], changed["rank"]) == (0, -7, 3), changed
        peer.see("批次优先级 -7")
        peer.type("q")
        peer.wait(lambda: not peer.screen.alternate, "return to submit the waiting withdrawal fixture")
        peer.type("/research run withdraw-me")
        peer.see("/research run withdraw-me")
        peer.type("\r")
        peer.wait(lambda: "/research run withdraw-me" not in peer.visible, "submit the withdrawal fixture")
        peer.type("/research queue")
        peer.see("/research queue")
        peer.type("\r")
        peer.see("withdraw-me · CPU · #3 · Evaluation")
        peer.see("normal-eval · CPU · #4 · Evaluation")
        waiting = next(w for w in call(projects[1], "tasks", "queue")["waves"] if w["data"]["targets"] == ["withdraw-me"])
        peer.type("jjj")
        peer.wait(lambda: any("›" in line and "withdraw-me · CPU · #3" in line for line in peer.visible.splitlines()),
                  "select the waiting job before withdrawing it with the wave CLI")
        withdrawn = call(projects[1], "tasks", "queue", "withdraw", waiting["id"], "--expected-rank", "3")
        assert withdrawn["state"] == "withdrawn" and withdrawn["rank"] is None, withdrawn
        peer.see("normal-eval · CPU · #3 · Evaluation")
        peer.type("d")
        peer.see(f"队列编号 {waiting['id']}")
        peer.type("b")
        peer.see("本机调度队列")
        if args.screens:
            capture(peer, args.screens / "workstation-queue.png")
        peer.type("kkkkkd")
        peer.see("本批次任务")
        peer.type("\r")
        peer.see("b / Esc 返回批次")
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
        peer.see("本批次任务")
        peer.type("b")
        peer.wait(lambda: "high-value · CPU · #1 · Evaluation" not in peer.visible and
                  (projects[1] / "normal-eval.out").is_file(), "both queued payloads finished")
        status = call(projects[1], "tasks", "status")
        rows = {row["id"]: row for row in status["tasks"]}
        training = {row["id"]: row for row in call(projects[0], "tasks", "status")["tasks"]}
        assert training["train-probe"]["stopped"] <= rows["high-value"]["started"]
        assert rows["withdraw-me"]["state"] == "queued" and rows["withdraw-me"]["started"] is None
        assert not (projects[1] / "withdraw-me.out").exists()
        assert rows["high-value"]["stopped"] <= training["train-followup"]["started"]
        assert training["train-followup"]["stopped"] <= rows["normal-eval"]["started"]
        print("PASS: native terminals rendered the pending rank of a running wave and dispatched train-probe → high-value → train-followup → normal-eval.")


if __name__ == "__main__":
    main()
