"""Verify the schema-4 live publication in a disposable native OMP profile."""

import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
import time
from pathlib import Path

SOURCE = Path(__file__).resolve().parents[1]


def fixture(cwd):
    cwd.mkdir()
    for name, contents in {"observation.txt": b"PASS\n", "withdrawal.txt": b"Withdraw run-x.\n"}.items():
        (cwd / name).write_bytes(contents)

    def record(file, acquisition, version, requires=()):
        return {"file": file, "sha256": hashlib.sha256((cwd / file).read_bytes()).hexdigest(),
                "lines": [1, 1], "subject": "sample", "acquisition": acquisition, "version": version,
                "unit": "verdict", "requires": list(requires)}

    pre = {"schema": 4, "audience": "main", "revision": "r1", "withdrawn": [],
           "reserveTokens": 128, "maxPacketBytes": 8192,
           "evidence": {"result": record("observation.txt", "run-x", "v1")}, "packets": {"active": ["result"]},
           "views": {"decision": {"required": "active", "reserveTokens": 256}}}
    (cwd / "current.json").write_text(json.dumps(pre), encoding="utf-8")
    second = {**pre, "revision": "r2", "withdrawn": [{"subject": "sample", "acquisition": "run-x", "version": "v1"}],
              "evidence": {"result": record("observation.txt", "run-y", "v2"),
                           "authority": record("withdrawal.txt", "revision-two", "v2", ["result"]),
                           "old": pre["evidence"]["result"]},
              "packets": {"active": ["authority"], "obsolete": ["old", "authority"]},
              "views": {"decision": {"required": "active", "reserveTokens": 700},
                        "review": {"required": "active", "reserveTokens": 4500},
                        "revoked": {"required": "obsolete", "reserveTokens": 128}}}
    (cwd / "published-r2.json").write_text(json.dumps(second), encoding="utf-8")


def verify(root):
    cwd = root / "work"
    fixture(cwd)
    profile = root / "profile"
    cmd = [sys.executable, "-B", str(SOURCE / "research_ultra.py"), "--root", str(profile)]
    allowed = {"PATH", "PATHEXT", "SYSTEMROOT", "SYSTEMDRIVE", "WINDIR", "COMSPEC", "HOME", "USERPROFILE",
               "HOMEDRIVE", "HOMEPATH", "APPDATA", "LOCALAPPDATA", "TEMP", "TMP", "TMPDIR", "LANG"}
    env = {**{k: v for k, v in os.environ.items() if k.upper() in allowed}, "PYTHONUTF8": "1",
           "RU_LIVE_VIEW_ROOT": str(root), "PIXEL_API_KEY": "ru-live-view-fixture-only",
           "OMP_DAEMON_DIR": str(root / "daemon"), "OMP_DAEMON_IDLE_EXIT_GRACE_MS": "100"}

    def run(*args):
        result = subprocess.run([*cmd, *args], env=env, cwd=cwd, stdin=subprocess.DEVNULL,
                                stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=18)
        if result.returncode:
            raise RuntimeError(result.stderr.decode(errors="replace"))
        return result.stdout

    run("install")
    out = run("launch", "--clm-manifest", str(cwd / "current.json"), "--", "-p", "--mode=json", "--no-title",
              "--no-lsp", "--no-rules", "--no-context-files", "--no-extensions", "--no-session",
              "-e", str(SOURCE / "tests" / "verify_live_views.ts"))
    [proof] = [json.loads(line.removeprefix(b"RU_LIVE_VIEW ")) for line in out.splitlines()
               if line.startswith(b"RU_LIVE_VIEW ")]
    if proof.get("ok") is not True or proof["providerPreparations"] != 0:
        raise AssertionError(proof)
    return proof


if __name__ == "__main__":
    scratch = Path(tempfile.mkdtemp(prefix="RU live views ")).resolve()
    try:
        proof = verify(scratch)
    finally:
        try:
            shutil.rmtree(scratch)
        except PermissionError:
            time.sleep(0.75)
            shutil.rmtree(scratch)
    print(json.dumps(proof))
