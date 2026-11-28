"""Windows OMP regression for direct cross-project mail from nested research roles."""

import argparse
from copy import copy
from fractions import Fraction
from hashlib import file_digest
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory
from threading import Event
import zipfile

from verify_carry import completion, text
from verify_cross_session import doctor_with_stable_protocol, native_origin, network
from verify_research_project import tool_response
from verify_unified_todo import (Install, MODELS, SOURCE, db_rows, identity, is_native_task_label, recorded_answer,
                                 responses, slash, spawn, write_json)

BASELINE_DIGEST = "15253ba7fca4ba907d4ed4d38a2419d9ef55734665785d7334afca72c1a6b147"
LEAD = "RU_NETWORK_DEPTH_LEFT_1D72"
HOST = "RU_NETWORK_DEPTH_RIGHT_830A"
PARENT = "RU_NETWORK_DEPTH_PARENT_73AB"
DEEP = "RU_NETWORK_DEPTH_SECOND_42AF"
PEER = "RU_NETWORK_DEPTH_PEER_C9B2"
DONE = "Direct research-role exchange completed."
SAMPLE = "2/3 5/7"
ORACLE = Fraction(-1, 21)


class Route:
    def __init__(self):
        self.calls = []
        self.labels = 0
        self.armed = Event()
        self.actor = {}
        self.message = None
        self.reply = None

    def deep(self, outputs):
        if not outputs:
            assert self.armed.wait(12), "recipient never entered the scoped wait"
            return network("discover")
        if len(outputs) == 1:
            scope = outputs[0]
            self.actor[DEEP] = scope["actor"]
            [receiver] = [row for row in scope["actors"] if row["id"] == self.actor[PEER]]
            assert receiver["project"] == "peer" and receiver["depth"] == 1
            return network("send", to=receiver["id"], key="exact-fraction", topic="evidence", text=SAMPLE)
        if len(outputs) == 2:
            self.message = outputs[-1]["message"]
            assert not outputs[-1]["duplicate"]
            return network("wait", replyTo=self.message, seconds=10)
        if len(outputs) == 3:
            assert outputs[-1]["status"] == "ready", outputs[-1]
            return network("inbox", message=outputs[-1]["messages"][0])
        assert len(outputs) == 4
        reply = outputs[-1]["message"]
        assert reply["sender"] == self.actor[PEER] and reply["reply_to"] == self.message
        assert Fraction(reply["body"]) == ORACLE
        self.reply = reply["id"]

    def peer(self, outputs):
        if not outputs:
            return network("discover")
        if len(outputs) == 1:
            self.actor[PEER] = outputs[0]["actor"]
            self.armed.set()
            return network("wait", kind="message", seconds=12)
        if len(outputs) == 2:
            assert outputs[-1]["status"] == "ready", outputs[-1]
            return network("inbox", message=outputs[-1]["messages"][0])
        if len(outputs) == 3:
            original = outputs[-1]["message"]
            a, b = map(Fraction, original["body"].split())
            assert original["sender"] == self.actor[DEEP] and a-b == ORACLE
            return network("send", to=original["sender"], key="independent-reply", replyTo=original["id"],
                           topic="falsification", text=str(a-b))
        assert len(outputs) == 4 and not outputs[-1]["duplicate"]

    def __call__(self, serial, body):
        assert serial <= 25, "loopback request ceiling reached"
        model = body["model"]
        if is_native_task_label(body):
            self.labels += 1
            return completion(serial, model, 3100).replace(b"Fixture acknowledged.", b"<title>Cross-check the exact fractions</title>")
        inputs = body["input"]
        markers = (DEEP, PEER, PARENT, LEAD, HOST)
        lane = next((marker for marker in markers if any(marker in text(item) for item in inputs if
                     item.get("role") in ("user", "developer") and "content" in item)), None)
        assert lane is not None and body["reasoning"]["effort"] == "max" and model == MODELS[int(lane == DEEP)]
        self.calls.append(lane)
        tools = {tool["name"] for tool in body.get("tools", [])}
        outputs = [item["output"] for item in inputs if item.get("type") == "function_call_output"]
        if lane in (DEEP, PEER):
            assert {"research_project", "research_network"} <= tools, (lane, sorted(tools))
            entries = [json.loads(value) for value in outputs]
            assert all("error" not in item for item in entries), entries
            action = self.deep(entries) if lane == DEEP else self.peer(entries)
        else:
            child = {LEAD: ("NestedLead", "research-collaborator", PARENT), HOST: ("RemotePeer", "research-collaborator", PEER),
                     PARENT: ("DeepCheck", "research-challenger", DEEP)}[lane]
            action = spawn(*child) if not outputs else ("wait", {}) if len(outputs) == 1 else None
        if action:
            return tool_response(serial, model, *action)
        return completion(serial, model, 3100).replace(b"Fixture acknowledged.", DONE.encode("ascii"))


def verify(root, native, route, baseline, url):
    left, right = root / "nested", root / "peer"
    left.mkdir()
    right.mkdir()
    install = Install(root / "isolated", native, left, url, baseline)
    previous = install.release
    install.release = json.loads((SOURCE / "release.json").read_bytes())["id"]
    install.manager[2] = str(SOURCE / "research_ultra.py")
    assert install.command("install") == {"active": install.release, "previous": previous}
    assert doctor_with_stable_protocol(install)["inference"] is False
    peer = copy(install)
    peer.work = right
    install.command("network", "enroll", "nested")
    peer.command("network", "enroll", "peer")
    install.command("network", "grant", "nested", "peer", "--scopes", "discover,message")
    with install.terminal("nested") as (lead, lead_receipt), peer.terminal("remote") as (remote, remote_receipt):
        left_origin = native_origin(identity(lead, lead_receipt))
        right_origin = native_origin(identity(remote, remote_receipt))
        left_id, right_id = left_origin["session"], right_origin["session"]
        assert left_id != right_id and lead.pty.pid != remote.pty.pid
        slash(remote, HOST)
        slash(lead, LEAD)
        lead.wait(lambda: recorded_answer(install, left_id, DONE), "nested branch settled", timeout=18)
        remote.wait(lambda: recorded_answer(peer, right_id, DONE), "peer branch settled", timeout=18)
    bank = install.profile / "collaboration.sqlite"
    participants = db_rows(bank, "SELECT id,project,session,root,depth,role FROM actors WHERE id IN (?,?) ORDER BY depth DESC",
                           (route.actor[DEEP], route.actor[PEER]))
    deep, remote = participants
    assert (deep["root"], deep["depth"], deep["role"]) == (left_id, 2, "research-challenger")
    assert (remote["root"], remote["depth"], remote["role"]) == (right_id, 1, "research-collaborator")
    sent, reply = db_rows(bank, "SELECT id,sender,recipients,reply_to FROM messages ORDER BY id")
    assert (sent["id"], reply["id"], reply["reply_to"]) == (route.message, route.reply, route.message)
    assert sent["sender"] == deep["id"] and json.loads(sent["recipients"]) == [remote["id"]]
    assert reply["sender"] == remote["id"] and json.loads(reply["recipients"]) == [deep["id"]]
    for project, origin in ((install, left_origin), (peer, right_origin)):
        read = {"origin": origin, "action": "inbox", "data": {"message": route.reply}}
        assert "unavailable" in project.command("network", "actor", request=read, expected=2)
    assert install.command("rollback") == {"active": previous, "previous": install.release}
    assert doctor_with_stable_protocol(install)["ok"]
    assert db_rows(bank, "SELECT id FROM messages ORDER BY id") == [{"id": route.message}, {"id": route.reply}]
    return {"release": install.release, "rollback": previous, "roles": participants, "send": sent["id"], "reply": reply["id"],
            "fraction_oracle": str(ORACLE), "loopback_requests": len(route.calls) + route.labels,
            "external_model_requests": 0, "decision_source": "scripted_native_tool_results"}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--baseline", type=Path, required=True)
    parser.add_argument("--native", type=Path, default=Path.home() / ".bun/bin/omp.exe")
    parser.add_argument("--receipt", type=Path)
    args = parser.parse_args()
    if os.name != "nt":
        parser.error("this check requires Windows ConPTY")
    with args.baseline.open("rb") as original:
        assert file_digest(original, "sha256").hexdigest() == BASELINE_DIGEST
    route = Route()
    with TemporaryDirectory(prefix="ru-network-depth-", ignore_cleanup_errors=True) as path, responses(route) as (url, failures):
        root = Path(path).resolve()
        baseline = root / "baseline"
        with zipfile.ZipFile(args.baseline) as old:
            old.extractall(baseline)
        try:
            receipt = verify(root, args.native.resolve(strict=True), route, baseline, url)
        except AssertionError as error:
            if failures:
                raise AssertionError(f"{error}\nLoopback diagnostics: {failures}") from None
            raise
        assert not failures, failures
    if args.receipt:
        write_json(args.receipt, receipt)
    print(json.dumps(receipt, sort_keys=True))


if __name__ == "__main__":
    main()
