"""Exercise the installed workstation queue in two native OMP terminals without a GPU payload."""

import argparse
from contextlib import ExitStack
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

from verify_control_center import SOURCE, Terminal, capture


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--screens", type=Path)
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
        threads = os.process_cpu_count() or 1
        command = [*manager, "launch", "--no-project-tools", "--no-observatory", "--", "--no-session", "--no-title", "--no-rules",
                   "--no-context-files", "--no-skills", "--no-lsp", "--model", "pixel/gpt-6.2-sol"]
        projects = [root / "Training", root / "Evaluation"]
        for project in projects:
            project.mkdir()
            inventory = ["train-probe", "train-followup"] if project == projects[0] else ["normal-eval", "high-value"]
            tasks = [{"id": task, "kind": "training" if project == projects[0] else "evaluation",
                      "priority": 1 if task == "train-probe" else 0,
                      "argv": [sys.executable, "-B", str(SOURCE / "tests/task_payload.py"),
                               "barrier", f"{task}.out"], "timeout": 25,
                      "resources": {"cpu": threads, "ram_mib": 48}, "artifacts": [f"{task}.out"]} for task in inventory]
            plan = project / "plan.json"
            plan.write_text(json.dumps({"schema": 1, "limits": {"cpu": threads, "ram_mib": 128}, "tasks": tasks}), encoding="utf-8")
            call(project, "tasks", "submit", str(plan))
            call(project, "tasks", "approve", *inventory)
        lead = Terminal(command, projects[0], env)
        cleanup.callback(lead.close)
        peer = Terminal(command, projects[1], env)
        cleanup.callback(peer.close)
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
