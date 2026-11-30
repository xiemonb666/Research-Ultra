"""Exercise RPG and RKG through native OMP in disposable Windows ConPTY sessions."""

import argparse
from contextlib import closing
from copy import copy
from hashlib import sha256
from http.client import HTTPConnection
import json
import os
from pathlib import Path
from queue import Empty, Queue
import re
from subprocess import DEVNULL, PIPE, Popen, run
from tempfile import TemporaryDirectory
from threading import Thread
from urllib.parse import parse_qs, urlsplit

from verify_carry import completion, text
from verify_research_project import tool_response
from verify_unified_todo import (Install, LEDGER, MODELS, SOURCE, db_rows, identity, is_native_task_label,
                                 project_tool, recorded_answer, records, responses, root_journal, slash, spawn, write_json)

LEAD, PEER = "assets-lead", "assets-peer"
POLICY = "calibrated-contrast"
TITLE = "Keep the matched control"
SUMMARY_1 = "Retain the matched control. 初次对照 Δ."
SUMMARY_2 = "Use the calibrated control. 第二次配对对照 Δ."
FULL_BODY = "Full policy rationale. PRIVATE-RPG-BODY-81A2."
SOURCE_NODE, LOCAL_NODE, EDGE = "peer-quadrature", "local-bound", "derived-quadrature-link"
NEEDLE = "配对积分界限"
SOURCE_BODY = "Retain the boundary estimate Δ = 0.013. 配对校准。"
LOCAL_TITLE = "Quadrature boundary hypothesis"
LOCAL_BODY = "The pooled boundary fails under unequal channel weights. Δ = 0.021."
PRIVATE_ROW = "RKG-PRIVATE-ROW-CB97"
SOURCE_FILE = "boundary-observation.txt"
SOURCE_TEXT = "Unreleased excerpt 88FB. 配对校准。\n"
REVIEW_REASON = "The comparison fails in the held channel. Preserve the negative result."
PROTOCOL, TASK = "frozen-calibration", "calibration-test"
OVERLAY = "Research Ultra RPG current effective snapshot "
TRUNCATED = "Read research_principles effective for the complete current inventory"
COMPACT_SUMMARY = f"Historical record: the fixture froze its protocol under {POLICY}@2. Refresh policy before a governed decision."
GRAPH_QUERY = {"id": LOCAL_NODE, "mode": "ancestors", "depth": 2, "limit": 10}


def tool(domain, operation, *, key=None, **data):
    args = {"operation": operation, "data": data}
    if key is not None:
        args["key"] = key
    return {"rpg": "research_principles", "rkg": "research_graph"}[domain], args


def asset(install, domain, operation, data=None, *, expected=0):
    args = ("assets", domain, operation)
    if data is None:
        return install.command(*args, expected=expected)
    path = install.base / f"{install.work.name}-{domain}-{operation.replace(':', '-')}.json"
    write_json(path, data)
    return install.command(*args, str(path), expected=expected)


def answer(lane):
    return f"Research asset fixture finished {lane}."


def encoded_bytes(value):
    return len(json.dumps(value, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))


class Route:
    """The fixture chooses calls while native OMP supplies tool results and provider context."""

    def __init__(self):
        self.phases = {}
        self.results = {}
        self.prompts = {}
        self.requests = self.labels = self.compactions = 0
        self.compacting = False

    def phase(self, name, *calls, policy=None, summary=None, overflow=False):
        marker = f"RU_ASSETS_{name}"
        assert marker not in self.phases, marker
        self.phases[marker] = (calls, policy, summary, overflow)
        self.prompts[marker] = []
        return marker

    def record_policy(self, lane, body, inputs, policy, summary, overflow):
        blocks = [body.get("instructions") or "", *(text(item) for item in inputs if "content" in item)]
        assert all(PRIVATE_ROW not in block and "Unreleased excerpt 88FB" not in block for block in blocks), lane
        counts = [block.count(OVERLAY) for block in blocks]
        assert sum(counts) == 1, (lane, "missing or repeated policy overlay", counts, len(body.get("tools", [])),
                                  body.get("reasoning", {}).get("effort"))
        overlay_block = next(block[block.index(OVERLAY):] for block in blocks if OVERLAY in block)
        header, *lines = overlay_block.splitlines()
        header_match = re.fullmatch(re.escape(OVERLAY) + r"([a-f0-9]{16})\. Use current versions when past notes differ\.", header)
        assert header_match, header
        cards = [line for line in lines if line.startswith(("HARD ", "DEFAULT ", "GUIDANCE "))]
        current = [line for line in cards if line.split()[1].startswith(POLICY + "@")]
        expected = [] if policy is None else [f"HARD {POLICY}@{policy} [session] {summary}"]
        assert current == expected, (lane, current, expected)
        assert all(FULL_BODY not in line for line in cards), lane
        policy_bytes = len("\n".join((header, *cards)).encode("utf-8"))
        assert policy_bytes <= 5300 + len(cards), (lane, policy_bytes)
        assert (TRUNCATED in overlay_block) == overflow, (lane, "incorrect truncation marker")
        self.prompts[lane].append({"digest": header_match[1], "policy_bytes": policy_bytes,
                                   "request_json_bytes": encoded_bytes(body), "entries": len(cards)})

    def __call__(self, serial, body):
        assert serial <= 42, "native fixture request ceiling"
        self.requests = serial
        model = body["model"]
        assert model in MODELS, model
        if is_native_task_label(body):
            self.labels += 1
            return completion(serial, model, 3100).replace(b"Fixture acknowledged.", b"<title>Check inherited policy</title>")
        if self.compacting:
            self.compactions += 1
            assert self.compactions <= 4 and not body.get("tools"), "unexpected request in native compaction"
            return completion(serial, model, 3100).replace(b"Fixture acknowledged.", COMPACT_SUMMARY.encode("ascii"))

        inputs = body["input"]
        child_lane = "RU_ASSETS_CHILD"
        lanes = (child_lane,) if model == MODELS[1] else [lane for lane in self.phases if lane != child_lane]
        turn = next(((index, lane) for index in range(len(inputs) - 1, -1, -1)
                     if inputs[index].get("role") == "user" and "content" in inputs[index]
                     for lane in lanes if lane in text(inputs[index])), None)
        assert turn is not None, "unexpected native model request"
        index, lane = turn
        calls, policy, summary, overflow = self.phases[lane]
        for tool_name in ("research_principles", "research_graph"):
            [schema] = [schema for schema in body["tools"] if schema.get("name") == tool_name]
            assert {"operation", "data", "key"} <= schema["parameters"]["properties"].keys(), schema
        self.record_policy(lane, body, inputs, policy, summary, overflow)

        replies = [item["output"] for item in inputs[index + 1:] if item.get("type") == "function_call_output"]
        assert all(PRIVATE_ROW not in reply and "Unreleased excerpt 88FB" not in reply for reply in replies), lane
        assert len(replies) <= len(calls), (lane, len(replies))
        if len(replies) < len(calls):
            return tool_response(serial, model, *calls[len(replies)])
        assert lane not in self.results, (lane, "replayed completed model turn")
        self.results[lane] = replies
        return completion(serial, model, 3100).replace(b"Fixture acknowledged.", answer(lane).encode("ascii"))


def native_turn(install, terminal, session, route, lane):
    slash(terminal, lane)
    terminal.wait(lambda: recorded_answer(install, session, answer(lane)), answer(lane), timeout=25)
    return route.results[lane]


def proposal(session):
    return {"id": POLICY, "expected": 0, "title": TITLE, "summary": SUMMARY_1, "body": FULL_BODY,
            "scope": "session", "session": session, "level": "HARD"}


def approval(submission):
    return {"id": submission["id"], "expected": submission["head"], "version": submission["version"],
            "reason": "The operator checked this policy against the matched control."}


def exact_knowledge(result, node, version):
    assert (result["id"], result["version"]) == (node, version), result


def graph_detail(result):
    assert {(row["id"], row["version"]) for row in result["nodes"]} == {(LOCAL_NODE, 1), (SOURCE_NODE, 2)}, result
    [edge] = result["edges"]
    assert (edge["id"], edge["kind"], edge["source"], edge["source_version"], edge["target"], edge["target_version"]) == (
        EDGE, "derived_from", LOCAL_NODE, 1, SOURCE_NODE, 2), edge


def negative_detail(result, peer_project, evidence):
    exact_knowledge(result, LOCAL_NODE, 1)
    assert result["body"] == LOCAL_BODY and result["validation"] == "rejected", result
    [review] = result["reviews"]
    assert (review["project"], review["decision"], review["reason"]) == (peer_project, "reject", REVIEW_REASON), review
    [counterexample] = result["contributions"]
    assert counterexample["kind"] == "negative_result" and counterexample["project"] == peer_project, counterexample
    assert [(pin["id"], pin["version"], pin["stance"]) for pin in result["evidence"]] == [(*evidence, "supports")], result


def register_protocol_calls(evidence_node):
    return (
        project_tool("join"),
        project_tool("define", tasks=[{"id": TASK, "work": "Compare the matched controls under a changed calibration."}]),
        project_tool("science_question", id="calibration-rank", question="Does the calibration alter the rank?", scope="synthetic tables",
                     hypotheses=[{"id": "stable", "mechanism": "redundant support", "conditions": "matched control", "falsifier": "rank falls"},
                                 {"id": "drops", "mechanism": "sole support", "conditions": "matched control", "falsifier": "rank retained"}]),
        project_tool("science_experiment", id=PROTOCOL, task=TASK, question="calibration-rank", intervention="Mask one support column",
                     controls={"positive": "rank-one calibration", "negative": "exact zero calibration"}, stop="Check each frozen table once",
                     outcomes=["up", "down"], predictions={"stable": ["up"], "drops": ["down"]},
                     upper={"seconds": 2, "quota": 0, "gpu_seconds": 0}, knowledge=[evidence_node]),
    )


def experiment(install):
    [row] = db_rows(install.work / LEDGER, "SELECT id,body,digest FROM ru_experiments WHERE id=?", (PROTOCOL,))
    return row


def populate_overflow(install):
    policies = [{"id": f"fixture-boundary-{i:02d}", "expected": 0, "title": f"Calibration boundary {i}",
                 "summary": "可复现研究阶段边界对照可检验" * 8 + f" {i}", "body": FULL_BODY,
                 "scope": "project", "level": "GUIDANCE"} for i in range(18)]
    drafts = asset(install, "common", "batch", {"operations": [{"domain": "rpg", "operation": "propose", "data": row}
                                                              for row in policies]})["results"]
    approvals = asset(install, "common", "batch", {"operations": [{"domain": "rpg", "operation": "approve", "data": approval(row)}
                                                                 for row in drafts]})["results"]
    assert len(approvals) == len(policies), approvals
    return len(approvals)


def workbench(install, peer_project, evidence):
    argv = [*install.manager, "assets", "web", "--initial", "rkg"]
    proc = Popen(argv, cwd=install.work, env=install.env, stdin=DEVNULL, stdout=PIPE, stderr=PIPE)
    try:
        opened = Queue(maxsize=1)
        reader = Thread(target=lambda: opened.put(proc.stdout.readline(1024)), daemon=True)
        reader.start()
        try:
            ready = json.loads(opened.get(timeout=8))
        except Empty:
            raise AssertionError("Workbench did not publish a startup receipt") from None
        assert ready["ready"] is True, "Workbench did not report a ready listener"
        address = urlsplit(ready["url"])
        assert (address.scheme, address.hostname, address.path) == ("http", "127.0.0.1", "/") and address.port, "Expected a loopback workbench URL"
        [token] = parse_qs(address.fragment, strict_parsing=True)["token"]
        headers = {"Origin": f"http://127.0.0.1:{address.port}", "Content-Type": "application/json",
                   "X-Research-Assets-Token": token}
        with closing(HTTPConnection("127.0.0.1", address.port, timeout=5)) as client:
            def post(path, value, *, auth=True, status=200):
                sent_headers = headers if auth else {k: v for k, v in headers.items() if k != "X-Research-Assets-Token"}
                client.request("POST", path, json.dumps(value).encode("utf-8"), sent_headers)
                with client.getresponse() as response:
                    body = json.loads(response.read())
                    assert response.status == status, (path, response.status, body)
                    return body["result"] if status == 200 else body

            client.request("GET", "/")
            with client.getresponse() as page:
                assert page.status == 200 and b'id="tab-knowledge"' in page.read(), page.status
            detail = {"domain": "rkg", "operation": "get", "data": {"id": LOCAL_NODE, "version": 1}}
            assert set(post("/api", detail, auth=False, status=401)) == {"error"}
            assert post("/session", {})["initial"] == "rkg"
            negative_detail(post("/api", detail), peer_project, evidence)
            graph_detail(post("/api", {"domain": "rkg", "operation": "graph", "data": GRAPH_QUERY}))
            assert post("/stop", {}) == {"stopped": True}
        _, stderr = proc.communicate(timeout=6)
        assert proc.returncode == 0, stderr.decode("utf-8", "replace")[-600:]
    finally:
        if proc.poll() is None:
            run(["taskkill.exe", "/T", "/F", "/PID", str(proc.pid)], capture_output=True, timeout=5, check=False)
            if proc.poll() is None:
                proc.kill()
            proc.wait(timeout=5)
        proc.stdout.close()
        proc.stderr.close()


def verify(root, native, url, route):
    lead_checkout, peer_checkout = root / LEAD, root / PEER
    lead_checkout.mkdir()
    peer_checkout.mkdir()
    lead = Install(root / "install", native, lead_checkout, url, SOURCE)
    peer = copy(lead)
    peer.work = peer_checkout
    settings = json.loads(lead.settings.read_bytes())
    settings["compaction"].update(enabled=True, keepRecentTokens=2048, thresholdTokens=500_000)
    write_json(lead.settings, settings)
    for install, name in ((lead, LEAD), (peer, PEER)):
        assert install.command("network", "enroll", name) == {"project": name}
    lead_project = asset(lead, "common", "projects")["project"]
    peer_project = asset(peer, "common", "projects")["project"]
    assert lead_project != peer_project, (lead_project, peer_project)

    seed = asset(peer, "rkg", "create", {"id": SOURCE_NODE, "kind": "experiment_result", "title": f"Peer calibration {NEEDLE}",
                                        "summary": "Shared boundary measurement.", "body": SOURCE_BODY, "visibility": "global"})
    exact_knowledge(seed, SOURCE_NODE, 1)
    asset(peer, "rkg", "create", {"id": "peer-private-decoy", "kind": "experiment_result", "title": f"{NEEDLE} {PRIVATE_ROW}"})

    with lead.terminal("original") as (term, receipt):
        start = identity(term, receipt)
        session = start["session"]
        term.wait(lambda: db_rows(lead.profile / "collaboration.sqlite",
                                  "SELECT session FROM actors WHERE project=? AND session=? AND depth=0", (lead_project, session)),
                  "native main session registered in the independently enrolled project", timeout=8)
        before = route.phase("PROPOSAL", tool("rkg", "search", query=NEEDLE), tool("rkg", "get", id=SOURCE_NODE, version=1),
                             tool("rpg", "propose", key="fixture-propose", **proposal(session)),
                             tool("rpg", "approve", key="fixture-agent-approval", id=POLICY, expected=1, version=1, reason="Fixture denial."))
        before_search, denied, submitted, denied_approve = native_turn(lead, term, session, route, before)
        assert json.loads(before_search)["records"] == [] and "unavailable" in denied.lower(), (before_search, denied)
        assert "operator" in denied_approve.lower(), denied_approve
        proposal_result = json.loads(submitted)
        assert (proposal_result["id"], proposal_result["state"], proposal_result["pending"], proposal_result["current"]) == (
            POLICY, "proposed", 1, None), proposal_result
        assert asset(lead, "rpg", "effective", {"session": session})["principles"] == []
        first = asset(lead, "rpg", "approve", approval(proposal_result))
        assert (first["version"], first["current"], first["state"]) == (2, 2, "active"), first

        scopes = "knowledge,knowledge_contribute,knowledge_review,governance"
        assert lead.command("network", "grant", LEAD, PEER, "--scopes", scopes)["scopes"] == sorted(scopes.split(","))
        source = peer.work / SOURCE_FILE
        raw = SOURCE_TEXT.encode("utf-8")
        source.write_bytes(raw)
        reference = asset(peer, "rkg", "evidence:append", {"expected": 0, "audience": [LEAD], "source": {
            "kind": "local", "path": source.name, "sha256": sha256(raw).hexdigest(), "lines": [1, 1]}})
        assert (reference["version"], reference["project"], reference["status"]) == (1, peer_project, "verified"), reference
        evidence = [reference["id"], 1]
        released = asset(peer, "rkg", "revise", {"id": SOURCE_NODE, "expected": 1, "visibility": "shared", "audience": [LEAD],
                                                  "evidence": [evidence], "reason": "Release the scoped control."})
        exact_knowledge(released, SOURCE_NODE, 2)

        knowledge_ref = {"id": LOCAL_NODE, "version": 1}
        main = route.phase("ACTIVE", tool("rpg", "effective"), tool("rkg", "search", query=NEEDLE),
                           tool("rkg", "get", id=SOURCE_NODE, version=2), tool("rkg", "evidence:open", id=evidence[0], version=1),
                           tool("rkg", "create", key="fixture-create", id=LOCAL_NODE, kind="hypothesis", title=LOCAL_TITLE,
                                summary=LOCAL_BODY, body=LOCAL_BODY, visibility="shared", audience=[PEER], evidence=[evidence]),
                           tool("rkg", "edge", key="fixture-derive", action="create", id=EDGE, kind="derived_from", source=LOCAL_NODE,
                                source_version=1, target=SOURCE_NODE, target_version=2, reason="Derived from the scoped calibration.",
                                visibility="shared", audience=[PEER]),
                           *register_protocol_calls(knowledge_ref), policy=2, summary=SUMMARY_1)
        active, search, card, opened, created, linked, _join, _define, _question, frozen = map(
            json.loads, native_turn(lead, term, session, route, main))
        assert active["pins"] == [[POLICY, 2]] and route.prompts[main][0]["digest"] == active["digest"][:16], active
        [found] = search["records"]
        exact_knowledge(found, SOURCE_NODE, 2)
        exact_knowledge(card, SOURCE_NODE, 2)
        assert card["body"] == SOURCE_BODY and card["project"] == peer_project, card
        assert (opened["id"], opened["project"], opened["verification"]["integrity"], opened["verification"]["review"]) == (
            evidence[0], peer_project, "verified", "unreviewed"), opened
        assert "text" not in opened and "path" not in opened["source"], opened
        exact_knowledge(created, LOCAL_NODE, 1)
        assert created["origin_session"] == session and created["validation"] == "unverified", created
        exact_knowledge(linked, EDGE, 1)
        assert (linked["kind"], linked["source_version"], linked["target_version"]) == ("derived_from", 1, 2), linked
        saved = experiment(lead)
        assert saved["digest"] == frozen["protocol"] and json.loads(saved["body"])["rpg"] == frozen["rpg"]
        assert frozen["rpg"] == {"digest": active["digest"], "versions": [[POLICY, 2]], "knowledge": [knowledge_ref], "session": session}, frozen

        child = route.phase("CHILD", tool("rpg", "effective"), policy=2, summary=SUMMARY_1)
        delegate = route.phase("DELEGATE", spawn("AssetChild", "research-challenger", child), ("wait", {}), policy=2, summary=SUMMARY_1)
        _, waited = native_turn(lead, term, session, route, delegate)
        assert answer(child) in waited, waited
        [inherited] = map(json.loads, route.results[child])
        assert inherited["digest"] == active["digest"] and inherited["pins"] == [[POLICY, 2]], inherited

        with lead.terminal("unrelated-root") as (other, other_receipt):
            unrelated = identity(other, other_receipt)["session"]
            assert unrelated != session
            same_project = route.phase("UNRELATED_ROOT", tool("rpg", "effective"))
            [other_policy] = map(json.loads, native_turn(lead, other, unrelated, route, same_project))
            assert other_policy["principles"] == [], other_policy

        review_args = {"id": LOCAL_NODE, "expected": 1, "decision": "reject", "reason": REVIEW_REASON}
        with peer.terminal("independent") as (other, other_receipt):
            reviewer = identity(other, other_receipt)
            assert reviewer["session"] != session and term.pty.pid != other.pty.pid
            review = route.phase("PEER", tool("rpg", "effective"),
                                 tool("rkg", "contribute", key="fixture-negative", id=LOCAL_NODE, expected=1,
                                      kind="negative_result", body="Weights (3, 2) break the bound.", evidence=[evidence]),
                                 tool("rkg", "review", key="fixture-agent-review", **review_args))
            peer_policy, contribution, denied_review = native_turn(peer, other, reviewer["session"], route, review)
            assert json.loads(peer_policy)["principles"] == [] and "operator" in denied_review.lower(), (peer_policy, denied_review)
            assert json.loads(contribution)["project"] == peer_project, contribution
        denied_promotion = asset(peer, "rkg", "review", {**review_args, "decision": "approve"}, expected=2)
        assert "approved scientific evidence" in denied_promotion, denied_promotion
        negative_detail(asset(peer, "rkg", "review", review_args), peer_project, evidence)
        review_detail = route.phase("GRAPH", tool("rkg", "get", **knowledge_ref), tool("rkg", "graph", **GRAPH_QUERY),
                                    policy=2, summary=SUMMARY_1)
        detail, topology = map(json.loads, native_turn(lead, term, session, route, review_detail))
        negative_detail(detail, peer_project, evidence)
        graph_detail(topology)
        count = route.requests
        slash(term, "/research rkg", "RKG · Research knowledge graph")
        term.see(LOCAL_TITLE, timeout=8)
        term.type("q")
        term.see(f"RU {lead.release}", timeout=5)
        assert route.requests == count, "native graph browsing triggered inference"

    journal = root_journal(lead, session)
    original = journal.read_bytes()
    second_draft = asset(lead, "rpg", "revise", {"id": POLICY, "expected": 2, "changes": {"summary": SUMMARY_2}})
    assert (second_draft["version"], second_draft["current"], second_draft["pending"]) == (3, 2, 3), second_draft
    assert asset(lead, "rpg", "effective", {"session": session})["pins"] == [[POLICY, 2]]
    second = asset(lead, "rpg", "approve", approval(second_draft))
    assert (second["version"], second["current"]) == (4, 4), second

    count = route.requests
    with lead.terminal("resumed", session=journal) as (term, receipt):
        assert identity(term, receipt)["session"] == session
        assert route.requests == count, "resuming a journal replayed model requests"
        resumed = route.phase("RESUMED", policy=4, summary=SUMMARY_2)
        native_turn(lead, term, session, route, resumed)
        assert journal.read_bytes().startswith(original), "resume rewrote the original journal"
        paused = asset(lead, "rpg", "state", {"id": POLICY, "expected": 4, "state": "paused", "reason": "Pause before compaction."})
        assert (paused["version"], paused["state"]) == (5, "paused"), paused

        route.compacting = True
        try:
            slash(term, "/compact")
            term.wait(lambda: route.compactions and any(json.loads(line)["type"] == "compaction" and
                                                        COMPACT_SUMMARY.encode("ascii") in line
                                                        for line in journal.read_bytes().splitlines(keepends=True) if line.endswith(b"\n")),
                      "real native compaction was recorded", timeout=20)
        finally:
            route.compacting = False
        compacted = route.phase("COMPACTED_WHILE_PAUSED", tool("rpg", "effective"))
        [policy] = map(json.loads, native_turn(lead, term, session, route, compacted))
        assert policy["principles"] == [] and policy["digest"][:16] == route.prompts[compacted][0]["digest"], policy
        assert route.prompts[resumed][0]["digest"] != route.prompts[compacted][0]["digest"]

        retired = asset(lead, "rpg", "state", {"id": POLICY, "expected": 5, "state": "deleted", "reason": "The fixture is complete."})
        assert (retired["version"], retired["state"]) == (6, "deleted"), retired
        removed = route.phase("DELETED", tool("rpg", "effective"))
        [now] = map(json.loads, native_turn(lead, term, session, route, removed))
        assert now["principles"] == [] and now["digest"][:16] == route.prompts[removed][0]["digest"], now
        assert experiment(lead) == saved, "mutable policy or graph review rewrote the frozen experiment"

        inventory = populate_overflow(lead)
        bounded = route.phase("BOUNDED", overflow=True)
        native_turn(lead, term, session, route, bounded)
        assert 0 < route.prompts[bounded][0]["entries"] < inventory

    history = json.dumps(records(journal), ensure_ascii=False)
    assert OVERLAY not in history and "research-ultra:current-principles:v1" not in history, "ephemeral overlay persisted"
    assert SUMMARY_2 not in history, "operator policy update leaked into native history"
    assert route.prompts[before][0]["policy_bytes"] < route.prompts[main][0]["policy_bytes"]
    assert route.prompts[removed][0]["policy_bytes"] < route.prompts[resumed][0]["policy_bytes"]
    workbench(lead, peer_project, evidence)
    return {"release": lead.release, "projects": [lead_project, peer_project], "loopback_requests": route.requests,
            "native_task_labels": route.labels, "native_compactions": route.compactions, "external_model_requests": 0,
            "frozen_protocol": saved["digest"], "frozen_principles": frozen["rpg"], "negative_graph_review": LOCAL_NODE,
            "cross_project_evidence": evidence, "graph_workbench_checked": True, "prompt_payloads": route.prompts}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--native", type=Path, default=Path.home() / ".bun/bin/omp.exe")
    parser.add_argument("--receipt", type=Path, help="Write the measured prompt and asset receipt as JSON")
    args = parser.parse_args()
    if os.name != "nt":
        parser.error("this acceptance gate requires Windows ConPTY")
    native = args.native.resolve(strict=True)
    route = Route()
    with TemporaryDirectory(prefix="ru-native-assets-", ignore_cleanup_errors=True) as directory, responses(route) as (url, failures):
        try:
            report = verify(Path(directory).resolve(), native, url, route)
        except AssertionError as error:
            if failures:
                raise AssertionError(f"{error}\nLoopback response errors: {failures}") from None
            raise
        assert not failures, failures
    if args.receipt:
        write_json(args.receipt, report)
    print(json.dumps(report, ensure_ascii=True, sort_keys=True))


if __name__ == "__main__":
    main()
