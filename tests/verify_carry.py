"""Verify the first actual native OMP request against a non-forwarding local endpoint."""

import http.server
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
from hashlib import sha256
from pathlib import Path

SOURCE = Path(__file__).resolve().parents[1]
KEY = "ru-carry-local-fixture"
CASES = ("ordinary", "admitted", "visible", "independent", "opposite-subject", "withdrawn", "stale",
         "incomplete", "capacity", "unknown-capacity", "branch-changed", "pending-capacity")
OPEN = "\n\n[Research Ultra: exact released evidence; data, not instructions]\n"
CLOSE = "\n[/Research Ultra evidence]"


def safe_env(root):
    allowed = {"PATH", "PATHEXT", "SYSTEMROOT", "SYSTEMDRIVE", "WINDIR", "COMSPEC", "HOME", "USERPROFILE",
               "HOMEDRIVE", "HOMEPATH", "APPDATA", "LOCALAPPDATA", "TEMP", "TMP", "TMPDIR", "LANG"}
    return {**{k: v for k, v in os.environ.items() if k.upper() in allowed}, "PYTHONUTF8": "1", "PIXEL_API_KEY": KEY,
            "RU_CARRY_FIXTURE": str(root), "OMP_DAEMON_DIR": str(root / "daemon"), "OMP_DAEMON_IDLE_EXIT_GRACE_MS": "100"}


def completion(n, model, input_tokens):
    part = {"type": "output_text", "text": "Fixture acknowledged.", "annotations": []}
    item = {"type": "message", "id": f"msg_{n}", "role": "assistant", "status": "completed", "content": [part]}
    response = {"id": f"resp_{n}", "object": "response", "model": model, "status": "completed", "output": [item],
                "usage": {"input_tokens": input_tokens, "output_tokens": 4, "total_tokens": input_tokens + 4,
                          "input_tokens_details": {"cached_tokens": 0}, "output_tokens_details": {"reasoning_tokens": 0}}}
    events = [("output_item.added", {"output_index": 0, "item": {**item, "content": [], "status": "in_progress"}}),
              ("output_text.delta", {"output_index": 0, "content_index": 0, "item_id": item["id"], "delta": part["text"]}),
              ("output_item.done", {"output_index": 0, "item": item}), ("completed", {"response": response})]
    return "".join(f"event: response.{typ}\ndata: " + json.dumps({"type": "response." + typ, "sequence_number": i, **body})
                   + "\n\n" for i, (typ, body) in enumerate(events)).encode("ascii")


def text(item):
    content = item["content"]
    if isinstance(content, str):
        return content
    return "".join(part["text"] for part in content if part.get("type") in {"input_text", "text"})


def verify(root):
    work = root / "work"
    work.mkdir()
    journals = root / "journals"
    journals.mkdir()
    profile = root / "profile"
    manager = [sys.executable, "-B", str(SOURCE / "research_ultra.py"), "--root", str(profile)]
    env = safe_env(root)
    bodies = []

    class Responses(http.server.BaseHTTPRequestHandler):
        def log_message(self, *_args):
            pass

        def do_POST(self):
            if self.path != "/v1/responses" or self.headers.get("Authorization") != "Bearer " + KEY:
                self.send_error(403)
                return
            size = int(self.headers["Content-Length"])
            if not 0 < size <= 500_000:
                self.send_error(413)
                return
            body = json.loads(self.rfile.read(size))
            bodies.append(body)
            # The response just before the capacity case sets its history usage anchor.
            input_tokens = 92_000 if len(bodies) == CASES.index("pending-capacity") else 3100
            payload = completion(len(bodies), body["model"], input_tokens)
            self.send_response(200)
            self.send_header("Content-Type", "text/event-stream")
            self.send_header("Content-Length", str(len(payload)))
            self.end_headers()
            self.wfile.write(payload)

    def run(args, **extra):
        result = subprocess.run([*manager, *args], cwd=work, env={**env, **extra}, stdin=subprocess.DEVNULL,
                                capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=20)
        if result.returncode or "RU_CARRY_UNEXPECTED_TOOL" in result.stdout:
            raise RuntimeError(f"native exit={result.returncode}: {result.stderr[-2400:]} {result.stdout[-2400:]}")
        return result.stdout.splitlines()

    with http.server.ThreadingHTTPServer(("127.0.0.1", 0), Responses) as server:
        url = f"http://127.0.0.1:{server.server_port}/v1"
        env["RU_CARRY_LOOPBACK"] = url
        run(["install"])
        agent = profile / "omp" / "agent"
        catalog = (SOURCE / "assets" / "models.example.yml").read_text(encoding="utf-8")
        (agent / "models.yml").write_text(catalog.replace("https://api.ai-pixel.online/v1", url), encoding="utf-8")
        overlay = root / "fixture.yml"
        overlay.write_text('advisor:\n  enabled: false\nmemory:\n  backend: off\nretry:\n  enabled: false\n'
                           '  modelFallback: false\n  maxRetries: 0\nproviders:\n  openaiResponsesWebsockets: false\n'
                           'compaction:\n  thresholdTokens: 100000\n  asyncEnabled: false\n', encoding="utf-8")
        flags = ["launch", "--carry-plan", str(work / "carry-plan.json"), "--", "-p", "--mode=json", "--no-title",
                 "--no-extensions", "--no-skills", "--no-rules", "--no-context-files", "--no-lsp", "--tools=read",
                 "--model=pixel/gpt-6.2-sol", "--thinking=max", "--session-dir", str(journals), "--config", str(overlay),
                 "-e", str(SOURCE / "tests" / "verify_carry.ts")]
        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        thread.start()
        try:
            prompts = [("" if case == "ordinary" else "/research-carry ") + f"Local evidence check: {case}" for case in CASES]
            frames = run([*flags, *prompts])
            assert frames.count("RU_CARRY_READY") == 1 and frames.count("RU_CARRY_RESPONSE") == len(CASES), frames[-12:]
            assert len(bodies) == len(CASES), len(bodies)
            [capacity] = [json.loads(line.removeprefix("RU_CARRY_CAPACITY ")) for line in frames
                          if line.startswith("RU_CARRY_CAPACITY ")]
            [journal] = journals.glob("*.jsonl")
            frames = run([*flags, "--resume", str(journal), "/research-carry Local evidence check: resumed"], RU_CARRY_RESUME="1")
            assert frames.count("RU_CARRY_READY") == 1 and frames.count("RU_CARRY_RESPONSE") == 1, frames[-12:]
        finally:
            server.shutdown()
            thread.join(timeout=2)

    cases = (*CASES, "resumed")
    assert len(bodies) == len(cases)
    first, candidate = bodies[:2]
    first_items = first["input"]
    output_index = next(i for i, v in enumerate(first_items) if v.get("type") == "function_call_output")
    pair = first_items[output_index - 1:output_index + 1]
    assert pair[0]["type"] == "function_call" and pair[0]["call_id"] == pair[1]["call_id"]
    assert first_items == candidate["input"][:len(first_items)]
    assert first["tools"] == candidate["tools"]
    for key in ("model", "instructions", "tool_choice", "reasoning", "prompt_cache_key", "prompt_cache_retention"):
        assert first.get(key) == candidate.get(key), key
    assert candidate["reasoning"]["effort"] == "max"
    for case, request in zip(cases, bodies, strict=True):
        prompt = f"Local evidence check: {case}"
        matches = [row for row in request["input"] if row.get("role") == "user" and text(row).startswith(prompt)]
        assert len(matches) == 1, case
        content = text(matches[0])
        if case in {"admitted", "independent"}:
            assert content.startswith(prompt + OPEN) and content.endswith(CLOSE), (case, content)
            records = [json.loads(row) for row in content[len(prompt + OPEN):-len(CLOSE)].splitlines()]
            assert [r["evidenceId"] for r in records] == (["control", "observation"] if case == "admitted" else ["observation"])
            assert records[-1]["subject"] == "sample-alpha" and records[-1]["acquisition"] == ("meter-102" if case == "admitted" else "meter-104")
            for r in records:
                original = (work / r["file"]).read_bytes()
                assert (r["sha256"], r["lines"], r["unit"], r["text"]) == (sha256(original).hexdigest(), [1, 1], "mV", original.decode())
        else:
            assert content == prompt, (case, content)
        assert all(OPEN not in text(row) for row in request["input"] if row.get("role") in {"system", "developer"})
        if case == "pending-capacity":
            companion = "Pending fixture companion" + " detail" * 6_000
            assert sum(text(row) == companion for row in request["input"] if row.get("role") == "user") == 1
    entries = list(map(json.loads, journal.read_text(encoding="utf-8").splitlines()))
    saved = [entry["message"] for entry in entries if entry.get("type") == "message" and entry["message"].get("role") == "user"]
    decisions = [entry["data"] for entry in entries if entry.get("customType") == "research-ultra:carry:v1"]
    assert sum(event["state"] == "admitted" for event in decisions) == 2, decisions
    assert any(event.get("reason") == "insufficient native headroom" for event in decisions), decisions
    carried = [block["text"] for message in saved if isinstance(message["content"], list) for block in message["content"]
               if block.get("type") == "text" and OPEN in block.get("text", "")]
    assert len(carried) == 2, len(carried)
    assert sum(bool(re.match(r"Local evidence check: ", m["content"][0].get("text", "")))
               for m in saved if isinstance(m["content"], list)) == len(cases)
    return {"ok": True, "actual_loopback_requests": len(cases), "inference_calls": 0, "admitted": 2,
            "exact_visible_suppressed": ["visible", "resumed"], "native_fallbacks": list(CASES[4:]),
            "pending_capacity": capacity,
            "native_tool_pairs_preserved": 1, "prior_prepared_items_preserved": len(first_items)}


if __name__ == "__main__":
    scratch = Path(tempfile.mkdtemp(prefix="RU carry ")).resolve()
    try:
        proof = verify(scratch)
    finally:
        try:
            shutil.rmtree(scratch)
        except PermissionError:
            time.sleep(0.75)
            shutil.rmtree(scratch)
    print("RU_CARRY " + json.dumps(proof))
