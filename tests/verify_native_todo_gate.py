"""Exercise the public Todo tool and native peer handoff in an isolated Windows ConPTY."""

import argparse
from contextlib import closing
import json
import os
from pathlib import Path
import re
import sqlite3
from tempfile import TemporaryDirectory
from threading import Event

from verify_carry import completion, text
from verify_research_project import tool_response, tools_response
from verify_unified_todo import (Install, LEDGER, MODELS, SOURCE, copy_sessions, db_rows, identity, is_native_task_label,
                                 lookup_tool, origin_for, project_tool, publish, recorded_answer, records, research_tool_pairs,
                                 responses, root_journal, screen, session_header, slash, snapshot, spawn, todo_export, write_json)

LEAD = "RU_NATIVE_TODO_LEAD_89C1"
PEER = "RU_NATIVE_TODO_PEER_8C75"
PEER_NAME = "TodoPeer"
PHASE = "Native verification"
PEER_TITLE = "Check the independent control"
LEAD_TITLE = "Record the lead comparison"
PEER_RESULT = "The independent control is 193 mm."
LEAD_RESULT = "The lead comparison is 200 mm."
SETTLED = "Native Todo handoff and delivery settled."
TASK_ID = re.compile(r"@(todo-task-[0-9a-f]{32}-[0-9]+)(?![a-z0-9_-])")
PLAN_ENTRY = "research-ultra:todo-plan:v1"
READ_CONTROL = "The sibling read reached the target checkout."
LEGACY_SEED = "RU_NATIVE_TODO_LEGACY_0A11"
LEGACY_SAVED = "Original journal saved."
LEGACY_TOOLS = "RU_NATIVE_TODO_LEGACY_TOOLS_0A11"
LEGACY_REUSED = "Imported private checklist reused."
UNJOINED_TODO = "RU_NATIVE_TODO_UNJOINED_0A11"
UNJOINED_DENIED = "Join is required to read shared Todo."
NEXT_ACTION = "RU_NATIVE_TODO_NEXT_ACTION_9F31"
NEXT_CHECKED = "Both Todo views agree on the next action."
STALE_APPEND = "RU_NATIVE_TODO_STALE_PLAN_9F31"
STALE_REJECTED = "A stale plan selection could not append."
GOALS = (
    {"id": "independent-control", "title": "Verify the independent control",
     "criterion": "Review a separate measurement against the 193 mm control.", "nextAction": "Find the control measurement."},
    {"id": "lead-comparison", "title": "Verify the lead comparison",
     "criterion": "Independently compare the reported 200 mm lead result.", "nextAction": "Record the lead result."},
)


def created_task(output):
    ids = set(TASK_ID.findall(output))
    assert len(ids) == 1, output
    return ids.pop()


def task_row(markdown, task, title):
    matches = [line.strip() for line in markdown.splitlines() if f"@{task} {title}" in line]
    assert len(matches) == 1, (task, markdown)
    return matches[0]


def delivered(markdown, task, title):
    row = task_row(markdown, task, title)
    assert row.startswith(f"- [ ] @{task} ") and "delivered" in row and "independent acceptance pending" in row, row
    return row


class Route:
    """A bounded loopback model split across the lead and its real native child."""

    def __init__(self):
        self.peer_claimed = Event()
        self.claim_seen = Event()
        self.peer_task = self.lead_task = None
        self.peer_actor = self.peer_native = None
        self.peer_fence = self.lead_fence = None
        self.peer_finished = False
        self.requests = 0
        self.next_action = None

    def lead(self, replies):
        step = len(replies)
        if step == 0:
            return self.batch("init", list=[{"phase": PHASE, "items": [PEER_TITLE]}])
        if 1 <= step <= len(GOALS):
            goal = GOALS[step - 1]
            return project_tool("goal_create", **goal, key=f"create-{goal['id']}")
        if step == len(GOALS) + 1:
            assert [json.loads(result) for result in replies[1:]] == [{"id": g["id"], "revision": 1} for g in GOALS]
            return "research_lookup", {"operation": "goal"}
        step -= len(GOALS) + 1
        output = replies[-1]
        if step == 1:
            goals = {goal["id"]: goal for goal in json.loads(output)["goals"]}
            assert set(goals) == {goal["id"] for goal in GOALS}, goals
            for goal in GOALS:
                assert goals[goal["id"]]["criterion"] == goal["criterion"] and goals[goal["id"]]["status"] == "open"
            self.peer_task = created_task(replies[0])
            return spawn(PEER_NAME, "research-challenger", f"{PEER}: Claim and finish @{self.peer_task}.")
        if step == 2:
            assert self.peer_claimed.wait(10), "The delegated Agent did not claim the returned Todo ID"
            return self.batch("view")
        if step == 3:
            row = task_row(output, self.peer_task, PEER_TITLE)
            assert self.peer_native in row and re.search(rf"\bfence\s+{self.peer_fence}\b", row), row
            self.claim_seen.set()
            return "wait", {}
        if step == 4:
            assert self.peer_finished, "Native wait returned before peer delivery"
            return "todo", {"op": "view"}
        if step == 5:
            row = delivered(output, self.peer_task, PEER_TITLE)
            assert self.peer_native in row, row
            return "todo", {"op": "append", "phase": PHASE, "items": [LEAD_TITLE]}
        if step == 6:
            self.lead_task = created_task(output)
            assert self.lead_task != self.peer_task, output
            return "todo", {"op": "start", "task": self.lead_task}
        if step == 7:
            claim = re.search(r"\bfence\s+(\d+)\b", output)
            assert self.lead_task in output and claim, output
            self.lead_fence = int(claim[1])
            return "todo", {"op": "done", "task": f"@{self.lead_task}", "fence": self.lead_fence, "result": LEAD_RESULT}
        if step == 8:
            return "todo", {"op": "view"}
        assert step == 9, replies
        delivered(output, self.peer_task, PEER_TITLE)
        delivered(output, self.lead_task, LEAD_TITLE)
        return None

    def peer(self, replies):
        step = len(replies)
        if step == 0:
            return lookup_tool("board", scope="plan")
        if step == 1:
            assert "join the project first" in json.loads(replies[-1])["error"], replies[-1]
            return project_tool("join")
        output = json.loads(replies[-1])
        if step == 2:
            self.peer_actor = output["actor"]
            [self.peer_native] = [member["native"] for member in output["members"] if member["id"] == self.peer_actor]
            return lookup_tool("board", scope="plan")
        if step == 3:
            assert f"@{self.peer_task} {PEER_TITLE}" in output["todo"], output
            return project_tool("claim", task=self.peer_task, carry=False)
        if step == 4:
            assert output["task"] == self.peer_task, output
            self.peer_fence = output["fence"]
            assert isinstance(self.peer_fence, int) and self.peer_fence > 0, output
            self.peer_claimed.set()
            assert self.claim_seen.wait(10), "Lead did not see the delegated claim in the public Todo tool"
            return project_tool("finish", task=self.peer_task, fence=self.peer_fence, result=PEER_RESULT)
        assert step == 5 and output == {"task": self.peer_task, "state": "succeeded", "fence": self.peer_fence + 1}, output
        self.peer_finished = True
        return None

    @staticmethod
    def batch(operation, **data):
        return [("read", {"path": "todo-control.txt"}), ("todo", {"op": operation, **data}),
                ("read", {"path": "todo-control.txt:1"})]

    def __call__(self, serial, body):
        assert serial <= 40, "Native Todo and goal loopback request ceiling"
        self.requests = serial
        model = body["model"]
        if is_native_task_label(body):
            return completion(serial, model, 3100).replace(b"Fixture acknowledged.", b"<title>Check the independent control</title>")
        inputs = body["input"]
        turn = next(((index, marker) for index, item in reversed(list(enumerate(inputs))) if item.get("role") == "user"
                     for marker in (UNJOINED_TODO, LEGACY_TOOLS, STALE_APPEND, NEXT_ACTION, LEGACY_SEED) if marker in text(item)), None)
        if turn is not None:
            position, marker = turn
            replies = [item["output"] for item in inputs[position + 1:] if item.get("type") == "function_call_output"]
            if marker == LEGACY_SEED:
                assert not replies, replies
                answer = LEGACY_SAVED
            elif marker == UNJOINED_TODO:
                if not replies:
                    return tool_response(serial, model, "todo", {"op": "view"})
                assert len(replies) == 1 and "join the project first" in replies[0] and PEER_TITLE not in replies[0], replies
                answer = UNJOINED_DENIED
            elif marker == LEGACY_TOOLS:
                if not replies:
                    return tool_response(serial, model, "todo", {"op": "import", "local": True})
                if len(replies) == 1:
                    assert "was already imported" in replies[0] and "[x] Record original measurement" in replies[0], replies
                    return tool_response(serial, model, "todo", {"op": "publish"})
                assert len(replies) == 2 and replies[1].startswith("Shared plan @"), replies
                answer = LEGACY_REUSED
            elif marker == STALE_APPEND:
                if not replies:
                    return tool_response(serial, model, "todo", {"op": "append", "plan": "action-plan", "expected": 1,
                                                                  "phase": "Control", "items": ["A stale plan must not commit"]})
                assert len(replies) == 1 and "The selected Todo plan changed" in replies[0], replies
                answer = STALE_REJECTED
            else:
                if not replies:
                    return tool_response(serial, model, *lookup_tool("board", scope="plan"))
                board = json.loads(replies[0])
                assert (board["plan"], board["revision"], board["nextAction"]) == self.next_action, board
                if len(replies) == 1:
                    return tool_response(serial, model, "todo", {"op": "view"})
                assert len(replies) == 2 and replies[1].strip() == board["todo"].strip(), replies
                answer = NEXT_CHECKED + " " + text(inputs[position]).split(NEXT_ACTION, 1)[1].split()[0]
            return completion(serial, model, 3100).replace(b"Fixture acknowledged.", answer.encode("ascii"))
        prompts = "\n".join(text(item) for item in inputs if item.get("role") in {"user", "developer"} and "content" in item)
        reads = {item["call_id"] for item in inputs if item.get("type") == "function_call" and item.get("name") == "read"}
        read_results = [item["output"] for item in inputs if item.get("type") == "function_call_output" and item["call_id"] in reads]
        assert all(READ_CONTROL in output for output in read_results), read_results
        replies = [item["output"] for item in inputs if item.get("type") == "function_call_output" and item["call_id"] not in reads]
        assert body.get("reasoning", {}).get("effort") == "max", body.get("reasoning")
        if replies and model == MODELS[0]:
            assert not replies[-1].startswith(('Error:', '{"error":')), replies[-1]
        if model == MODELS[0]:
            assert LEAD in prompts, prompts[-600:]
            schemas = [tool for tool in body.get("tools", []) if tool.get("name") == "todo"]
            assert len(schemas) == 1, "The normal provider roster must expose one direct todo tool"
            [schema] = schemas
            assert {"fence", "result", "expected", "to"} <= set(schema["parameters"]["properties"]), schema
            call, answer = self.lead(replies), SETTLED
        else:
            assert model == MODELS[1] and PEER in prompts and f"@{self.peer_task}" in prompts, prompts[-600:]
            call, answer = self.peer(replies), PEER_RESULT
        if isinstance(call, list):
            return tools_response(serial, model, call)
        if call is not None:
            return tool_response(serial, model, *call)
        return completion(serial, model, 3100).replace(b"Fixture acknowledged.", answer.encode("ascii"))


def ledger_tasks(installation):
    return {row["id"]: row for row in installation.command("tasks", "todo")["tasks"]}


def todo_history(entries):
    return [entry for entry in entries if entry.get("customType") in {PLAN_ENTRY, "user_todo_edit"}
            or entry.get("message", {}).get("toolName") == "todo"]


def verify_subtree(installation, lead_terminal, lead, peer):
    ledger = installation.work / LEDGER
    a = {key: lead[key] for key in ("session", "root", "native", "depth", "role")}
    with installation.terminal("independent-main", center=False) as (terminal, receipt):
        start = identity(terminal, receipt)
        assert start["session"] != a["session"]
        b = {"session": start["session"], "root": start["session"], "native": start["native"], "depth": 0, "role": "main"}
        actor = installation.collab(b, "join")["actor"]
        slash(terminal, "/todo help", "Research Ultra Todo")
        slash(terminal, "/todo private append Read the scope notes", "Private checklist updated")
        slash(terminal, "/todo private", "Read the scope notes")
        assert snapshot(terminal, receipt)["requests"] == 0

        installation.collab(a, "define", tasks=[
            {"id": "scope-plan", "work": "Session handoff plan", "group": True},
            {"id": "scope-branch", "parent": "scope-plan", "work": "Delegated scope", "group": True},
            {"id": "scope-inner", "parent": "scope-branch", "work": "Nested scope", "group": True},
            {"id": "handoff-leaf", "parent": "scope-inner", "work": "Recompute the scope result"},
            {"id": "outside-leaf", "parent": "scope-plan", "work": "Keep the other work in the lead session"},
        ])

        def denied(origin, operation, match, **data):
            events = "SELECT seq,name,task,data FROM events ORDER BY seq"
            assignments = "SELECT task,owner,fence,result FROM ru_assignments ORDER BY task"
            before = db_rows(ledger, events), db_rows(ledger, assignments)
            error = installation.command("tasks", "collaborate", expected=2,
                                         request={"origin": origin, "action": operation, "data": data})
            assert match in error, error
            assert (db_rows(ledger, events), db_rows(ledger, assignments)) == before

        old = installation.collab(a, "claim", task="handoff-leaf", expected=1)
        denied(a, "assign", "must be parked", task="scope-branch", expected=1, fence=0, to=actor)
        parked = installation.collab(a, "park", **old, expected=0, action="retain", focus="handoff",
                                     next="Recompute the result", obligations=["Keep the exact measurement"])
        slash(lead_terminal, f"/todo assign @scope-branch {actor}", "Assigned @scope-branch")
        assert db_rows(ledger, "SELECT task,assignee FROM ru_todo_scopes") == [{"task": "scope-branch", "assignee": actor}]
        assert ledger_tasks(installation)["handoff-leaf"]["parked"] == parked["checkpoint"]["revision"]
        outside = installation.collab(a, "claim", task="outside-leaf", expected=1)
        denied(b, "release", "outside your Todo scope", **outside)
        denied(b, "cancel", "outside your Todo scope", **outside, reason="outside the delegated branch")
        denied(b, "revise", "outside your Todo scope", task="outside-leaf", expected=1, fence=outside["fence"],
               reason="outside move", changes={"parent": "scope-inner"})
        denied(b, "define", "outside your Todo scope", tasks=[{"id": "scope-outside", "parent": "scope-plan", "work": "Wrap foreign work"}])
        denied(a, "claim", "outside your Todo scope", task="handoff-leaf", expected=1)
        installation.collab(b, "define", tasks=[{"id": "scope-next", "parent": "scope-inner", "work": "Review the handoff control"}])
        denied(b, "revise", "cannot move work outside", task="scope-next", expected=1,
               reason="escape the grant", changes={"parent": None})
        slash(terminal, "/todo order @scope-next 1", "Set sibling order for @scope-next to 1")
        denied(a, "todo_order", "outside your Todo scope", task="scope-next", expected=1, position=2)
        slash(terminal, "/todo start @handoff-leaf", "Claimed @handoff-leaf")
        current = installation.collab(b, "claim", task="handoff-leaf", expected=1)
        assert current["fence"] > parked["fence"] > old["fence"], (old, parked, current)
        restored = installation.collab(b, "restore", task="handoff-leaf")
        assert restored["obligations"] == ["Keep the exact measurement"], restored
        denied(a, "finish", "stale claim", **old, result="Late result")
        denied(a, "assign", "must be parked", task="scope-branch", expected=1, fence=1, to=None)

        # The old driver has no transaction permit, even when it knows the current fence.
        with closing(sqlite3.connect(ledger)) as db:
            try:
                db.execute("UPDATE ru_assignments SET owner=NULL,fence=fence+1 WHERE task=? AND fence=?", (current["task"], current["fence"]))
            except sqlite3.IntegrityError as error:
                assert "update Research Ultra before writing" in str(error), error
            else:
                raise AssertionError("An unguarded assignment write bypassed the Todo scope")

        slash(terminal, "/todo done @handoff-leaf The receiving session recomputed the result", "Delivered @handoff-leaf")
        delivered_b = todo_export(terminal, installation.work / "scope-b.md")
        row = delivered(delivered_b, "handoff-leaf", "handoff-leaf")
        assert "scope owner" in row and "outside-leaf" not in delivered_b, delivered_b
        assert delivered_b.index("@scope-next") < delivered_b.index("@handoff-leaf"), delivered_b
        review = installation.work / "handoff-independent.txt"
        review.write_text("Independent recomputation confirms the receiving session's result.", encoding="utf-8")
        installation.command("tasks", "attest", "handoff-leaf", "acceptance", review.name)
        installation.collab(b, "assign", task="scope-inner", expected=1, fence=0, to=peer["id"])
        denied(b, "cancel", "outside your Todo scope", task="scope-next", fence=0, reason="now delegated to another Agent")
        claim = installation.collab(origin_for((lead, peer), peer), "claim", task="scope-next", expected=1)
        installation.collab(origin_for((lead, peer), peer), "release", **claim)
        denied(a, "assign", "task generation changed", task="scope-branch", expected=1, fence=0, to=None)
        slash(terminal, "/todo show session", "Todo · This session")
        slash(terminal, "/todo show mine", "Todo · Mine")
        mine = todo_export(terminal, installation.work / "scope-mine.md")
        assert "@handoff-leaf" in mine and "@scope-next" not in mine, mine
        installation.collab(a, "release", **outside)
        assert ledger_tasks(installation)["scope-inner"]["scope_assignee"] == peer["id"]
        assert snapshot(terminal, receipt)["requests"] == 0

    journal = root_journal(installation, start["session"])
    with installation.terminal("independent-main-replay", center=False, session=journal) as (terminal, receipt):
        assert identity(terminal, receipt)["session"] == start["session"]
        private_view = todo_export(terminal, installation.work / "scope-b-focus-replay.md")
        assert "@handoff-leaf" in private_view and "@scope-next" not in private_view, private_view
        slash(terminal, "/todo show whole", "Todo · Whole plan")
        replayed = todo_export(terminal, installation.work / "scope-b-replay.md")
        assert task_row(replayed, "handoff-leaf", "handoff-leaf").startswith("- [x] "), replayed
        assert replayed.index("@scope-next") < replayed.index("@handoff-leaf"), replayed
        slash(terminal, "/todo private", "Read the scope notes")
        assert snapshot(terminal, receipt)["requests"] == 0

    revoked = installation.collab(a, "assign", task="scope-branch", expected=1, fence=1, to=None)
    assert revoked == {"task": "scope-branch", "revision": 1, "assignee": None, "fence": 2, "scope": "subtree"}
    assert db_rows(ledger, "SELECT task FROM ru_todo_scopes") == []
    [event] = db_rows(ledger, "SELECT data FROM events WHERE task='scope-branch' AND name='research_task_assigned' ORDER BY seq DESC LIMIT 1")
    assert json.loads(event["data"])["revoked_scopes"] == ["scope-inner"], event
    assert installation.collab(a, "deliverable", task="handoff-leaf") == {
        "result": "The receiving session recomputed the result", "independently_accepted": True}
    return {"session": start["session"], "scope": "scope-branch", "old_fence": old["fence"], "new_fence": current["fence"]}


def verify_legacy_import(installation):
    plain = Install(installation.base / "legacy-plain", installation.native, installation.work, installation.server)
    ledger = installation.work / LEDGER
    authority = (ledger_tasks(installation), db_rows(ledger, "SELECT * FROM gates ORDER BY task,kind"))
    source = installation.work / "legacy-checklist.md"
    saved = "# Existing plan\n- [/] Check remaining evidence\n- [x] Record original measurement\n"
    source.write_text(saved, encoding="utf-8")
    with plain.terminal("original", center=False) as (term, receipt):
        session = identity(term, receipt)["session"]
        slash(term, LEGACY_SEED)
        term.wait(lambda: recorded_answer(plain, session, LEGACY_SAVED), "authored plain OMP journal", timeout=20)
        slash(term, f'/todo import "{source.name}"', "Imported 1 phase(s), 2 task(s)")
        term.wait(lambda: any(entry.get("customType") == "user_todo_edit" for entry in records(root_journal(plain, session))),
                  "native OMP checklist snapshot flush")
        assert snapshot(term, receipt)["requests"] == 1
    original = root_journal(plain, session)
    original_bytes = original.read_bytes()
    journal = copy_sessions(original, plain.sessions, installation.sessions)
    [legacy] = [entry for entry in records(journal) if entry.get("customType") == "user_todo_edit"]
    with installation.terminal("legacy-todo-reopened", center=False, session=journal) as (term, receipt):
        assert identity(term, receipt)["session"] == session
        slash(term, "/todo private append Temporary private item", "Private checklist updated")
        slash(term, "/todo private rm Temporary private item", "Private checklist updated")
        slash(term, "/todo import --legacy", "Imported 1 phase(s), 2 task(s) into the private checklist")
        exported = installation.work / "legacy-private.md"
        slash(term, f'/todo private export "{exported.name}"', "Wrote private checklist")
        markdown = exported.read_text(encoding="utf-8")
        assert re.search(r"^#{1,6} Existing plan$", markdown, re.MULTILINE), markdown
        assert [line for line in markdown.splitlines() if line.startswith("- [")] == saved.splitlines()[1:], markdown
        slash(term, "/todo import --legacy", "The legacy checklist was already imported")
        assert snapshot(term, receipt)["requests"] == 0
        [imported] = [entry for entry in records(journal) if entry.get("customType") == "research-ultra:todo-private:v1"
                      and (entry["data"].get("source") or {}).get("kind") == "legacy"]
        assert imported["data"]["source"] == {"kind": "legacy", "session": session, "entry": legacy["id"]}, imported
        assert imported["data"]["phases"] == [{"name": "Existing plan", "tasks": [
            {"content": "Check remaining evidence", "status": "in_progress"},
            {"content": "Record original measurement", "status": "completed"},
        ]}], imported
        assert (ledger_tasks(installation), db_rows(ledger, "SELECT * FROM gates ORDER BY task,kind")) == authority
        slash(term, UNJOINED_TODO)
        term.wait(lambda: recorded_answer(installation, session, UNJOINED_DENIED), "unjoined main Todo read refused", timeout=15)
        assert (ledger_tasks(installation), db_rows(ledger, "SELECT * FROM gates ORDER BY task,kind")) == authority
        slash(term, "/todo publish", "Shared plan @")
        published = ledger_tasks(installation)
        added = [row for task, row in published.items() if task not in authority[0] and not row.get("group")]
        assert {row["title"] for row in added} == {"Check remaining evidence", "Record original measurement"}, added
        assert all(row["state"] == "queued" and row["attestations"] == [] for row in added), added
        before = db_rows(ledger, "SELECT seq,name,task,data FROM events ORDER BY seq")
        origin = {"session": session, "entry": imported["id"], "origin": imported["data"]["source"]}
        for row in added:
            [event] = [json.loads(event["data"]) for event in before if event["task"] == row["id"] and event["name"] == "research_task_defined"]
            assert event["source"] == origin, event
        slash(term, LEGACY_TOOLS)
        term.wait(lambda: recorded_answer(installation, session, LEGACY_REUSED), "native Todo import and publication retry", timeout=25)
        assert db_rows(ledger, "SELECT seq,name,task,data FROM events ORDER BY seq") == before
        assert db_rows(ledger, "SELECT * FROM gates ORDER BY task,kind") == authority[1]
    assert original.read_bytes() == original_bytes
    return {"source": origin, "published_tasks": sorted(row["id"] for row in added)}


def verify_next_action(installation, route, journal, members):
    lead, peer = members
    ledger = installation.work / LEDGER
    events = "SELECT seq,task,name,data FROM events ORDER BY seq"
    a, b = origin_for(members, lead), origin_for(members, peer)
    source = installation.work / "todo-action-evidence.txt"
    source.write_text("Independent 193 mm control.\n", encoding="utf-8")
    publish(installation, "todo-measurement", source, 1)
    criterion = "Independently measure the 193 mm control."
    installation.collab(a, "define", tasks=[
        {"id": "action-plan", "work": "Select a concrete next action", "group": True},
        {"id": "alternate-action-plan", "work": "An alternate plan at the same current revision", "group": True},
        {"id": "in-flight", "parent": "action-plan", "work": "An already running task"},
        {"id": "independent", "parent": "action-plan", "work": "Check the separate acquisition",
         "spec": {"acceptance": "Older criterion"}, "evidence": [["todo-measurement", 1]]},
    ])
    installation.collab(a, "revise", task="independent", expected=1, changes={"spec": {"acceptance": criterion}}, reason="Freeze exact criterion")
    installation.collab(b, "claim", task="in-flight", expected=1)
    selected = {"task": "independent", "revision": 2}
    action = {**selected, "criterion": criterion, "evidence": [["todo-measurement", 1]], "blocker": None,
              "source": {"tool": "research_lookup", "operation": "board", "data": selected}}

    def check(terminal, tag, next_action):
        route.next_action = ("action-plan", 1, {**action, **next_action})
        marker = f"{NEXT_CHECKED} {tag}"
        slash(terminal, f"{NEXT_ACTION} {tag}")
        terminal.wait(lambda: recorded_answer(installation, lead["session"], marker), tag, timeout=25)

    with installation.terminal("todo-next-action", center=False, session=journal) as (term, receipt):
        assert identity(term, receipt)["session"] == lead["session"]
        slash(term, "/todo focus @action-plan", "Selected plan action-plan")
        check(term, "ready", {"action": "claim", "role": "project agent"})
        installation.collab(a, "finish", **installation.collab(a, "claim", task="independent", expected=2), result="The control is 193 mm.")
        check(term, "review", {"action": "review", "role": "independent reviewer"})
        installation.command("tasks", "evidence-withdraw", "todo-measurement", "1", "The acquisition was superseded")
        check(term, "withdrawal", {"action": "unblock", "role": "project agent", "evidence": None,
                                    "blocker": "evidence retired: todo-measurement@1"})
        slash(term, "/todo focus @alternate-action-plan", "Selected plan alternate-action-plan")
        before = db_rows(ledger, events)
        slash(term, STALE_APPEND)
        term.wait(lambda: recorded_answer(installation, lead["session"], STALE_REJECTED), "rejected stale native Todo append", timeout=25)
        assert db_rows(ledger, events) == before


def verify(root, native, url, route, artifacts=None):
    work = root / "workspace"
    work.mkdir()
    (work / "todo-control.txt").write_text(READ_CONTROL + "\n", encoding="utf-8")
    installation = Install(root / "native", native, work, url, SOURCE)
    ledger = work / LEDGER
    assert not ledger.exists(), "The lead must create the first shared Todo in a fresh checkout"
    frames = []
    with installation.terminal("original", cwd=root, launch_project=work) as (term, receipt):
        start = identity(term, receipt)
        assert not ledger.exists(), "Startup created the project before the model Todo call"
        term.see("TODO · No tasks in this plan", timeout=10)
        slash(term, "/todo help", "Research Ultra Todo")
        slash(term, LEAD)
        term.wait(lambda: recorded_answer(installation, start["session"], SETTLED), "native Todo turn settled", timeout=30)
        slash(term, "/research goal", GOALS[0]["title"])
        term.see(GOALS[1]["title"], timeout=10)
        if artifacts is not None:
            frames.append(screen(term, artifacts, "native-agent-created-goals"))
        term.type("q")
        term.wait(lambda: not term.screen.alternate, "return from the project goal page")
        exported = todo_export(term, work / "native.md")
        if artifacts is not None:
            frames.append(screen(term, artifacts, "native-todo-delivered"))
    delivered(exported, route.peer_task, PEER_TITLE)
    delivered(exported, route.lead_task, LEAD_TITLE)
    assert "0/2 verified · 2 awaiting review" in exported, exported

    members = db_rows(ledger, "SELECT * FROM ru_participants ORDER BY depth,id")
    lead, peer = members
    assert (lead["session"], lead["native"], lead["depth"]) == (start["session"], start["native"], 0), lead
    assert (peer["id"], peer["native"], peer["parent"], peer["root"], peer["role"], peer["depth"]) == (
        route.peer_actor, route.peer_native, lead["id"], start["session"], "research-challenger", 1), peer
    assert peer["session"] != lead["session"], peer
    tasks = ledger_tasks(installation)
    deliveries = ((route.peer_task, peer["id"], route.peer_fence, PEER_RESULT),
                  (route.lead_task, lead["id"], route.lead_fence, LEAD_RESULT))
    assert {task for task, row in tasks.items() if not row.get("group")} == {route.peer_task, route.lead_task}, tasks
    origin = origin_for(members, lead)
    for task, actor, fence, result in deliveries:
        assert (tasks[task]["state"], tasks[task]["finisher"], tasks[task]["attestations"]) == ("succeeded", actor, []), tasks[task]
        [assignment] = db_rows(ledger, "SELECT owner,fence,result FROM ru_assignments WHERE task=?", (task,))
        assert assignment == {"owner": None, "fence": fence + 1, "result": result}, assignment
        assert installation.collab(origin, "deliverable", task=task) == {"result": result, "independently_accepted": False}

    for goal, task in zip(GOALS, (route.peer_task, route.lead_task), strict=True):
        link = installation.collab(origin, "goal_link", id=goal["id"], key=f"link-{goal['id']}",
                                   expected=1, task=task, taskRevision=1)
        assert {"id": goal["id"], "revision": 1, "task": task, "taskRevision": 1} == link, link

    journal = root_journal(installation, start["session"])
    history = journal.read_bytes()
    saved_todo = todo_history(records(journal))
    [plan] = [entry["data"] for entry in saved_todo if entry.get("customType") == PLAN_ENTRY]
    assert tasks[plan["root"]]["group"] and not any(entry.get("customType") == "user_todo_edit" for entry in saved_todo), plan
    assert not (root / LEDGER).exists(), "An explicit project launch wrote a Todo in its caller's directory"
    phase = tasks[tasks[route.peer_task]["parent"]]
    assert (phase["id"], phase["title"], phase["parent"]) == (tasks[route.lead_task]["parent"], PHASE, plan["root"]), phase
    tool_results = [entry["message"] for entry in saved_todo if entry.get("type") == "message"]
    assert all(not result.get("isError") for result in tool_results), tool_results
    peer_init, lead_append, lead_start, lead_done = [result["details"]["sharedTodo"] for result in tool_results
                                                   if "sharedTodo" in result["details"]]
    assert peer_init == {"plan": plan["root"], "tasks": [route.peer_task]}, peer_init
    assert lead_append == {"plan": plan["root"], "tasks": [route.lead_task]}, lead_append
    assert (lead_start["tasks"], lead_start["fence"], lead_start["state"]) == ([route.lead_task], route.lead_fence, "claimed"), lead_start
    assert (lead_done["tasks"], lead_done["fence"], lead_done["state"]) == ([route.lead_task], route.lead_fence + 1, "succeeded"), lead_done

    peer_journal = journal.with_suffix("") / f"{route.peer_native}.jsonl"
    assert session_header(peer_journal)["id"] == peer["session"]
    peer_history = peer_journal.read_bytes()
    peer_calls = [(call["operation"], call["data"], result["fence"]) for call, result in research_tool_pairs(peer_journal)
                  if call["operation"] in {"claim", "finish"}]
    assert peer_calls == [
        ("claim", {"task": route.peer_task, "carry": False}, route.peer_fence),
        ("finish", {"task": route.peer_task, "fence": route.peer_fence, "result": PEER_RESULT}, route.peer_fence + 1),
    ], peer_calls

    all_events = "SELECT seq,task,name,data FROM events ORDER BY seq"
    before = db_rows(ledger, all_events)
    for task, actor, fence, _ in deliveries:
        actions = [event for event in before if event["task"] == task and event["name"] in {
            "research_task_defined", "research_task_claimed", "research_task_finish"}]
        assert [event["name"] for event in actions] == ["research_task_defined", "research_task_claimed", "research_task_finish"], actions
        assert json.loads(actions[1]["data"]) == {"actor": actor, "fence": fence}, actions[1]
        assert json.loads(actions[2]["data"])["previous_owner"] == actor, actions[2]

    request_count = route.requests
    with installation.terminal("replay", session=journal) as (term, receipt):
        assert identity(term, receipt)["session"] == start["session"]
        before_view = snapshot(term, receipt)
        assert todo_export(term, work / "replayed.md") == exported
        assert snapshot(term, receipt) == before_view and before_view["turns"] == before_view["requests"] == 0
        assert db_rows(ledger, all_events) == before and ledger_tasks(installation) == tasks

        goal = GOALS[1]
        review = work / "independent-review.json"
        write_json(review, {"goal": goal["id"], "revision": 1, "task": route.lead_task, "taskRevision": 1,
                            "criterion": goal["criterion"], "passed": True, "witness": {"kind": "deliverable"},
                            "reason": "A separate reference confirms the lead comparison is 200 mm."})
        installation.command("tasks", "attest", route.lead_task, "acceptance", review.name)
        reviewed = todo_export(term, work / "reviewed.md")
        accepted = task_row(reviewed, route.lead_task, LEAD_TITLE)
        assert accepted.startswith("- [x] ") and "independently accepted" in accepted, accepted
        delivered(reviewed, route.peer_task, PEER_TITLE)
        assert "1/2 verified · 1 awaiting review" in reviewed, reviewed
        completion = installation.collab(origin, "goal_complete", id=goal["id"], key="finish-lead-goal",
                                         expected=1, task=route.lead_task, taskRevision=1)
        assert completion["completion"]["task"] == route.lead_task, completion
        slash(term, "/research goal", "Complete · Linked work 1")
        term.see("Awaiting independent review · Linked work 1", timeout=10)
        if artifacts is not None:
            frames.append(screen(term, artifacts, "native-goal-reviewed"))
        term.type("q")
        term.wait(lambda: not term.screen.alternate, "return from the reviewed goal page")
        subtree = verify_subtree(installation, term, lead, peer)
    assert route.requests == request_count
    assert journal.read_bytes().startswith(history) and todo_history(records(journal)) == saved_todo
    assert peer_journal.read_bytes() == peer_history
    assert installation.collab(origin, "deliverable", task=route.lead_task) == {"result": LEAD_RESULT, "independently_accepted": True}
    assert installation.collab(origin, "deliverable", task=route.peer_task) == {"result": PEER_RESULT, "independently_accepted": False}
    verify_next_action(installation, route, journal, members)
    legacy_import = verify_legacy_import(installation)
    if artifacts is not None:
        (artifacts / "delivered.md").write_text(exported, encoding="utf-8")
        (artifacts / "reviewed.md").write_text(reviewed, encoding="utf-8")
    return {"peer_task": route.peer_task, "peer_session": peer["session"], "peer_fence": route.peer_fence,
            "lead_task": route.lead_task, "lead_session": lead["session"], "lead_fence": route.lead_fence,
            "completed_goal": goal["id"], "subtree": subtree, "legacy_import": legacy_import,
            "loopback_requests": route.requests, "replay_requests": 0, "frames": frames}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--native", type=Path, default=Path.home() / ".bun/bin/omp.exe")
    parser.add_argument("--artifacts", type=Path, help="Save verified terminal captures and the delivered and reviewed exports")
    args = parser.parse_args()
    if os.name != "nt":
        parser.error("this gate requires Windows ConPTY")
    native = args.native.resolve(strict=True)
    artifacts = args.artifacts.resolve() if args.artifacts is not None else None
    if artifacts is not None:
        artifacts.mkdir(parents=True, exist_ok=True)
    route = Route()
    with TemporaryDirectory(prefix="ru-native-todo-") as directory, responses(route) as (url, failures):
        try:
            report = verify(Path(directory).resolve(), native, url, route, artifacts)
        except AssertionError as error:
            if failures:
                raise AssertionError(f"{error}\nLocal native response errors: {failures}") from None
            raise
        assert not failures, failures
    if artifacts is not None:
        write_json(artifacts / "receipt.json", report)
    print("PASS: Single Todo tool and command, batched creation, scoped launch, independent main handoff, export, replay, and independent acceptance.")
    print(json.dumps(report, sort_keys=True))


if __name__ == "__main__":
    main()
