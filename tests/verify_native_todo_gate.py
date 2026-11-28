"""Exercise the public Todo tool and native peer handoff in an isolated Windows ConPTY."""

import argparse
import json
import os
from pathlib import Path
import re
from tempfile import TemporaryDirectory
from threading import Event

from verify_carry import completion, text
from verify_research_project import tool_response
from verify_unified_todo import (Install, LEDGER, MODELS, SOURCE, db_rows, identity, is_native_task_label,
                                 origin_for, project_tool, recorded_answer, records, research_tool_pairs, responses,
                                 root_journal, screen, session_header, slash, snapshot, spawn, todo_export, write_json)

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
    assert row.startswith(f"- [x] @{task} ") and "delivered" in row and "independent acceptance pending" in row, row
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

    def lead(self, replies):
        step = len(replies)
        if step == 0:
            return "todo", {"op": "append", "phase": PHASE, "items": [PEER_TITLE]}
        output = replies[-1]
        if step == 1:
            self.peer_task = created_task(output)
            return spawn(PEER_NAME, "research-challenger", f"{PEER}: Claim and finish @{self.peer_task}.")
        if step == 2:
            assert self.peer_claimed.wait(10), "The delegated Agent did not claim the returned Todo ID"
            return "todo", {"op": "view"}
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
        if not replies:
            return project_tool("join")
        output = json.loads(replies[-1])
        if len(replies) == 1:
            self.peer_actor = output["actor"]
            [self.peer_native] = [member["native"] for member in output["members"] if member["id"] == self.peer_actor]
            return project_tool("claim", task=self.peer_task, carry=False)
        if len(replies) == 2:
            assert output["task"] == self.peer_task, output
            self.peer_fence = output["fence"]
            assert isinstance(self.peer_fence, int) and self.peer_fence > 0, output
            self.peer_claimed.set()
            assert self.claim_seen.wait(10), "Lead did not see the delegated claim in the public Todo tool"
            return project_tool("finish", task=self.peer_task, fence=self.peer_fence, result=PEER_RESULT)
        assert len(replies) == 3 and output == {"task": self.peer_task, "state": "succeeded", "fence": self.peer_fence + 1}, output
        self.peer_finished = True
        return None

    def __call__(self, serial, body):
        assert serial <= 16, "Native Todo loopback request ceiling"
        self.requests = serial
        model = body["model"]
        if is_native_task_label(body):
            return completion(serial, model, 3100).replace(b"Fixture acknowledged.", b"<title>Check the independent control</title>")
        inputs = body["input"]
        prompts = "\n".join(text(item) for item in inputs if item.get("role") in {"user", "developer"} and "content" in item)
        replies = [item["output"] for item in inputs if item.get("type") == "function_call_output"]
        assert body.get("reasoning", {}).get("effort") == "max", body.get("reasoning")
        if replies:
            assert not replies[-1].startswith(('Error:', '{"error":')), replies[-1]
        if model == MODELS[0]:
            assert LEAD in prompts, prompts[-600:]
            schemas = [tool for tool in body.get("tools", []) if tool.get("name") == "todo"]
            assert len(schemas) == 1, "The normal provider roster must expose one direct todo tool"
            [schema] = schemas
            assert {"fence", "result"} <= set(schema["parameters"]["properties"]), schema
            call, answer = self.lead(replies), SETTLED
        else:
            assert model == MODELS[1] and PEER in prompts and f"@{self.peer_task}" in prompts, prompts[-600:]
            call, answer = self.peer(replies), PEER_RESULT
        if call is not None:
            return tool_response(serial, model, *call)
        return completion(serial, model, 3100).replace(b"Fixture acknowledged.", answer.encode("ascii"))


def ledger_tasks(installation):
    return {row["id"]: row for row in installation.command("tasks", "todo")["tasks"]}


def todo_history(entries):
    return [entry for entry in entries if entry.get("customType") in {PLAN_ENTRY, "user_todo_edit"}
            or entry.get("message", {}).get("toolName") == "todo"]


def verify(root, native, url, route, artifacts=None):
    work = root / "workspace"
    work.mkdir()
    installation = Install(root / "native", native, work, url, SOURCE)
    ledger = work / LEDGER
    assert not ledger.exists(), "The lead must create the first shared Todo in a fresh checkout"
    frames = []
    with installation.terminal("original") as (term, receipt):
        start = identity(term, receipt)
        assert not ledger.exists(), "Startup created the project before the model Todo call"
        slash(term, LEAD)
        term.wait(lambda: recorded_answer(installation, start["session"], SETTLED), "native Todo turn settled", timeout=30)
        exported = todo_export(term, work / "native.md")
        if artifacts is not None:
            frames.append(screen(term, artifacts, "native-todo-delivered"))
    delivered(exported, route.peer_task, PEER_TITLE)
    delivered(exported, route.lead_task, LEAD_TITLE)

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

    journal = root_journal(installation, start["session"])
    history = journal.read_bytes()
    saved_todo = todo_history(records(journal))
    [plan] = [entry["data"] for entry in saved_todo if entry.get("customType") == PLAN_ENTRY]
    assert tasks[plan["root"]]["group"] and not any(entry.get("customType") == "user_todo_edit" for entry in saved_todo), plan
    phase = tasks[tasks[route.peer_task]["parent"]]
    assert (phase["id"], phase["title"], phase["parent"]) == (tasks[route.lead_task]["parent"], PHASE, plan["root"]), phase
    tool_results = [entry["message"] for entry in saved_todo if entry.get("type") == "message"]
    assert all(not result.get("isError") for result in tool_results), tool_results
    peer_append, lead_append, lead_start, lead_done = [result["details"]["sharedTodo"] for result in tool_results
                                                     if "sharedTodo" in result["details"]]
    assert peer_append == {"plan": plan["root"], "tasks": [route.peer_task]}, peer_append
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

        review = work / "independent-review.txt"
        review.write_text("An independent reference confirms the lead comparison is 200 mm.\n", encoding="utf-8")
        installation.command("tasks", "attest", route.lead_task, "acceptance", review.name)
        reviewed = todo_export(term, work / "reviewed.md")
        accepted = task_row(reviewed, route.lead_task, LEAD_TITLE)
        assert accepted.startswith("- [x] ") and "independently accepted" in accepted, accepted
        delivered(reviewed, route.peer_task, PEER_TITLE)
        if artifacts is not None:
            frames.append(screen(term, artifacts, "native-todo-reviewed"))
    assert route.requests == request_count
    assert journal.read_bytes().startswith(history) and todo_history(records(journal)) == saved_todo
    assert peer_journal.read_bytes() == peer_history
    assert installation.collab(origin, "deliverable", task=route.lead_task) == {"result": LEAD_RESULT, "independently_accepted": True}
    assert installation.collab(origin, "deliverable", task=route.peer_task) == {"result": PEER_RESULT, "independently_accepted": False}
    if artifacts is not None:
        (artifacts / "delivered.md").write_text(exported, encoding="utf-8")
        (artifacts / "reviewed.md").write_text(reviewed, encoding="utf-8")
    return {"peer_task": route.peer_task, "peer_session": peer["session"], "peer_fence": route.peer_fence,
            "lead_task": route.lead_task, "lead_session": lead["session"], "lead_fence": route.lead_fence,
            "loopback_requests": request_count, "replay_requests": 0, "frames": frames}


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
    print("PASS: Native Todo handoff, native completion, export, replay, and separate acceptance.")
    print(json.dumps(report, sort_keys=True))


if __name__ == "__main__":
    main()
