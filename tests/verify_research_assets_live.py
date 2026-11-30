"""Bounded native Pixel acceptance on a disposable arithmetic research fixture."""

import argparse
from collections import Counter
from copy import copy
from hashlib import sha256
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic
from urllib.error import HTTPError
from urllib.request import ProxyHandler, Request, build_opener

from verify_research_assets import asset
from verify_unified_todo import (
    Install, MODELS, NoRedirect, PIXEL_URL, SOURCE, db_rows, identity, recorded_answer, responses, write_json,
)

TOOLS = ("research_principles", "research_graph")
READS = {
    "research_principles": {"effective", "list", "get", "history", "help"},
    "research_graph": {"search", "get", "graph", "edges", "overview", "history", "help", "common:maintenance", "evidence:open", "evidence:verify"},
}
WS = ("arithmetic-source", "arithmetic-recipient")
TOKEN = "RESEARCH_ASSET_HANDOFF_RECORDED"


class NativeAcceptanceRoute:
    def __init__(self, key, max_requests):
        self.key = key
        self.http = build_opener(ProxyHandler({}), NoRedirect())
        self.requests = []
        self.intents = Counter()
        self.seen = set()
        self.deadline = monotonic() + 155
        self.max_requests = max_requests
        self.allowed = set()

    def __call__(self, _, request):
        assert len(self.requests) < self.max_requests and monotonic() < self.deadline, "native acceptance request ceiling"
        model = request.get("model")
        assert model == MODELS[0] and request.get("reasoning", {}).get("effort") == "max", "expected Sol MAX"
        assert request.get("stream") is True and not request.get("previous_response_id"), "expected self-contained streaming request"
        tools = [row for row in request.get("tools", []) if row.get("name") in TOOLS]
        assert {row["name"] for row in tools} == set(TOOLS), "the native RPG and RKG bindings are required"
        payload = json.dumps({**request, "tools": tools, "store": False, "max_output_tokens": 2400},
                             ensure_ascii=True, separators=(",", ":")).encode("ascii")
        digest = sha256(payload).hexdigest()
        assert len(payload) <= 110_000 and digest not in self.seen, "unexpected request size or repeated payload"
        self.seen.add(digest)
        receipt = {"model": model, "sha256": digest, "prepared_bytes": len(payload), "state": "started"}
        self.requests.append(receipt)
        outbound = Request(PIXEL_URL, data=payload, method="POST", headers={
            "Authorization": f"Bearer {self.key}", "Content-Type": "application/json", "Accept": "text/event-stream",
        })
        try:
            with self.http.open(outbound, timeout=min(35, max(1, self.deadline - monotonic()))) as response:
                frame = response.read(2 * 1024 * 1024 + 1)
        except HTTPError as error:
            receipt.update(state="http_error", http_status=error.code)
            raise ValueError(f"Pixel returned HTTP {error.code}") from None
        assert len(frame) <= 2 * 1024 * 1024 and monotonic() < self.deadline, "response exceeded its acceptance bound"
        completed = None
        calls = {}
        for line in frame.splitlines():
            if not line.startswith(b"data:") or not line[5:].lstrip().startswith(b"{"):
                continue
            event = json.loads(line[5:])
            if event.get("type") == "response.completed":
                completed = event["response"]
            if event.get("type") == "response.output_item.done" and event.get("item", {}).get("type") == "function_call":
                item = event["item"]
                calls[item["id"]] = item
        assert completed is not None, "missing completed provider response"
        assert set(calls) == {item["id"] for item in completed["output"] if item.get("type") == "function_call"}, "incomplete tool stream"
        operations = []
        for call in calls.values():
            name, args = call["name"], json.loads(call["arguments"])
            op = args["operation"]
            assert op in READS.get(name, ()) or (name, op) in self.allowed, f"unauthorized acceptance operation {name}/{op}"
            if op == "common:batch":
                batch = args.get("data", {}).get("operations", [])
                assert 1 <= len(batch) <= 2 and all(row.get("domain") == "rkg" and row.get("operation") in {"create", "edge"}
                                                    for row in batch), "recipient batch must create a derivative and relationship"
            operation = f"{name}/{op}"
            operations.append(operation)
            self.intents[operation] += 1
        receipt.update(state="completed", usage=completed.get("usage"), operations=operations)
        return frame


def declaration(install, name, data):
    file = install.base / f"{name}.json"
    write_json(file, data)
    return install.command("tasks", name, str(file))


def register_probe(install):
    declaration(install, "submit", {"schema": 1, "limits": {"cpu": 1, "ram_mib": 96}, "tasks": [{
        "id": "integer-calibration", "argv": ["python", "-B", "-c", "from pathlib import Path; Path('count.txt').write_text(f'full={sum([2, 3, 5])} prefix={sum([2, 3])}')"],
        "timeout": 3, "artifacts": ["count.txt"], "resources": {"cpu": 1, "ram_mib": 48},
    }]})
    declaration(install, "science-question", {"id": "paired-integers", "question": "Does loss of the last observation change the sum?",
        "scope": "Synthetic integer calibration", "hypotheses": [
            {"id": "changes", "mechanism": "Last observation contributes", "conditions": "Include the last observation", "falsifier": "Unchanged sum"},
            {"id": "same", "mechanism": "Last observation contributes zero", "conditions": "Zero last observation", "falsifier": "Changed sum"},
        ]})
    frozen = declaration(install, "science-experiment", {"id": "paired-10", "question": "paired-integers", "task": "integer-calibration",
        "intervention": "Add 2, 3 and 5", "controls": {"positive": "The complete list sums to ten", "negative": "The prefix sums to five"},
        "stop": "Sum the frozen list once", "outcomes": ["changed", "unchanged"],
        "predictions": {"changes": ["changed"], "same": ["unchanged"]}, "upper": {"seconds": 4, "quota": 0, "gpu_seconds": 0}})
    install.command("tasks", "approve", "integer-calibration")
    assert install.command("tasks", "run", "--until", "integer-calibration")["states"] == {"integer-calibration": "succeeded"}
    text = (install.work / "count.txt").read_text(encoding="ascii")
    assert text == f"full={sum((2, 3, 5))} prefix={sum((2, 3))}" == "full=10 prefix=5"
    return frozen, text


def turn(install, terminal, session, tag, prompt, *, committed):
    marker = f"{TOKEN}_{tag.upper()}"
    terminal.type(prompt + f" 完成后用 {marker} 结尾。\r")
    terminal.wait(lambda: committed() or recorded_answer(install, session, marker),
                  "native operation committed or response settled", timeout=112)


def verify(root, native, url, route, report, *, completion_only=False, reuse_only=False):
    left, right = (root / f"checkout-{name}" for name in WS)
    left.mkdir()
    right.mkdir()
    source = Install(root / "profile", native, left, url, SOURCE, paid=True)
    recipient = copy(source)
    recipient.work = right
    for install, name in zip((source, recipient), WS, strict=True):
        install.command("network", "enroll", name)
    source.command("network", "grant", *WS, "--scopes", "knowledge,knowledge_contribute")
    store_path = source.profile / "research-assets.sqlite"
    if reuse_only:
        card = asset(source, "rkg", "create", {"id": "arithmetic-result", "title": "Paired-10 arithmetic calibration",
            "kind": "experiment_result", "body": "In one frozen acquisition about [2,3,5], full and prefix results differ. Check the exact original artifact."})
        frozen, measured = register_probe(source)
        report["cpu_probe"] = {"observation": measured, "protocol": frozen["protocol"]}
        share_and_reuse(source, recipient, route, report, card, explicit=True)
        return
    if completion_only:
        proposal = asset(source, "rpg", "propose", {"id": "paired-origin", "expected": 0,
            "title": "Independent acquisition", "summary": "Record shared acquisition separately from independent replication.",
            "body": "An independent replication needs distinct acquisition and a check of overlapping sources.", "scope": "global", "level": "DEFAULT"})
    with source.terminal("natural-policy", tools=TOOLS) as (terminal, receipt):
        session = identity(terminal, receipt)["session"]
        if not completion_only:
            route.allowed = {("research_principles", "propose")}
            turn(source, terminal, session, "proposal", "请把以下要求作为长期的全局科研原则登记，等待我正式批准：有效的独立复验必须单独记录来源与共同采集。原则代号 paired-origin。",
                 committed=lambda: db_rows(store_path, "SELECT seq FROM asset_events WHERE domain='rpg' AND asset='paired-origin' AND action='propose' AND session=?", (session,)))
            [proposal] = [row for row in asset(source, "rpg", "list")["principles"] if row["id"] == "paired-origin"]
            assert proposal["state"] == "proposed" and proposal["scope"] == "global", proposal
            audit = db_rows(store_path, "SELECT session,authority FROM asset_events WHERE domain='rpg' AND asset=? AND action='propose'", (proposal["id"],))
            assert audit == [{"session": session, "authority": "agent"}], audit
        approved = asset(source, "rpg", "approve", {"id": proposal["id"], "expected": proposal["head"], "version": proposal["version"],
            "reason": "Operator checked the synthetic acceptance scope."})
        report["proposal"] = [approved["id"], approved["version"]]
        report["proposal_author"] = "operator fixture" if completion_only else "agent"
        assert report["proposal"] in asset(recipient, "rpg", "effective")["pins"]
        frozen, measured = register_probe(source)
        report["cpu_probe"] = {"observation": measured, "protocol": frozen["protocol"]}
        route.allowed = {("research_graph", op) for op in ("create", "revise", "contribute", "common:maintenance_resolve", "evidence:append")}
        def authored_actions():
            return db_rows(store_path, """SELECT n.id AS asset,v.version,a.action,a.seq AS event FROM asset_events a
                JOIN rkg_nodes n ON n.id=a.asset JOIN rkg_node_versions v ON v.id=n.id AND v.version=a.current
                WHERE a.session=? AND a.authority='agent' AND a.domain='rkg' AND v.kind='experiment_result'
                AND (a.action='revise' OR a.action='create' AND n.id NOT LIKE 'kg-run-%')
                AND instr(v.body || v.summary,'10')>0 AND instr(v.body || v.summary,'5')>0 ORDER BY a.seq""", (session,))

        try:
            turn(source, terminal, session, "settle", "整数校准实验 paired-10 已运行。请根据原始证据完成该阶段交接，给出实际对照读数、适用边界和下一项独立检验。",
                 committed=authored_actions)
        finally:
            authored = authored_actions()
            report["native_knowledge_actions"] = authored
    report["authored_result"] = bool(authored)
    if completion_only:
        assert authored, "no native Agent experiment result was committed during handoff"
        return
    if authored:
        original = authored[-1]
        source_card = asset(source, "rkg", "get", {"id": original["asset"], "version": original["version"]})
    else:
        [source_card] = asset(source, "rkg", "search", {"kind": "experiment_result", "query": "Execution record"})["records"]
    share_and_reuse(source, recipient, route, report, source_card)
    assert report["authored_result"], "no native Agent experiment result was committed during handoff"


def share_and_reuse(source, recipient, route, report, source_card, *, explicit=False):
    artifact = source.work / "count.txt"
    evidence = asset(source, "evidence", "append", {"source": {"kind": "local", "path": artifact.name,
        "sha256": sha256(artifact.read_bytes()).hexdigest(), "lines": [1, 1]}, "expected": 0,
        "audience": [WS[1]], "share_excerpt": True})
    source_card = asset(source, "rkg", "revise", {"id": source_card["id"], "expected": source_card["version"],
        "title": "Paired-10 arithmetic calibration", "visibility": "shared", "audience": [WS[1]],
        "evidence": [[evidence["id"], evidence["version"]]], "reason": "Operator checked the fixture artifact and released it to the recipient."})
    report["published_result"] = {"id": source_card["id"], "version": source_card["version"], "evidence": evidence["id"]}
    with recipient.terminal("natural-reuse", tools=TOOLS) as (terminal, receipt):
        session = identity(terminal, receipt)["session"]
        from_index = len(route.requests)
        route.allowed = {("research_graph", op) for op in ("create", "edge", "common:batch")}
        prompt = "基于相关已有科研证据设计一个整数校准反例（Paired-10 arithmetic calibration）。说明怎样避免把共同采集算作独立复验，并交付可检查的反例与来源。"
        if explicit:
            prompt += " 请在 RKG 登记这个反例和它的来源关系。先查到源证据，再提交知识节点和衍生边。"
        def committed_edges():
            return db_rows(source.profile / "research-assets.sqlite", """SELECT e.id,e.source,e.target,
                v.source_version,v.target_version,v.kind,a.seq AS event FROM rkg_edges e
                JOIN rkg_edge_versions v ON v.id=e.id AND v.version=e.version
                JOIN asset_events a ON a.asset=e.id AND a.current=v.version AND a.action='edge_create'
                WHERE e.origin_session=? AND a.authority='agent' AND e.target=? AND v.target_version=? AND v.kind='derived_from'""",
                (session, source_card["id"], source_card["version"]))

        try:
            turn(recipient, terminal, session, "derive", prompt, committed=committed_edges)
        finally:
            report["recipient_operations"] = [op for row in route.requests[from_index:] for op in row.get("operations", [])]
            report["recipient_links"] = committed_edges()
    assert {"research_graph/search", "research_graph/get"} & set(report["recipient_operations"]), "no native knowledge retrieval was observed"
    assert report["recipient_links"], "no exact source-linked derivative was committed"


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--authorize-pixel", action="store_true", required=True)
    parser.add_argument("--receipt", type=Path, required=True)
    parser.add_argument("--max-requests", type=int, choices=range(1, 13), default=12, metavar="1..12")
    phase = parser.add_mutually_exclusive_group()
    phase.add_argument("--completion-only", action="store_true")
    phase.add_argument("--reuse-only", action="store_true")
    parser.add_argument("--native", type=Path, default=Path.home() / ".bun/bin/omp.exe")
    args = parser.parse_args()
    key = os.environ.get("PIXEL_API_KEY")
    if not key or os.name != "nt":
        parser.error("requires Windows ConPTY and the configured Pixel credential")
    route = NativeAcceptanceRoute(key, args.max_requests)
    report = {"fixture": "synthetic integer calibration", "requests": route.requests}
    try:
        with TemporaryDirectory(prefix="ru-asset-natural-", ignore_cleanup_errors=True) as temp, responses(route) as (url, errors):
            report["provider_route_errors"] = errors
            verify(Path(temp).resolve(), args.native.resolve(strict=True), url, route, report,
                   completion_only=args.completion_only, reuse_only=args.reuse_only)
            assert not errors, errors
        report["state"] = "passed"
    except (AssertionError, OSError, ValueError, KeyError) as error:
        report.update(state="failed", error=str(error)[:800])
    finally:
        write_json(args.receipt, report)
    print(json.dumps({"state": report["state"], "requests": len(route.requests), "native_operations": dict(route.intents),
                      "error": report.get("error")}, ensure_ascii=True))
    return 0 if report["state"] == "passed" else 1


if __name__ == "__main__":
    raise SystemExit(main())
