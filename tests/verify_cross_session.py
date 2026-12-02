"""Windows ConPTY gate for two independent OMP processes using a non-forwarding loopback route."""

import argparse
from contextlib import closing
from copy import copy
from fractions import Fraction
from hashlib import file_digest
import json
import os
from pathlib import Path
import signal
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
from threading import Event
from time import monotonic
import zipfile

from verify_carry import completion, text
from verify_research_project import tool_response
from verify_unified_todo import (Install, LEDGER, MODELS, SOURCE, db_rows, identity, project_tool, recorded_answer, responses,
                                 root_journal, screen, slash, snapshot, write_json)

LEAD = "Ask the LVCN agent to independently check the difference in these group C counts: 202 391 120 205."
PEER = "RU_XSESSION_PEER_3651"
RESUME = "RU_XSESSION_RESUME_76CA"
LOCAL_LEAD = "Send the control question to the second local research session. RU_LOCAL_LEAD_19C3"
LOCAL_PEER = "RU_LOCAL_PEER_08B1"
LOCAL_SENT = "Committed a message in the default project scope."
LOCAL_READ = "Opened the default project message."
LOCAL_MESSAGE = "Same-project handoff 619E."
DONE = "Committed the scoped request."
CHECKED = "Verified and bound local work."
RECOVERED = "Recovered the exact durable handoff."
COUNTS = "Berkeley C counts: 202 391 120 205"
PERSISTENT = "Research handoff 813DF: retain the matched negative control."
START = "RU_XSESSION_START_DORMANT_1C52"
STARTED = "Observed the ready target native session."
CLAIM = "RU_XSESSION_CLAIM_DORMANT_3825"
CLAIMED = "Claimed the delegated control in the exact target session."
BASELINE_DIGEST = "59918228ed69f48393c2a75f6776ff5c736815f5cf4631c6e40a9557f1f48779"
MIXED_BASELINE_DIGEST = "6478b3237e7d2794a85725ea8caf33ce190078cd21612e79d82f1dc16687b861"
FROZEN_GOAL_TRAILER = "\n\n[Research Ultra frozen goal]\n"
GOAL_REF = {"id": "group-c-pooling", "revision": 1}
GOAL_TITLE = "Check whether group C can be pooled"
GOAL_CRITERION = "Compute stratified and pooled differences from the same four counts."


def check_goal(envelope):
    goal = envelope["goal"]
    expected = {**GOAL_REF, "title": GOAL_TITLE, "criterion": GOAL_CRITERION}
    assert {key: goal[key] for key in expected} == expected, goal


def network(operation, **data):
    return "research_network", {"operation": operation, "data": data}


class Route:
    def __init__(self):
        self.calls = []
        self.waiting = Event()
        self.ids = {}
        self.local_peer_session = None
        self.launch = None
        self.launched = None
        self.window = None
        self.window_hints = set()
        self.gap = Fraction(-1102, 38545)

    def lead(self, entries):
        match len(entries):
            case 0:
                return project_tool("join")
            case 1:
                assert self.waiting.wait(10)
                return network("contact", project="LVCN", key="berkeley-counts", text=COUNTS)
            case 2:
                contact = entries[-1]
                assert contact["state"] == "sent" and contact["authorization"] == "approved", contact
                self.ids["project_contact"], self.ids["counts"] = contact["request"], contact["message"]
                return network("wait", replyTo=contact["message"], seconds=10)
            case 3:
                assert entries[-1]["status"] == "ready", entries[-1]
                return network("inbox", message=entries[-1]["messages"][0])
            case 4:
                message = entries[-1]["message"]
                self.ids["peer"], self.ids["lead"] = message["sender"], message["recipients"][0]
                assert message["reply_to"] == self.ids["counts"] and Fraction(message["body"]) == self.gap
                return network("request", to=message["sender"], key="contrast-estimands", question="Can the group C result be pooled?",
                               context="Use a separate estimand and integer cross-products.", deliverable="A matched comparison",
                               acceptance="Independently calculate the stratified and pooled values.", goal=GOAL_REF)
            case 5:
                assert entries[-1]["state"] == "offered"
                self.ids["request"] = entries[-1]["request"]
                return None
        raise AssertionError(entries)

    def peer(self, entries):
        match len(entries):
            case 0:
                return project_tool("join")
            case 1:
                self.waiting.set()
                return network("wait", kind="message", seconds=12)
            case 2:
                assert entries[1]["status"] == "ready", entries[1]
                return network("inbox", message=entries[1]["messages"][0])
            case 3:
                message = entries[2]["message"]
                a, b, c, d = map(int, message["body"].split(": ")[1].split())
                gap = Fraction(a, a+b)-Fraction(c, c+d)
                assert gap == self.gap
                return network("send", to=message["sender"], key="difference", text=str(gap), replyTo=message["id"], topic="falsification")
            case 4:
                return network("wait", kind="request", seconds=12)
            case 5:
                assert entries[-1]["status"] == "ready", entries[-1]
                return network("inbox", request=entries[-1]["requests"][0])
            case 6:
                item = entries[-1]["request"]
                assert item["question"] == "Can the group C result be pooled?"
                check_goal(item)
                return network("respond", request=item["id"], revision=item["revision"], response="accept")
            case 7:
                assert entries[-1]["state"] == "accepted"
                return project_tool("define", tasks=[{"id": "stratified-control", "work": "Independently recompute the stratified and pooled values.",
                                                      "fromNetwork": entries[2]["message"]["id"]}])
            case 8:
                item = entries[5]["request"]
                return network("bind", request=item["id"], revision=item["revision"], task="stratified-control", taskRevision=1)
            case 9:
                assert entries[-1]["task"] == "stratified-control" and entries[-1]["state"] == "in_progress"
                return network("ack", events=[*entries[1]["notices"], *entries[4]["notices"]])
            case 10:
                assert len(entries[-1]["acked"]) == 2
                return None
        raise AssertionError(entries)

    def resume(self, entries):
        match len(entries):
            case 0:
                return network("wait", kind="message", seconds=0)
            case 1:
                assert entries[0]["messages"] == [self.ids["persistent"]]
                return network("inbox", message=entries[0]["messages"][0])
            case 2:
                assert entries[-1]["message"]["body"] == PERSISTENT
                check_goal(entries[-1]["message"])
                return None
        raise AssertionError(entries)

    def local_lead(self, entries):
        match len(entries):
            case 0:
                return project_tool("join")
            case 1:
                return network("discover")
            case 2:
                listing = entries[-1]
                assert listing["projects"] == [listing["project"]], listing
                [peer] = [actor for actor in listing["actors"] if actor["session"] == self.local_peer_session]
                return network("send", to=peer["id"], key="default-scope", text=LOCAL_MESSAGE, goal=GOAL_REF)
            case 3:
                self.ids["local_message"] = entries[-1]["message"]
                return None
        raise AssertionError(entries)

    def local_peer(self, entries):
        if not entries:
            return network("inbox", message=self.ids["local_message"])
        assert len(entries) == 1 and entries[0]["message"]["body"] == LOCAL_MESSAGE, entries
        check_goal(entries[0]["message"])

    def start_native(self, entries):
        if not entries:
            return network("start_session", **self.launch)
        [receipt] = entries
        assert receipt["state"] == "ready" and receipt["target_project"] == "standby", receipt
        assert receipt["delegation_state"] == "sent", receipt
        self.launched = receipt

    def claim_native(self, entries):
        if not entries:
            return project_tool("join")
        if len(entries) == 1:
            return project_tool("claim", task="standby-control")
        assert len(entries) == 2 and entries[-1]["fence"], entries

    def __call__(self, serial, body):
        assert serial <= 33 and body["model"] == MODELS[0]
        inputs = body["input"]
        if len(inputs) == 1 and not body.get("tools") and body.get("reasoning", {}).get("effort") == "low":
            prompt = text(inputs[0])
            if prompt.startswith("Compress into one routing hint of at most 12 words:"):
                assert self.window is not None, "a readiness probe requested inference"
                bank, receipt = self.window
                assert db_rows(bank, "SELECT 1 FROM events WHERE kind='session_launch_opened' AND subject=?", (receipt,)), receipt
                skill = next((name for name in ("research-ultra", "research-harness") if f"\nSkill: {name}\n" in prompt), None)
                assert skill and skill not in self.window_hints, skill
                self.window_hints.add(skill)
                return completion(serial, body["model"], 2400).replace(b"Fixture acknowledged.", b"Read installed research guides and evidence procedures.")
        matched = next(((i, lane) for i in range(len(inputs) - 1, -1, -1)
                        for lane in (LEAD, PEER, RESUME, LOCAL_LEAD, LOCAL_PEER, START, CLAIM)
                        if inputs[i].get("role") in {"user", "developer"} and "content" in inputs[i] and lane in text(inputs[i])), None)
        assert matched is not None, [(item.get("role"), text(item)[-320:]) for item in inputs
                                     if item.get("role") == "user" and "content" in item]
        index, lane = matched
        values = [json.loads(item["output"]) for item in inputs[index+1:] if item.get("type") == "function_call_output"]
        if lane == LEAD and not values:
            [definition] = [item for item in body["tools"] if item.get("name") == "research_network"]
            assert "contact {project,text,key}" in definition["description"], definition
            assert "contact" in definition["parameters"]["properties"]["operation"]["enum"], definition
        if lane == START and not values:
            [definition] = [item for item in body["tools"] if item.get("name") == "research_network"]
            assert {"start_session", "resume_session", "session_status"} <= set(definition["parameters"]["properties"]["operation"]["enum"])
        assert not any("error" in value for value in values), values
        self.calls.append((lane, len(json.dumps(body))))
        function, answer = {LEAD: (self.lead, DONE), PEER: (self.peer, CHECKED), RESUME: (self.resume, RECOVERED),
                            LOCAL_LEAD: (self.local_lead, LOCAL_SENT), LOCAL_PEER: (self.local_peer, LOCAL_READ),
                            START: (self.start_native, STARTED), CLAIM: (self.claim_native, CLAIMED)}[lane]
        action = function(values)
        return tool_response(serial, body["model"], *action) if action else completion(serial, body["model"], 3100).replace(
            b"Fixture acknowledged.", answer.encode("ascii"))


def native_origin(current):
    return current | {"root": current["session"], "role": "main", "depth": 0}


def original_network(installation, baseline, channel, origin, action, *, code=0, **data):
    driver = baseline / "assets/agent/research-ultra/research_network.py"
    result = subprocess.run([sys.executable, "-B", str(driver), "--db", str(installation.profile / "collaboration.sqlite"),
                             "--project", str(installation.work), "--knowledge", str(installation.profile / "knowledge.sqlite"), channel],
                            cwd=installation.work, env=installation.env, timeout=8, encoding="utf-8", capture_output=True,
                            input=json.dumps({"origin": origin, "action": action, "data": data}))
    assert result.returncode == code, (action, data, result.returncode, result.stderr, result.stdout)
    return json.loads(result.stdout) if code == 0 else result.stderr

def doctor_with_stable_protocol(install):
    fixture = install.settings.read_bytes()
    settings = json.loads(fixture)
    for fork in ("advisor", "memory"):
        settings.pop(fork, None)
    try:
        write_json(install.settings, settings)
        return install.command("doctor")
    finally:
        install.settings.write_bytes(fixture)


def verify_default_scope(install, route, artifacts, panels):
    bank = install.profile / "collaboration.sqlite"
    assert not bank.exists() and not any(install.profile.glob("impact-*.sqlite"))
    created = install.command("tasks", "goal", "create", request={"id": GOAL_REF["id"], "key": "group-c-pooling-start",
                                                                    "title": GOAL_TITLE, "criterion": GOAL_CRITERION})
    assert created == GOAL_REF, created
    with install.terminal("local-sender") as (lead, lead_receipt), install.terminal("local-recipient") as (peer, peer_receipt):
        lead_id = identity(lead, lead_receipt)
        peer_id = identity(peer, peer_receipt)
        route.local_peer_session = peer_id["session"]
        lead.wait(lambda: len(db_rows(bank, "SELECT id FROM actors WHERE session IN (?,?)",
                                     (lead_id["session"], peer_id["session"]))) == 2, "default-scope actors")
        lead.type(LOCAL_LEAD + "\r")
        lead.wait(lambda: recorded_answer(install, lead_id["session"], LOCAL_SENT), LOCAL_SENT, timeout=12)
        peer.type(LOCAL_PEER + "\r")
        peer.wait(lambda: recorded_answer(install, peer_id["session"], LOCAL_READ), LOCAL_READ, timeout=12)
        assert db_rows(bank, "SELECT a,b FROM grants") == []
        before = snapshot(peer, peer_receipt)
        slash(peer, "/research network", "Conversations")
        peer.type("j")
        peer.type("d")
        peer.see(LOCAL_MESSAGE, timeout=6)
        if artifacts:
            panels["local-network"] = screen(peer, artifacts, "local-network")
        peer.type("q")
        assert snapshot(peer, peer_receipt) == before
        events = install.command("impact", "query", "--session", lead_id["session"], "--module", "agent")["events"]
        assert any(event["phase"] == "registered" and event["source"] == "native" for event in events), events
    install.command("impact", "sync")
    location = f"network:{route.ids['local_message']}"
    events = install.command("impact", "query", "--source", "network")["events"]
    assert any(event["locator"] == location for event in events), events
    assert install.command("network", "enroll", "donor") == {"project": "donor"}
    request = {"origin": native_origin(peer_id), "action": "inbox", "data": {"message": route.ids["local_message"]}}
    opened = install.command("network", "actor", request=request)["message"]
    assert (opened["body"], opened["sender_project"]) == (LOCAL_MESSAGE, "donor"), opened
    install.command("impact", "sync")
    current = install.command("impact", "query", "--project-id", "donor", "--source", "network")
    assert current["project"] == "donor" and any(event["locator"] == location for event in current["events"]), current


def verify_authorization(install, lead, lead_id, other, peer_id, route, artifacts, panels):
    bank = install.profile / "collaboration.sqlite"
    calls = len(route.calls)
    slash(other, "/network-access", f"This session ID: {peer_id['session']}")
    lead.wait(lambda: len(db_rows(bank, "SELECT id FROM actors WHERE session IN (?,?)",
                                 (lead_id["session"], peer_id["session"]))) == 2, "both main sessions registered")
    assert not db_rows(bank, "SELECT scopes FROM grants")

    def offer(scopes=""):
        slash(lead, f"/network-access {peer_id['session']}" + (f" {scopes}" if scopes else ""))
        other.see("Cross-project authorization #", timeout=8)
        stamp = monotonic()
        [row] = db_rows(bank, "SELECT id,state FROM access_requests ORDER BY id DESC LIMIT 1")
        assert row["state"] == "pending", row
        other.see(f"Cross-project authorization #{row['id']}")
        other.see("Requested by project donor")
        other.see(lead_id["session"])
        other.see("[Y] Approve")
        other.see("Stays pending after")
        assert "Cross-project authorization #" not in lead.visible
        return row["id"], stamp

    draft = "retained grant draft"
    other.type(draft)
    other.see(draft)
    denied, _ = offer()
    if artifacts:
        panels["authorization"] = screen(other, artifacts, "authorization")
    other.type("n")
    other.see(f"Authorization #{denied}: denied")
    other.see(draft)
    other.type("\x7f" * len(draft))
    other.wait(lambda: draft not in other.visible, "clear preserved draft without sending it")
    assert not db_rows(bank, "SELECT scopes FROM grants")
    slash(lead, f"/network-access status {denied}", f"Authorization #{denied}: denied")

    approved, _ = offer("delegation,message,team,knowledge")
    other.type("Y")
    other.see(f"Authorization #{approved}: approved")
    [grant] = db_rows(bank, "SELECT scopes FROM grants")
    assert json.loads(grant["scopes"]) == ["delegation", "knowledge", "message", "team"], grant

    timed, shown = offer("impact")
    other.see("Project permissions for both sides: impact")
    [grant] = db_rows(bank, "SELECT scopes FROM grants")
    assert "impact" not in json.loads(grant["scopes"]), grant
    other.see(f"Authorization #{timed}: pending", timeout=34)
    elapsed = monotonic() - shown
    assert 29.5 <= elapsed <= 34, elapsed
    [grant] = db_rows(bank, "SELECT scopes FROM grants")
    assert json.loads(grant["scopes"]) == ["delegation", "knowledge", "message", "team"], grant
    [timeout] = db_rows(bank, "SELECT state,decision FROM access_requests WHERE id=?", (timed,))
    assert timeout == {"state": "pending", "decision": None}, timeout
    slash(other, "/network-access pending", "[Y] Approve")
    other.type("y")
    other.see(f"Authorization #{timed}: approved")
    decisions = [json.loads(row["data"]) for row in db_rows(bank, "SELECT data FROM events WHERE kind='access_decided' ORDER BY seq")]
    assert decisions == [{"answer": "no", "state": "denied"}, {"answer": "yes", "state": "approved"},
                         {"answer": "yes", "state": "approved"}], decisions
    assert len(route.calls) == calls
    return {"denied": denied, "approved": approved, "timeout": timed, "elapsed_ms": round(elapsed * 1000, 2), "model_requests": 0}


def verify_session_launch(install, lead, origin, route, mixed):
    target = copy(install)
    target.work = install.work.with_name("DS-Standby")
    target.work.mkdir()
    assert target.command("network", "enroll", "standby") == {"project": "standby"}
    bank = install.profile / "collaboration.sqlite"

    def network_actor(work, identity, operation, *, code=0, **data):
        return work.command("network", "actor", request={"origin": identity, "action": operation, "data": data}, expected=code)

    def sender(operation, *, code=0, **data):
        return network_actor(install, origin, operation, code=code, **data)

    def open_args(receipt):
        return {key: receipt[key] for key in ("receipt", "project", "session", "branch")}

    def open_window(receipt, *, code=0, **changes):
        return install.command("network", "session-ui", request={"origin": origin, "action": "open",
                               "data": open_args(receipt) | changes}, expected=code)

    def select_receipt(receipt):
        slash(lead, "/research network")
        lead.see("z open ready session", timeout=8)
        lead.type("/")
        lead.type(f"sessions:{receipt['receipt']}")
        lead.type("\r")
        lead.see(f"{receipt['receipt']} · {receipt['state']}", timeout=8)
        lead.type("j")

    configured = install.command("network", "inspect")["project_id"]
    install.command("network", "grant", configured, "standby", "--scopes", "discover,message,delegation")
    assert sender("contact", project="standby", key="contact-dormant", text="Check the frozen control.")["state"] == "session_unavailable"
    install.collab(origin, "define", tasks=[
        {"id": "launch-control", "work": "Freeze the target control subtree.", "group": True},
        {"id": "launch-phase", "work": "Verify the comparison methodology.", "group": True, "parent": "launch-control"},
        {"id": "launch-leaf", "work": "Verify the frozen control in the target checkout.", "parent": "launch-phase"},
    ])
    install.collab(origin, "revise", task="launch-leaf", expected=1, reason="Pin the four source cells.",
                   changes={"work": "Recompute the control from the four source cells."})
    route.launch = {"project": "standby", "key": "one-native-start", "delegation": {
        "task": "launch-control", "revision": 1, "question": "Is the control reproducible?", "context": "Use the released control only.",
        "deliverable": "An independent calculation", "acceptance": "The exact difference is stated.", "resources": {"agent": 1}}}
    before = len(route.calls)
    pending = sender("start_session", **route.launch)
    assert pending["state"] == "pending" and pending["scope"] == "session_start", pending
    assert db_rows(bank, "SELECT session FROM actors WHERE project='standby'") == []
    changed = route.launch | {"delegation": route.launch["delegation"] | {"resources": {"agent": 2}}}
    assert "another operation" in sender("start_session", code=2, **changed)
    target.command("network", "session-grant", configured, "--scope", "session_start")
    slash(lead, START)
    lead.wait(lambda: recorded_answer(install, origin["session"], STARTED), STARTED, timeout=18)
    receipt = route.launched
    assert len(route.calls) - before == 2, route.calls[before:]
    assert receipt["receipt"] == pending["receipt"] and Path(receipt["checkout"]) == target.work, receipt
    before = len(route.calls)
    assert sender("start_session", **route.launch) == receipt
    assert sender("session_status", receipt=receipt["receipt"]) == receipt
    [actor] = db_rows(bank, "SELECT session,native FROM actors WHERE project='standby'")
    assert actor["session"] == receipt["session"], actor
    journal = root_journal(target, receipt["session"])
    saved = journal.read_bytes()
    entries = [json.loads(line) for line in saved.splitlines()]
    [header] = [entry for entry in entries if entry["type"] == "session"]
    assert header["version"] == 3 and Path(header["cwd"]) == target.work and header["id"] == receipt["session"], header
    assert all(entry["type"] != "message" for entry in entries), entries
    recipient = native_origin(actor)
    request = network_actor(target, recipient, "inbox", request=receipt["delegation"])["request"]
    assert request["subtree"] == {"project": configured, "task": "launch-control", "revision": 1,
                                  "leaves": [{"task": "launch-leaf", "revision": 2}], "resources": {"agent": 1}}, request
    assert request["acceptance"] == route.launch["delegation"]["acceptance"], request
    historical = original_network(target, mixed, "actor", recipient, "inbox", request=request["id"])["request"]
    assert historical["id"] == request["id"] and historical["acceptance"] == request["acceptance"] and historical["subtree"] == request["subtree"]
    assert network_actor(target, recipient, "respond", request=request["id"], revision=1, response="accept")["state"] == "accepted"
    target.collab(recipient, "join")
    target.collab(recipient, "define", tasks=[
        {"id": "standby-control", "work": "Recompute the exact source control."},
        {"id": "standby-extra", "work": "Carry out an additional reconstruction."},
        {"id": "standby-over-limit", "work": "Recompute alongside a separate predecessor.",
         "deps": [{"task": "standby-extra", "require": "execution"}]},
    ])
    assert "exceeds the delegated resource envelope" in network_actor(
        target, recipient, "bind", code=2, request=request["id"], revision=1, task="standby-over-limit", taskRevision=1)
    assert db_rows(target.work / LEDGER, "SELECT name FROM sqlite_schema WHERE name='ru_network_tasks'") == []
    unchanged = network_actor(target, recipient, "inbox", request=request["id"])["request"]
    assert unchanged["state"] == "accepted" and unchanged["binding"] is None, unchanged
    assert network_actor(target, recipient, "bind", request=request["id"], revision=1, task="standby-control", taskRevision=1)["state"] == "in_progress"

    def source_edges(acceptance):
        observed = []
        for name, revision in (("launch-control", 1), ("launch-leaf", 2)):
            [edge] = sender("work_delegations", task=name)["edges"]
            view = edge["request"]
            assert edge["side"] == "source" and edge["revision"] == revision and edge["acceptance"] == acceptance, edge
            assert view["id"] == request["id"] and view["revision"] == 1, view
            assert view["binding"] == {"project": "standby", "task": "standby-control", "revision": 1}, view
            observed.append({"source_task": name, "source_revision": revision, "request": view["id"],
                             "request_revision": view["revision"], "target": view["binding"], "state": view["state"],
                             "acceptance": edge["acceptance"], "delivery": view["delivery"], "review": view["review"]})
        assert not sender("work_delegations", task="launch-phase")["edges"]
        return observed

    assert source_edges(None)[0]["state"] == "in_progress"
    retry = {"project": "standby", "session": receipt["session"], "branch": receipt["branch"], "key": "resume-exact"}
    resume = sender("resume_session", **retry)
    assert resume["state"] == "pending" and resume["scope"] == "session_resume", resume
    target.command("network", "session-grant", configured, "--scope", "session_resume")
    assert "saved branch tip" in sender("resume_session", code=2, **(retry | {"key": "wrong-branch", "branch": "wrong-leaf"}))
    for changes, reason in (({"cwd": str(install.work)}, "checkout changed"), ({"version": 99}, "unsupported native journal version")):
        lines = saved.splitlines(keepends=True)
        index = next(i for i, line in enumerate(lines) if json.loads(line)["type"] == "session")
        lines[index] = (json.dumps(header | changes) + "\n").encode()
        try:
            journal.write_bytes(b"".join(lines))
            assert reason in sender("resume_session", code=2, **(retry | {"key": reason}))
        finally:
            journal.write_bytes(saved)
    with target.terminal("standby-held", session=journal) as (term, source):
        assert identity(term, source)["session"] == receipt["session"]
        held = sender("resume_session", **retry)
        assert held["state"] == "already_attached" and held["receipt"] == resume["receipt"], held
        assert root_journal(target, held["session"]) == journal
        assert "held or its ownership" in open_window(receipt, code=2)
        assert "exact current ready" in open_window(receipt, code=2, branch="wrong-leaf")
        slash(term, CLAIM)
        term.wait(lambda: recorded_answer(target, receipt["session"], CLAIMED), CLAIMED, timeout=10)
    assert [lane for lane, _ in route.calls[before:]] == [CLAIM] * 3
    before = len(route.calls)
    final_entry = json.loads(journal.read_bytes().splitlines()[-1])
    branch = None if final_entry["type"] == "session" else final_entry.get("activeLeafId", final_entry.get("id"))
    if branch != retry["branch"]:
        retry = retry | {"key": "resume-current-branch", "branch": branch}
    reopened = sender("resume_session", **retry)
    assert reopened["state"] == "ready" and reopened["session"] == receipt["session"] and reopened["branch"] == branch, reopened
    assert reopened["context"]["active_tasks"] == 1, reopened
    assert root_journal(target, reopened["session"]) == journal
    if reopened["branch"] != receipt["branch"]:
        assert "saved branch tip" in open_window(receipt, code=2)
    select_receipt(reopened)
    route.window = (bank, reopened["receipt"])
    lead.type("z")
    opening_sql = "SELECT seq,data FROM events WHERE kind='session_launch_opening' AND subject=?"
    opened_sql = "SELECT kind,data FROM events WHERE kind IN ('session_launch_opened','session_launch_open_failed') AND subject=?"
    lead.wait(lambda: db_rows(bank, opening_sql, (reopened["receipt"],)), "native ready-row launch", timeout=18)
    [admission] = db_rows(bank, opening_sql, (reopened["receipt"],))
    pid = json.loads(admission["data"])["launcher_pid"]
    try:
        lead.wait(lambda: db_rows(bank, opened_sql, (reopened["receipt"],)), "native ready-row opening", timeout=12)
        [row] = db_rows(bank, opened_sql, (reopened["receipt"],))
        assert row["kind"] == "session_launch_opened", json.loads(row["data"])
        opened = json.loads(row["data"])
        pid = opened["pid"]
        assert type(pid) is int and pid > 0 and opened["opening"] == admission["seq"], opened
        assert (Path(opened["checkout"]), opened["session"], opened["branch"]) == (target.work, reopened["session"], branch), opened
        assert "held or its ownership" in open_window(reopened, code=2)
    finally:
        try:
            os.kill(pid, signal.SIGTERM)
        except OSError as error:
            if not isinstance(error, ProcessLookupError) and getattr(error, "winerror", None) != 87:
                raise
        route.window = None
        lead.type("q")
    [claim] = db_rows(target.work / LEDGER, "SELECT fence FROM ru_assignments WHERE task='standby-control'")
    target.collab(recipient, "finish", task="standby-control", fence=claim["fence"], result=f"The exact difference is {route.gap}.")
    delivered = network_actor(target, recipient, "deliver", request=request["id"], revision=1)
    source_delivery = source_edges("pending")
    assert all(edge["delivery"] == delivered["completion"] and edge["review"] is None for edge in source_delivery), source_delivery
    (target.work / "independent.txt").write_text(f"Independent rational recomputation: {route.gap}\n", encoding="utf-8")
    target.command("tasks", "attest", "standby-control", "acceptance", "independent.txt")
    source_accepted = source_edges("accepted")
    assert all(edge["review"]["review"] and edge["review"]["completion"] == delivered["completion"]["completion"] for edge in source_accepted), source_accepted
    select_receipt(receipt)
    lead.type("t")
    lead.see("Source Todo delegation", timeout=8)
    lead.see("Independent acceptance: accepted", timeout=8)
    lead.type("q")
    target.command("tasks", "revoke", "standby-control", "acceptance")
    source_revoked = source_edges("no_longer_current")
    assert all(edge["delivery"] == delivered["completion"] and edge["review"] is None for edge in source_revoked), source_revoked
    install.command("network", "revoke", configured, "standby")
    assert sender("work_delegations", task="launch-control")["edges"] == []
    assert sender("work_delegations", task="launch-leaf")["edges"] == []
    target.command("network", "session-revoke", configured, "--scope", "session_start")
    assert "unavailable to this main session" in open_window(receipt, code=2)
    interrupted = sender("start_session", project="standby", key="interrupted-native")
    assert interrupted["state"] == "pending", interrupted
    with closing(sqlite3.connect(bank)) as db, db:
        db.execute("""CREATE TRIGGER fixture_lost_native_readiness BEFORE UPDATE OF state ON session_launches
                      WHEN old.id=%d AND new.state='ready' BEGIN SELECT RAISE(ABORT,'fixture interruption'); END""" % interrupted["receipt"])
    target.command("network", "session-grant", configured, "--scope", "session_start")
    try:
        unconfirmed = sender("start_session", project="standby", key="interrupted-native")
        assert unconfirmed["state"] == "unconfirmed" and unconfirmed["receipt"] == interrupted["receipt"] and unconfirmed["session"], unconfirmed
    finally:
        with closing(sqlite3.connect(bank)) as db, db:
            db.execute("DROP TRIGGER fixture_lost_native_readiness")
    duplicate = sender("start_session", project="standby", key="different-ambiguous-key")
    assert duplicate["state"] == "unconfirmed" and duplicate["blocking_receipt"] == interrupted["receipt"], duplicate
    assert db_rows(bank, "SELECT session FROM actors WHERE project='standby'") == [{"session": receipt["session"]}]
    assert "exact current ready" in open_window(unconfirmed, code=2)
    assert "target checkout" in install.command("network", "session-recover", str(unconfirmed["receipt"]), expected=2)
    original = root_journal(target, unconfirmed["session"])
    frozen_branches = sorted(target.sessions.glob("*/*.jsonl"))
    recovered = target.command("network", "session-recover", str(unconfirmed["receipt"]))
    assert recovered["state"] == "ready" and open_args(recovered) == open_args(unconfirmed), recovered
    assert sender("start_session", project="standby", key="interrupted-native") == recovered
    assert sorted(target.sessions.glob("*/*.jsonl")) == frozen_branches and root_journal(target, recovered["session"]) == original
    [verification] = db_rows(bank, "SELECT data FROM events WHERE kind='session_launch_ready' AND subject=?", (recovered["receipt"],))
    assert json.loads(verification["data"]) == {"verified_by": "operator"}
    assert len(route.calls) == before
    return {"start": receipt, "resume": reopened, "held": held, "unconfirmed": unconfirmed["receipt"], "recovered": recovered,
            "opened": {key: opened[key] for key in ("checkout", "session", "branch")},
            "source_delivery": source_delivery, "source_accepted": source_accepted, "source_revoked": source_revoked,
            "model_requests_during_native_start": 0, "interactive_window_skill_hint_requests": len(route.window_hints)}


def verify(root, native, url, route, baseline, mixed, artifacts):
    donor, recipient = root / "donor", root / "DS-LVCN"
    donor.mkdir()
    recipient.mkdir()
    install = Install(root / "isolated", native, donor, url, baseline)
    previous = install.release
    install.release = json.loads((SOURCE / "release.json").read_text(encoding="utf-8"))["id"]
    install.manager = [sys.executable, "-B", str(SOURCE / "research_ultra.py"), "--root", str(install.profile)]
    untouched = {name: (install.agent / name).read_bytes() for name in ("models.yml", "research-ultra-ui.json")}
    assert install.command("install") == {"active": install.release, "previous": previous}
    doctor = doctor_with_stable_protocol(install)
    assert doctor["ok"] and not doctor["inference"], doctor
    peer = copy(install)
    peer.work = recipient
    panels = {}
    verify_default_scope(install, route, artifacts, panels)
    assert "unauthorized" in peer.command("impact", "report", "--project-id", "donor", expected=1)
    with install.terminal("lead") as (lead, lead_receipt):
        lead_id = identity(lead, lead_receipt)
        with peer.terminal("peer") as (other, peer_receipt):
            peer_id = identity(other, peer_receipt)
            assert lead_id["session"] != peer_id["session"] and lead.pty.pid != other.pty.pid
            authorization = verify_authorization(install, lead, lead_id, other, peer_id, route, artifacts, panels)
            assert peer.command("network", "enroll", "recipient") == {"project": "recipient"}
            assert peer.command("impact", "report", "--project-id", "donor")["project"] == "donor"
            start = monotonic()
            slash(other, PEER)
            assert route.waiting.wait(10)
            slash(lead, LEAD)
            other.see("Cross-project authorization #", timeout=8)
            other.see("Project permissions for both sides: discover")
            bank = install.profile / "collaboration.sqlite"
            [pending] = db_rows(bank, "SELECT state,scopes FROM access_requests ORDER BY id DESC LIMIT 1")
            assert pending["state"] == "pending" and json.loads(pending["scopes"]) == ["discover"], pending
            assert db_rows(bank, "SELECT id FROM messages WHERE body=?", (COUNTS,)) == []
            received = db_rows(bank, "SELECT id FROM messages")
            grant_before = db_rows(bank, "SELECT scopes,since FROM grants")
            [queued] = db_rows(bank, "SELECT request FROM contact_outbox WHERE message IS NULL ORDER BY request DESC LIMIT 1")
            original_network(peer, mixed, "access-ui", native_origin(peer_id), "decide", code=2, request=queued["request"], answer="timeout")
            assert db_rows(bank, "SELECT scopes,since FROM grants") == grant_before
            assert db_rows(bank, "SELECT id FROM messages") == received
            assert db_rows(bank, "SELECT state,decision FROM access_requests WHERE id=?", (queued["request"],)) == [{"state": "pending", "decision": None}]
            if artifacts:
                panels["project-contact"] = screen(other, artifacts, "project-contact")
            approved = original_network(peer, mixed, "access-ui", native_origin(peer_id), "decide", request=queued["request"], answer="yes")
            assert approved["state"] == "approved", approved
            other.type("y")
            lead.wait(lambda: recorded_answer(install, lead_id["session"], DONE), DONE, timeout=12)
            other.wait(lambda: recorded_answer(peer, peer_id["session"], CHECKED), CHECKED, timeout=12)
            [offer] = db_rows(bank, "SELECT state,recipient FROM access_requests WHERE id=?", (route.ids["project_contact"],))
            assert offer == {"state": "approved", "recipient": route.ids["peer"]}, offer
            [message] = db_rows(bank, "SELECT sender,recipients,body FROM messages WHERE id=?", (route.ids["counts"],))
            assert (message["body"], message["sender"], json.loads(message["recipients"])) == (COUNTS, route.ids["lead"], [route.ids["peer"]])
        first_ms = round((monotonic()-start)*1000, 2)
        request = {"origin": native_origin(lead_id), "action": "send", "data": {
            "to": route.ids["peer"], "key": "when-closed", "text": PERSISTENT, "goal": GOAL_REF}}
        route.ids["persistent"] = install.command("network", "actor", request=request)["message"]
        origin = native_origin(peer_id)
        historical = original_network(peer, mixed, "actor", origin, "inbox", message=route.ids["persistent"])["message"]
        text_body, frozen = historical["body"].rsplit(FROZEN_GOAL_TRAILER, 1)
        assert historical["id"] == route.ids["persistent"] and text_body == PERSISTENT
        check_goal({"goal": json.loads(frozen)})
        before = snapshot(lead, lead_receipt)
        for command, marker in (("network", "Conversations"), ("impact", "Recent event records")):
            slash(lead, f"/research {command}")
            lead.see(marker, timeout=8)
            if command == "network":
                lead.type("j")
                lead.type("d")
                lead.see("Research handoff 813DF", timeout=6)
            if artifacts:
                panels[command] = screen(lead, artifacts, command)
            if command == "impact":
                lead.type("/")
                lead.type("project:recipient")
                lead.type("\r")
                lead.see("Project: recipient", timeout=8)
                if artifacts:
                    panels["peer-impact"] = screen(lead, artifacts, "peer-impact")
            lead.type("q")
            lead.see(f"RU {install.release}")
        assert snapshot(lead, lead_receipt) == before, "browsing changed native prompt, tools, branch or request counts"
        events = install.command("impact", "query", "--session", lead_id["session"], "--module", "agent")["events"]
        assert any(event["phase"] == "registered" and event["source"] == "native" for event in events), events
        native_launch = verify_session_launch(install, lead, native_origin(lead_id), route, mixed)
    journal = root_journal(peer, peer_id["session"])
    restart = monotonic()
    with peer.terminal("resumed", session=journal) as (term, resumed_receipt):
        assert identity(term, resumed_receipt)["session"] == peer_id["session"]
        slash(term, RESUME)
        term.wait(lambda: recorded_answer(peer, peer_id["session"], RECOVERED), RECOVERED, timeout=10)
    resume_ms = round((monotonic()-restart)*1000, 2)
    [row] = db_rows(recipient / LEDGER, "SELECT id,state FROM tasks WHERE id='stratified-control'")
    assert row["state"] == "queued"
    assert db_rows(recipient / LEDGER, "SELECT task,revision FROM ru_network_tasks") == [{"task": row["id"], "revision": 1}]
    peer.command("impact", "sync")
    [creation] = db_rows(recipient / LEDGER, "SELECT seq FROM events WHERE task=? AND name='research_task_defined'", (row["id"],))
    decision = peer.command("impact", "attribute", request={"id": "stratified-decision", "effect": "unknown", "links": [{
        "event": f"network:{route.ids['counts']}", "role": "enabling", "downstream": f"ledger:{creation['seq']}"}]})
    assert decision["links"][0]["level"] == 2, decision
    report = peer.command("impact", "report")
    assert report["modules"] and report["coverage"], report
    network_db = install.profile / "collaboration.sqlite"
    old_mail = original_network(install, mixed, "actor", native_origin(lead_id), "send", to=route.ids["peer"],
                                text="The original driver can write interoperable mail.", key="released-old-send")["message"]
    new_read = peer.command("network", "actor", request={"origin": native_origin(peer_id), "action": "inbox", "data": {"message": old_mail}})["message"]
    assert new_read["id"] == old_mail and new_read["body"] == "The original driver can write interoperable mail."
    peer.command("network", "revoke", "donor", "recipient")
    assert "message unavailable" in original_network(peer, mixed, "actor", native_origin(peer_id), "inbox", code=2, message=route.ids["persistent"])
    assert "message unavailable" in peer.command("network", "actor", request={"origin": native_origin(peer_id),
                                                    "action": "inbox", "data": {"message": route.ids["persistent"]}}, expected=2)
    stale = install.command("network", "actor", request={"origin": native_origin(lead_id), "action": "access_request",
                            "data": {"session": peer_id["session"], "scopes": ["message"], "key": "old-driver-stale"}})
    peer.command("network", "revoke", "donor", "recipient")
    grant_before = db_rows(network_db, "SELECT scopes,since FROM grants")
    refused = original_network(peer, mixed, "access-ui", native_origin(peer_id), "decide", request=stale["request"], answer="yes")
    assert refused["state"] == "stale" and db_rows(network_db, "SELECT scopes,since FROM grants") == grant_before, refused
    before_rollback = db_rows(network_db, "SELECT count(*) AS events FROM events")
    assert install.command("rollback") == {"active": previous, "previous": install.release}
    assert doctor_with_stable_protocol(install)["ok"] and db_rows(network_db, "SELECT count(*) AS events FROM events") == before_rollback
    assert all((install.agent / name).read_bytes() == value for name, value in untouched.items())
    return {"release": install.release, "rollback": previous, "loopback_requests": len(route.calls), "external_model_requests": 0,
            "requests_during_panel_browsing": 0, "oracle": str(route.gap), "pipeline_ms": first_ms, "resume_ms": resume_ms,
            "network_events": before_rollback[0]["events"], "sessions": [lead_id["session"], peer_id["session"]],
            "ids": route.ids, "project_task": row["id"], "decision_source": "scripted_native_tool_results", "screens": panels,
            "acceptance": "independent engineering oracle", "impact_modules_observed": len(report["modules"]),
            "authorization": authorization,
            "native_session_launch": native_launch, "mixed_driver": {"release": "0.4.0-rc.9-resources.2", "explicit_approval": approved["decision"],
                                                                     "stale_approval": refused["decision"],
                                                                     "old_read": route.ids["persistent"], "old_send": old_mail},
            "project_contact": {"query": "LVCN", "checkout": "DS-LVCN", "request": route.ids["project_contact"],
                                "message": route.ids["counts"], "reply": str(route.gap)},
            "decision_evidence": decision["links"][0]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--native", type=Path, default=Path.home() / ".bun/bin/omp.exe")
    parser.add_argument("--baseline", required=True, type=Path)
    parser.add_argument("--mixed-baseline", required=True, type=Path)
    parser.add_argument("--artifacts", type=Path)
    args = parser.parse_args()
    if os.name != "nt":
        parser.error("Windows ConPTY is required")
    native = args.native.resolve(strict=True)
    with args.baseline.open("rb") as stream:
        assert file_digest(stream, "sha256").hexdigest() == BASELINE_DIGEST
    with args.mixed_baseline.open("rb") as stream:
        assert file_digest(stream, "sha256").hexdigest() == MIXED_BASELINE_DIGEST
    if args.artifacts:
        args.artifacts.mkdir(parents=True, exist_ok=True)
    route = Route()
    with TemporaryDirectory(prefix="ru-network-", ignore_cleanup_errors=True) as directory, responses(route) as (url, failures):
        root = Path(directory).resolve()
        baseline = root / "baseline"
        with zipfile.ZipFile(args.baseline) as archive:
            archive.extractall(baseline)
        mixed = root / "mixed"
        with zipfile.ZipFile(args.mixed_baseline) as archive:
            archive.extractall(mixed)
        try:
            report = verify(root, native, url, route, baseline, mixed, args.artifacts)
        except AssertionError as error:
            if failures:
                raise AssertionError(f"{error}\nLoopback response errors: {failures}") from None
            raise
        assert not failures, failures
    if args.artifacts:
        write_json(args.artifacts / "receipt.json", report)
    print(json.dumps(report, ensure_ascii=True, sort_keys=True))


if __name__ == "__main__":
    main()
