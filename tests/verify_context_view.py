"""Run the shipped context-view native fixture in a fresh profile with no prompt."""

import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import time

SOURCE = Path(__file__).resolve().parents[1]
FAKE_KEY = "research-ultra-check-not-a-credential"


def fixture(directory):
    directory.mkdir()
    evidence = {}
    sources = {
        "estimate": {"subject": "run-a-4", "slope": 2, "units": "mV/s"},
        "notice": {"id": "scale-7", "multiplier": -1},
        "binding-a": {"observation": "scale-7", "target": "run-a-4"},
        "binding-b": {"observation": "scale-7", "target": "run-b-8"},
        "independent": {"slope": -3, "units": "mV/s", "replicate_mV": [str(-k / 97) for k in range(32)]},
        "stale": {"subject": "prior", "slope": 100},
    }
    for evidence_id, observation in sources.items():
        name = evidence_id + ".json"
        payload = (json.dumps(observation, separators=(",", ":")) + "\n").encode("ascii")
        (directory / name).write_bytes(payload)
        evidence[evidence_id] = {"file": name, "lines": [1, 1],
                                 "sha256": "0" * 64 if evidence_id == "stale" else hashlib.sha256(payload).hexdigest()}
    evidence["binding-a"]["requires"] = ["estimate", "notice"]
    evidence["binding-b"]["requires"] = ["estimate", "notice"]
    manifest = {"schema": 3, "reserveTokens": 64, "maxPacketBytes": 8192, "evidence": evidence,
                "packets": {"a-required": ["binding-a"], "b-required": ["binding-b"],
                            "b-expanded": ["binding-b", "independent"], "stale": ["stale"]},
                "views": {"review-a": {"required": "a-required"},
                          "review-b": {"required": "b-required", "expanded": "b-expanded"},
                          "stale": {"required": "stale"}}}
    for name in ("workset.json", "updated.json"):
        if name == "updated.json":
            manifest["reserveTokens"] += 1
        (directory / name).write_text(json.dumps(manifest), encoding="utf-8")


def assess_local(development, root, manifest, env):
    # Count every modeled preparation in this replay, not just the small repeat response.
    scope = hashlib.sha256(manifest.read_bytes()).digest()
    case = hashlib.sha256(scope + b"calibrated-slope-v1").hexdigest()
    cohort = hashlib.sha256(b"calibrated-slope-fixture;native-omp-19.2.0;max;prepared-bytes").hexdigest()
    # The staged revision motivates a separate probe; recall here is only a smoke test.
    report = {"schema": 1, "case": case, "cohort": cohort, "family": "calibration",
              "basis": "native_prepared_bytes", "additional_probe_cap": 3,
              "observed_bottlenecks": ["skip_repeated_focus", "refetch_on_revision"]}
    stages = development["contrasts"]

    def arm(name):
        return {"accepted": True, "next_action_correct": True, "prepared_prefix_intact": True,
                "repeated_admissions": 0, "whole_work": sum(stage[name] for stage in stages), "attempts": len(stages)}

    native, candidate = arm("baseline"), arm("candidate")
    candidate["whole_work"] += development["repeatPreparedBytes"]
    candidate["attempts"] += 1
    report["development"] = [{**{k: report[k] for k in ("case", "cohort", "family", "basis")},
                              "split": "dev", "status": "matched_complete", "probe": "skip_repeated_focus",
                              "native": native, "candidate": candidate}]
    file = root / "measured-development.json"
    file.write_text(json.dumps(report), encoding="utf-8")
    cli = SOURCE / "assets" / "agent" / "research-ultra" / "context_probe.py"
    checked = subprocess.run([sys.executable, "-B", str(cli), str(file)], cwd=manifest.parent, env=env,
                             capture_output=True, timeout=5, check=True)
    return json.loads(checked.stdout)


def verify(root):
    cwd = root / "fixture"
    fixture(cwd)
    profile = root / "profile"
    cmd = [sys.executable, "-B", str(SOURCE / "research_ultra.py"), "--root", str(profile)]
    env = {**os.environ, "PIXEL_API_KEY": FAKE_KEY, "RU_VIEW_ROOT": str(root),
           "OMP_DAEMON_DIR": str(root / "daemon"), "OMP_DAEMON_IDLE_EXIT_GRACE_MS": "100"}
    for key in ("OMP_DAEMON_TCP", "OMP_DAEMON_RESUME"):
        env.pop(key, None)

    def run(args, mode):
        return subprocess.run([*cmd, *args], env={**env, "RU_VIEW_MODE": mode}, cwd=cwd,
                              stdin=subprocess.DEVNULL, capture_output=True, timeout=15)

    def require(success, message):
        if not success:
            raise RuntimeError(message)

    installed = run(["install"], "start")
    require(installed.returncode == 0, installed.stderr.decode(errors="replace"))
    flags = ["-p", "--mode=json", "--no-title", "--no-lsp", "--no-rules", "--no-context-files", "--no-extensions",
             "-e", str(SOURCE / "tests" / "verify_context_view.ts"), "--session-dir", str(root / "journals")]
    proof = {}
    for mode in ("start", "new-manifest", "resume"):
        manifest = cwd / ("updated.json" if mode == "new-manifest" else "workset.json")
        extra = [] if mode == "start" else ["--resume", (root / "locator").read_text(encoding="utf-8")]
        frame = run(["launch", "--clm-manifest", str(manifest), "--", *flags, *extra], mode)
        marks = [json.loads(line[len(b"RU_VIEW "):]) for line in frame.stdout.splitlines() if line.startswith(b"RU_VIEW ")]
        require(frame.returncode == 0 and len(marks) == 1 and marks[0].get("ok") is True and marks[0].get("mode") == mode,
                f"{mode}: {marks or frame.stderr.decode(errors='replace')}")
        require(marks[0]["preparations"] == 0, "unexpected provider preparation")
        proof[mode] = marks[0]
    decision = assess_local(proof["start"], root, cwd / "workset.json", env)
    require(decision["current_outcomes"] == {"skip_repeated_focus": "no_gain"}, "unmatched probe reported as a result")
    require((decision["status"], decision["next_probe"]) == ("probe_next", "refetch_on_revision"),
            "revision/refetch must remain eligible until its own paired test")
    proof["study_decision"] = decision
    return proof


if __name__ == "__main__":
    temp = Path(tempfile.mkdtemp(prefix="RU context view ")).resolve()
    try:
        proof = verify(temp)
    finally:
        try:
            shutil.rmtree(temp)
        except PermissionError:
            # A just-disconnected private daemon can briefly still own daemon.db on Windows.
            time.sleep(0.75)
            shutil.rmtree(temp)
    print(json.dumps(proof))
