"""Windows ConPTY gate for two independent OMP processes using a non-forwarding loopback route."""

import argparse
from copy import copy
from fractions import Fraction
from hashlib import file_digest
import json
import os
from pathlib import Path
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
LOCAL_LEAD = "RU_LOCAL_LEAD_19C3"
LOCAL_PEER = "RU_LOCAL_PEER_08B1"
LOCAL_SENT = "Committed a message in the default project scope."
LOCAL_READ = "Opened the default project message."
LOCAL_MESSAGE = "Same-project handoff 619E."
DONE = "Committed the scoped request."
CHECKED = "Verified and bound local work."
RECOVERED = "Recovered the exact durable handoff."
COUNTS = "Berkeley C counts: 202 391 120 205"
PERSISTENT = "Research handoff 813DF: retain the matched negative control."
BASELINE_DIGEST = "59918228ed69f48393c2a75f6776ff5c736815f5cf4631c6e40a9557f1f48779"


def network(operation, **data):
    return "research_network", {"operation": operation, "data": data}


class Route:
    def __init__(self):
        self.calls = []
        self.waiting = Event()
        self.ids = {}
        self.local_peer_session = None
        self.gap = Fraction(-1102, 38545)

    def lead(self, entries):
        match len(entries):
            case 0:
                assert self.waiting.wait(10)
                return network("contact", project="LVCN", key="berkeley-counts", text=COUNTS)
            case 1:
                contact = entries[0]
                assert contact["state"] == "sent" and contact["authorization"] == "approved", contact
                self.ids["project_contact"], self.ids["counts"] = contact["request"], contact["message"]
                return network("wait", replyTo=contact["message"], seconds=10)
            case 2:
                assert entries[1]["status"] == "ready", entries[1]
                return network("inbox", message=entries[1]["messages"][0])
            case 3:
                message = entries[2]["message"]
                self.ids["peer"], self.ids["lead"] = message["sender"], message["recipients"][0]
                assert message["reply_to"] == self.ids["counts"] and Fraction(message["body"]) == self.gap
                return network("request", to=message["sender"], key="contrast-estimands", question="Can the group C result be pooled?",
                               context="Use a separate estimand and integer cross-products.", deliverable="A matched comparison",
                               acceptance="Independently calculate the stratified and pooled values.")
            case 4:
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
                return None
        raise AssertionError(entries)

    def local_lead(self, entries):
        match len(entries):
            case 0:
                return network("discover")
            case 1:
                listing = entries[0]
                assert listing["projects"] == [listing["project"]], listing
                [peer] = [actor for actor in listing["actors"] if actor["session"] == self.local_peer_session]
                return network("send", to=peer["id"], key="default-scope", text=LOCAL_MESSAGE)
            case 2:
                self.ids["local_message"] = entries[-1]["message"]
                return None
        raise AssertionError(entries)

    def local_peer(self, entries):
        if not entries:
            return network("inbox", message=self.ids["local_message"])
        assert len(entries) == 1 and entries[0]["message"]["body"] == LOCAL_MESSAGE, entries

    def __call__(self, serial, body):
        assert serial <= 28 and body["model"] == MODELS[0]
        inputs = body["input"]
        [index, lane] = next((i, lane) for i in range(len(inputs)-1, -1, -1) for lane in (LEAD, PEER, RESUME, LOCAL_LEAD, LOCAL_PEER)
                             if inputs[i].get("role") == "user" and lane in text(inputs[i]))
        values = [json.loads(item["output"]) for item in inputs[index+1:] if item.get("type") == "function_call_output"]
        if lane == LEAD and not values:
            [definition] = [item for item in body["tools"] if item.get("name") == "research_network"]
            assert "contact {project,text,key}" in definition["description"], definition
            assert "contact" in definition["parameters"]["properties"]["operation"]["enum"], definition
        assert not any("error" in value for value in values), values
        self.calls.append((lane, len(json.dumps(body))))
        function, answer = {LEAD: (self.lead, DONE), PEER: (self.peer, CHECKED), RESUME: (self.resume, RECOVERED),
                            LOCAL_LEAD: (self.local_lead, LOCAL_SENT), LOCAL_PEER: (self.local_peer, LOCAL_READ)}[lane]
        action = function(values)
        return tool_response(serial, body["model"], *action) if action else completion(serial, body["model"], 3100).replace(
            b"Fixture acknowledged.", answer.encode("ascii"))


def native_origin(current):
    return current | {"root": current["session"], "role": "main", "depth": 0}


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
    with install.terminal("local-sender") as (lead, lead_receipt), install.terminal("local-recipient") as (peer, peer_receipt):
        lead_id = identity(lead, lead_receipt)
        peer_id = identity(peer, peer_receipt)
        route.local_peer_session = peer_id["session"]
        lead.wait(lambda: len(db_rows(bank, "SELECT id FROM actors WHERE session IN (?,?)",
                                     (lead_id["session"], peer_id["session"]))) == 2, "default-scope actors")
        slash(lead, LOCAL_LEAD)
        lead.wait(lambda: recorded_answer(install, lead_id["session"], LOCAL_SENT), LOCAL_SENT, timeout=12)
        slash(peer, LOCAL_PEER)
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
        other.see("[Y] Approve (default)")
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
    other.see(f"Authorization #{timed}: approved", timeout=34)
    elapsed = monotonic() - shown
    assert 29.5 <= elapsed <= 34, elapsed
    [grant] = db_rows(bank, "SELECT scopes FROM grants")
    assert json.loads(grant["scopes"]) == ["delegation", "impact", "knowledge", "message", "team"], grant
    decisions = [json.loads(row["data"]) for row in db_rows(bank, "SELECT data FROM events WHERE kind='access_decided' ORDER BY seq")]
    assert decisions == [{"answer": "no", "state": "denied"}, {"answer": "yes", "state": "approved"},
                         {"answer": "timeout", "state": "approved"}], decisions
    assert len(route.calls) == calls
    return {"denied": denied, "approved": approved, "timeout": timed, "elapsed_ms": round(elapsed * 1000, 2), "model_requests": 0}


def verify(root, native, url, route, baseline, artifacts):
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
            if artifacts:
                panels["project-contact"] = screen(other, artifacts, "project-contact")
            other.type("y")
            lead.wait(lambda: recorded_answer(install, lead_id["session"], DONE), DONE, timeout=12)
            other.wait(lambda: recorded_answer(peer, peer_id["session"], CHECKED), CHECKED, timeout=12)
            [offer] = db_rows(bank, "SELECT state,recipient FROM access_requests WHERE id=?", (route.ids["project_contact"],))
            assert offer == {"state": "approved", "recipient": route.ids["peer"]}, offer
            [message] = db_rows(bank, "SELECT sender,recipients,body FROM messages WHERE id=?", (route.ids["counts"],))
            assert (message["body"], message["sender"], json.loads(message["recipients"])) == (COUNTS, route.ids["lead"], [route.ids["peer"]])
        first_ms = round((monotonic()-start)*1000, 2)
        request = {"origin": native_origin(lead_id), "action": "send", "data": {"to": route.ids["peer"], "key": "when-closed", "text": PERSISTENT}}
        route.ids["persistent"] = install.command("network", "actor", request=request)["message"]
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
            "project_contact": {"query": "LVCN", "checkout": "DS-LVCN", "request": route.ids["project_contact"],
                                "message": route.ids["counts"], "reply": str(route.gap)},
            "decision_evidence": decision["links"][0]}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--native", type=Path, default=Path.home() / ".bun/bin/omp.exe")
    parser.add_argument("--baseline", required=True, type=Path)
    parser.add_argument("--artifacts", type=Path)
    args = parser.parse_args()
    if os.name != "nt":
        parser.error("Windows ConPTY is required")
    native = args.native.resolve(strict=True)
    with args.baseline.open("rb") as stream:
        assert file_digest(stream, "sha256").hexdigest() == BASELINE_DIGEST
    if args.artifacts:
        args.artifacts.mkdir(parents=True, exist_ok=True)
    route = Route()
    with TemporaryDirectory(prefix="ru-network-", ignore_cleanup_errors=True) as directory, responses(route) as (url, failures):
        root = Path(directory).resolve()
        baseline = root / "baseline"
        with zipfile.ZipFile(args.baseline) as archive:
            archive.extractall(baseline)
        try:
            report = verify(root, native, url, route, baseline, args.artifacts)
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
