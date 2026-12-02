"""Read shipped guides through native OMP and exercise the local service and Advisor paths."""
import argparse
from hashlib import sha256
import json
import subprocess
from pathlib import Path
from tempfile import TemporaryDirectory

from verify_carry import completion, text
from verify_control_center import Terminal
from verify_research_project import tool_response
from verify_unified_todo import Install, MODELS, digest, is_native_task_label, records, responses, spawn, write_json

SOURCE = Path(__file__).resolve().parents[1]
PROMPT = "RU native installed resource acceptance"
PEER = "RU independent installed resource acceptance"
DONE = "Installed guide and service checks passed."
CHILD_DONE = "Astra read the shipped guides."
NOTE = "The RU-SKB guide was read from the installed Skill. Keep the exact version with its release receipt."
GUIDE = "RU-SKB 科研知识库"
DECOY = "WORKSPACE README DECOY"


def read(path):
    return "read", {"path": path}


def action(tool, operation, **data):
    return tool, {"operation": operation, "data": data}


MAIN_STEPS = (
    (read("skill://research-ultra/RU-SKB.zh-CN.md:1-7"), GUIDE),
    (read("skill://research-ultra/README.md:1-17"), "面向可复核研究"),
    (read("skill://research-ultra/absent-resource.md"), "File not found"),
    (spawn("ResourceAstra", "research-falsifier", PEER), None),
    (("wait", {}), CHILD_DONE),
    (action("research_project", "join"), "actor"),
    (action("research_lookup", "knowledge_search", query="ruhealthcanary"), {"status": "catalog", "matches": []}),
    (action("research_network", "discover", limit=1), "actors"),
    (action("research_principles", "effective"), "digest"),
    (action("research_graph", "search", query="ruhealthcanary", limit=1), "records"),
)
CHILD_STEPS = (
    (read("skill://research-harness:1-12"), "Research Harness Lab"),
    (read("skill://research-ultra/RU-SKB.zh-CN.md:1-7"), GUIDE),
)


class Route:
    def __init__(self):
        self.outputs = {"main": [], "child": []}
        self.calls = []
        self.labels = 0
        self.advisor_called = False
        self.hints = set()

    def __call__(self, serial, body):
        assert serial <= 22, "resource acceptance request ceiling"
        model = body["model"]
        if is_native_task_label(body):
            self.labels += 1
            assert self.labels == 1 and model in MODELS
            return completion(serial, model, 2400).replace(b"Fixture acknowledged.", b"<title>Read the installed guides</title>")
        inputs = body["input"]
        tools = {tool["name"] for tool in body.get("tools", [])}
        effort = body["reasoning"]["effort"]
        if model == MODELS[0] and not tools and effort == "low" and len(inputs) == 1:
            prompt = text(inputs[0])
            if prompt.startswith("Compress into one routing hint of at most 12 words:"):
                skill = next((name for name in ("research-ultra", "research-harness") if f"\nSkill: {name}\n" in prompt), None)
                assert skill and skill not in self.hints, skill
                self.hints.add(skill)
                return completion(serial, model, 2400).replace(b"Fixture acknowledged.", b"Read installed research guides and evidence procedures.")
        assert model in MODELS and effort == "max", (serial, model, effort)
        outputs = [item for item in inputs if item.get("type") == "function_call_output"]
        if "advise" in tools:
            assert tools == {"advise"} and model == MODELS[1]
            assert GUIDE in json.dumps(inputs, ensure_ascii=False), "Advisor did not receive the native guide read"
            self.calls.append("advisor")
            if not self.advisor_called:
                self.advisor_called = True
                return tool_response(serial, model, "advise", {"note": NOTE, "severity": "nit"})
            return completion(serial, model, 2400)
        prompts = [text(item) for item in inputs if item.get("role") == "user" and "content" in item]
        child = model == MODELS[1] and any(PEER in prompt for prompt in prompts)
        assert child or model == MODELS[0] and any(PROMPT in prompt for prompt in prompts)
        role, steps, final = ("child", CHILD_STEPS, CHILD_DONE) if child else ("main", MAIN_STEPS, DONE)
        self.calls.append(role)
        seen = self.outputs[role]
        for i, new in enumerate(outputs[len(seen):], len(seen)):
            value = new["output"]
            assert isinstance(value, str) and DECOY not in value, value
            expected = steps[i][1]
            if isinstance(expected, dict):
                assert json.loads(value) == expected, value
            elif expected:
                assert expected in value, (role, i, value)
            seen.append({"id": new["call_id"], "sha256": sha256(value.encode()).hexdigest()})
        if len(seen) == len(steps):
            return completion(serial, model, 2400).replace(b"Fixture acknowledged.", final.encode())
        tool, args = steps[len(seen)][0]
        assert tool in tools, (tool, tools)
        return tool_response(serial, model, tool, args)


def tool_pairs(entries, tool):
    calls = {}
    pairs = {}
    for entry in entries:
        message = entry.get("message", {})
        if message.get("role") == "assistant":
            calls.update({part["id"]: part["arguments"] for part in message["content"]
                          if part["type"] == "toolCall" and part["name"] == tool})
        elif message.get("role") == "toolResult" and message["toolCallId"] in calls:
            pairs[message["toolCallId"]] = (calls[message["toolCallId"]], message)
    return pairs


def verify(root, release, native):
    work = root / "fixture-project"
    work.mkdir()
    (work / "README.md").write_text(DECOY + "\n", encoding="utf-8")
    route = Route()
    with responses(route) as (endpoint, failures):
        install = Install(root / "isolation", native, work, endpoint, release)
        config = json.loads(install.settings.read_bytes())
        config["advisor"]["enabled"] = True
        write_json(install.settings, config)
        plan = work / "plan.json"
        write_json(plan, {"schema": 1, "limits": {"cpu": 1, "ram_mib": 128, "agent": 1}, "tasks": [{"id": "ru-health"}]})
        install.command("tasks", "submit", str(plan))
        install.command("tasks", "knowledge-enroll", "ru-health", "--initialize")
        scratch = root / "probe"
        scratch.mkdir()
        probe = release / "tests/control_center_probe.ts"
        env = {**install.env, "OMP_DAEMON_DIR": str(scratch / "broker"), "OMP_RU_TEST_RECEIPT": str(scratch / "receipt"),
               "PI_OPENAI_STATEFUL": "0"}
        term = Terminal([*install.manager, "launch", "--", "--no-title", "--no-lsp", "--no-rules", "--no-context-files",
                         "--approval-mode=yolo", "--advisor", "--model=pixel/gpt-6.2-sol", "--thinking=max"], work, env)
        try:
            term.see(f"RU {install.release}", timeout=15)
            term.type("/research help\r")
            term.see("skill://research-ultra", timeout=5)
            term.type("\x1b")
            term.type(PROMPT + "\r")
            term.wait(lambda: bool(failures or "The RU-SKB guide was read from the installed Skill" in term.visible),
                      "native Advisor delivers the verified guide observation", timeout=22)
            assert not failures, failures
            term.see(DONE, timeout=6)
            term.type("/research team\r")
            term.see("Research Reviewer", timeout=5)
            term.type("y")
            term.see("Advisor", timeout=5)
            term.type("\x1b")
            term.type("/quit\r")
        finally:
            term.close()
            if (scratch / "broker/token").is_file():
                shutdown = [str(native), "-p", "--mode=json", "--no-session", "--no-title", "--no-skills", "--no-lsp",
                            "--no-context-files", "--no-rules", "--model=pixel/gpt-6.2-sol", "--trusted-extension", str(probe)]
                result = subprocess.run(shutdown, cwd=work, capture_output=True, timeout=9,
                                        env={**env, "OMP_RU_TEST_STOP_BROKER": "1"})
                assert result.returncode == 0 and (scratch / "receipt.broker-stopped").is_file(), "isolated broker did not stop"
        assert not failures and route.advisor_called, failures
    [main] = install.sessions.glob("*/*.jsonl")
    advisor = main.with_suffix("") / "__advisor.research-reviewer.jsonl"
    [child] = [journal for journal in main.with_suffix("").rglob("*.jsonl")
               if journal != advisor and tool_pairs(records(journal), "read")]
    for role, journal, steps in (("main", main, MAIN_STEPS), ("child", child, CHILD_STEPS)):
        paired = tool_pairs(records(journal), "read")
        for i, ((tool, args), expected) in enumerate(steps):
            if tool == "read":
                [(journal_id, result)] = [(call_id, item) for call_id, (value, item) in paired.items()
                                          if value.get("path") == args["path"]]
                assert expected in text(result)
                route.outputs[role][i]["journal_id"] = journal_id
                assert bool(result.get("isError")) == ("absent-resource" in args["path"])
    [(_, output)] = list(tool_pairs(records(advisor), "advise").values())
    assert not output.get("isError"), output
    assert any(entry.get("customType") == "advisor" and entry.get("display") and NOTE in json.dumps(entry)
               for entry in records(main)), "missing delivered native Advisor finding"
    index = install.command("impact", "query", "--module", "agent", "--phase", "registered", "--source", "native", "--limit", "10")
    assert index["events"], "impact did not ingest agent registration"
    return {"release": install.release, "omp_sha256": digest(native), "guide_sha256": digest(release / "RU-SKB.zh-CN.md"),
            "loopback_posts": len(route.calls) + route.labels + len(route.hints), "external_model_posts": 0, "main": route.outputs["main"],
            "astra_child": route.outputs["child"], "advisor_delivered": True, "service_results_observed": 5,
            "journals_sha256": {role: digest(path) for role, path in (("main", main), ("child", child), ("advisor", advisor))}}


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--native", type=Path, required=True)
    parser.add_argument("--release", type=Path, default=SOURCE)
    args = parser.parse_args()
    with TemporaryDirectory(prefix="ru-native-resources-") as directory:
        result = verify(Path(directory).resolve(), args.release.resolve(), args.native.resolve(strict=True))
    print(json.dumps(result, sort_keys=True))
