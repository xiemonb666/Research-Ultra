"""Consumer-visible collaboration, evidence and executable contrast regressions."""

from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from contextvars import ContextVar
from pathlib import Path
from threading import Barrier, Event
from unittest.mock import patch
import json
import os
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest

from test_tasks import PAYLOAD, TOOLS
import research_blind as blind
from research_knowledge import Knowledge
from harness_trials import Trials
from research_project import Project
from scientific_discovery import AXES, REVIEW_NAMESPACE, Discovery, paired_evidence
from task_protocol import KNOWLEDGE_ENV, Store, TaskError, attest, fingerprint, json_text, sha256
from tasks import Scheduler, external, view


class ProjectContract(unittest.TestCase):
    def setUp(self):
        self.enterContext(patch.dict(os.environ, {key: "" for key in (KNOWLEDGE_ENV, "OMP_RU_NETWORK_DB",
                                                                      "OMP_RU_ASSETS_DB", "OMP_RU_ASSETS_NETWORK")}))
        temporary = tempfile.TemporaryDirectory(prefix="ru-project-")
        self.addCleanup(temporary.cleanup)
        self.root = Path(temporary.name).resolve()
        self.project = self.root / "workspace"
        self.project.mkdir()
        self.capacity = {"cpu": 2, "ram_mib": 512, "agent": 1}
        self.origins = [{"session": "root", "root": "root", "native": "Main", "role": "main", "depth": 0},
                        {"session": "peer", "root": "root", "native": "0-Rebase", "parent": "Main", "role": "research-collaborator", "depth": 1},
                        {"session": "nested", "root": "root", "native": "0.0-Solve", "parent": "0-Rebase", "role": "research-collaborator", "depth": 2}]
        with Store(self.project, create=True) as store:
            store.submit(self.plan({"id": "existing"}))
        self.members = [self.op(i, "join")["actor"] for i in range(len(self.origins))]

    def op(self, index, operation, **data):
        with Store(self.project) as store, store.tx():
            project = Project(store, setup=operation == "join")
            actor, main = project.participant(self.origins[index], join=operation == "join")
            return project.execute(actor, main, operation, data)

    def plan(self, *tasks):
        return {"schema": 1, "limits": self.capacity, "tasks": list(tasks)}

    def command(self, name, *args, **declared):
        return {"id": name, "argv": [sys.executable, "-B", str(PAYLOAD), *args], "timeout": 3,
                "resources": {"cpu": 1, "ram_mib": 64}, "artifacts": [f"{name}.out"], **declared}

    def run_tasks(self, *names, advance=None):
        with Store(self.project) as store:
            return Scheduler(store, self.root / "owned.json", "critical", 0, list(names), advance=advance).run()

    def todo(self):
        driver = [sys.executable, "-B", str(TOOLS / "tasks.py"), "--project", str(self.project), "todo"]
        result = subprocess.run(driver, capture_output=True, encoding="utf-8", timeout=8)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(result.stderr, "")
        return json.loads(result.stdout)

    def test_todo_projects_full_inventory_and_current_roles(self):
        self.origins.append({"session": "other", "root": "other", "native": "Main", "role": "main", "depth": 0})
        other = self.op(3, "join")["actor"]
        deps = [{"task": "recorded", "require": "execution"}]
        self.op(0, "define", tasks=[{"id": "outline", "work": "Compare proofs", "group": True, "phase": "理论"},
            {"id": "recorded", "work": "Record the baseline", "parent": "outline"},
            {"id": "proof", "work": "Derive the bound", "parent": "outline", "deps": deps},
            {"id": "replica", "work": "Check the negative control", "parent": "outline"}])
        self.op(1, "finish", **self.op(1, "claim", task="recorded"), result="Baseline recorded.")
        self.op(0, "assign", task="replica", expected=1, fence=0, to=self.members[2])
        claim = self.op(1, "claim", task="proof")
        before = next(row for row in self.todo()["tasks"] if row["id"] == "proof")
        self.assertEqual((before["owner"], before["owner_root"]), (self.members[1], "root"))
        self.op(1, "transfer", **claim, to=other)
        large = self.op(0, "todo_create", request="large-plan", initial=True,
                        phases=[{"name": "Verification", "items": [f"Verify case {i}" for i in range(513)]}])
        with Store(self.project) as store:
            with store.tx():
                project = Project(store)
                recent = []
                for i in range(65):
                    session = f"session-{i}"
                    actor, _ = project.participant(
                        {"session": session, "root": "root", "native": f"Peer-{i}", "parent": "Main",
                         "role": "research-challenger", "depth": 1}, join=True)
                    recent.append(actor)

        snapshot = self.todo()
        self.assertEqual(snapshot["schema"], 1)
        tasks = {row["id"]: row for row in snapshot["tasks"]}
        final = large["tasks"][-1]
        self.assertEqual(tasks[final]["title"], "Verify case 512")
        self.assertEqual(set(tasks), {"existing", "outline", "recorded", "proof", "replica", large["plan"],
                                     tasks[final]["parent"], *large["tasks"]})
        overview = self.op(1, "board")
        self.assertTrue(overview["limited"])
        self.assertNotIn(final, [item["id"] for item in overview["tasks"]])
        inventory, after = [], None
        while True:
            page = self.op(1, "board", scope="ids", **({"after": after} if after else {}))
            inventory.extend(page["tasks"])
            cursor = page["next_after"]
            if cursor is None:
                break
            self.assertGreater(cursor, after or "")
            after = cursor
        self.assertEqual([item["id"] for item in inventory], sorted(tasks))
        [match] = [item for item in inventory if item["title"] == "Verify case 512"]
        self.assertEqual(match["parent"], tasks[final]["parent"])
        self.assertEqual(self.op(1, "board", task=match["id"])["tasks"][0]["work"], "Verify case 512")
        self.assertEqual(tasks["outline"]["phase"], "理论")
        proof = tasks["proof"]
        self.assertEqual(proof, {**before, "owner": other, "owner_root": "other"})
        self.assertGreater(proof["created"], 0)
        self.assertEqual((proof["parent"], proof["deps"], proof["creator"], proof["creator_root"]),
                         ("outline", deps, self.members[0], "root"))
        replica = tasks["replica"]
        self.assertEqual((replica["assignee"], replica["assignee_root"]), (self.members[2], "root"))
        self.assertNotIn("owner", replica)
        recorded = tasks["recorded"]
        self.assertEqual((recorded["finisher"], recorded["review"]), (self.members[1], "delivered"))
        self.assertNotIn("owner", recorded)
        members = {member["id"]: member for member in snapshot["collaboration"]["members"]}
        self.assertEqual(set(members), {*self.members, other, *recent})
        self.assertEqual(members[self.members[2]], {"id": self.members[2], "native": "0.0-Solve", "parent": self.members[1],
            "role": "research-collaborator", "depth": 2, "session": "nested", "root": "root"})

    def test_todo_projects_revoked_lineage_without_writing(self):
        self.op(0, "define", tasks=[{"id": "control", "work": "Measure the control", "spec": {"acceptance": "Verify the control"}},
            {"id": "analysis", "work": "Compare outcomes", "deps": [{"task": "control", "require": "acceptance"}]}])
        self.op(1, "finish", **self.op(1, "claim", task="control"), result="Control measured.")
        proof = self.project / "proof.txt"
        proof.write_text("Independent review", encoding="utf-8")
        with Store(self.project) as store:
            attest(store, "control", "acceptance", proof.name)
            published = store.base / "view.json"
        self.op(2, "finish", **self.op(2, "claim", task="analysis"), result="Outcomes compared.")
        with Store(self.project) as store:
            attest(store, "analysis", "acceptance", proof.name)
        cached = self.todo()
        accepted = next(row for row in cached["tasks"] if row["id"] == "analysis")
        self.assertEqual(accepted["review"], "accepted")
        published.write_text(json_text(cached), encoding="utf-8")
        with Store(self.project) as store:
            attest(store, "control", "acceptance", None)
            ledger_before = tuple(store.db.iterdump())

        tasks = {row["id"]: row for row in self.todo()["tasks"]}
        self.assertEqual(tasks["control"]["review"], "awaiting_review")
        analysis = tasks["analysis"]
        self.assertEqual((analysis["state"], analysis["review"], analysis["attestations"], analysis["finisher"]),
                         ("succeeded", "invalid_evidence", [], self.members[2]))
        self.assertEqual(analysis["blocked"], "acceptance: control not signed or revoked")
        self.assertEqual(published.read_text(encoding="utf-8"), json_text(cached))
        with Store(self.project, read_only=True) as store:
            self.assertEqual(tuple(store.db.iterdump()), ledger_before)

    def test_authenticated_todo_uses_only_current_acceptance_criterion_and_evidence(self):
        source = self.project / "todo-proof.txt"
        source.write_text("193 mm\n", encoding="utf-8")
        refs = [["todo-proof", 1]]
        with Store(self.project) as store, store.tx():
            Project(store).evidence.publish({"id": "todo-proof", "expected": 0, "subject": "independent control",
                "acquisition": "test measurement", "category": "observation", "unit": "mm",
                "path": source.name, "sha256": sha256(source), "lines": [1, 1]})
        self.op(0, "define", tasks=[{"id": "proof", "work": "Measure the reference", "evidence": refs,
                                     "spec": {"acceptance": "older criterion"}}])
        self.op(0, "revise", task="proof", expected=1, changes={"spec": {"acceptance": "current criterion"}}, reason="Update review")
        self.assertNotIn("todo", next(item for item in self.todo()["tasks"] if item["id"] == "proof"))

        def plan_item():
            with Store(self.project, read_only=True) as store:
                project = Project(store)
                snapshot = project.todo_board(self.members[1], view(store, complete_members=True))
                self.assertEqual(snapshot["collaboration"]["actor"], self.members[1])
                return next(item for item in snapshot["tasks"] if item["id"] == "proof")

        current = plan_item()
        self.assertEqual(current["revision"], 2)
        self.assertEqual(current["todo"], {"criterion": "current criterion", "evidence": refs, "role": "project agent"})
        with Store(self.project) as store, store.tx():
            Project(store).evidence.withdraw("todo-proof", 1, "an obsolete acquisition")
        invalid = plan_item()
        self.assertEqual((invalid["revision"], invalid["blocked"], invalid["todo"]["evidence"]),
                         (2, "evidence retired: todo-proof@1", None))

    def test_default_team_uses_one_todo_before_process_registration(self):
        fresh = self.root / "fresh"
        fresh.mkdir()
        driver = [sys.executable, "-B", str(TOOLS / "tasks.py"), "--project", str(fresh)]
        peer = {**self.origins[1], "role": "research-challenger"}

        def call(origin, action, expected=0, **data):
            result = subprocess.run([*driver, "collaborate"], input=json_text({"origin": origin, "action": action, "data": data}),
                                    capture_output=True, encoding="utf-8", timeout=8)
            self.assertEqual(result.returncode, expected, result.stderr)
            return json.loads(result.stdout) if expected == 0 else result.stderr

        self.assertIn("no tasks registered", call(peer, "join", expected=2))
        self.assertFalse((fresh / ".ru-tasks").exists())
        main = self.origins[0]
        joined = call(main, "join")
        self.assertEqual(joined["tasks"], [])
        assignment = "  Derive the Δ-rank bound.\nKeep  both controls.  "
        call(main, "define", tasks=[{"id": "derive", "work": assignment}])
        self.assertIn("join the project first", call(peer, "board", expected=2, task="derive"))
        self.assertIn("join the project first", call(peer, "board", expected=2, scope="ids"))
        challenge = call(peer, "join")
        self.assertEqual(challenge["tasks"][0]["work"], assignment)
        self.assertEqual(call(peer, "board", task="derive")["tasks"][0]["work"], assignment)
        claim = call(peer, "claim", task="derive")
        call(peer, "define", tasks=[{"id": "counterexample", "work": "separate the rank explanations", "parent": "derive"}])
        board = call(main, "board")
        work, followup = board["tasks"]
        self.assertEqual((work["owner"], work["state"], work["fence"], followup["parent"], followup["id"]),
                         (challenge["actor"], "claimed", claim["fence"], "derive", "counterexample"))
        self.assertEqual(followup["work"], "separate the rank explanations")
        self.assertEqual(board["agent_slots"]["in_use"], 1)
        call(peer, "finish", **claim, result="Rank drops after deleting the sole support point.")
        self.assertEqual(call(main, "board", task="derive")["tasks"][0]["state"], "succeeded")
        with Store(fresh) as store:
            self.assertIsNone(store.setting("capacity"))
            self.assertEqual(store.submit(self.plan({"id": "existing"})), ["existing"])
            self.assertEqual(store.setting("capacity")["limits"], self.capacity)

    def test_native_todo_create_replays_without_rewriting_work_or_claims(self):
        exact = "  Derive the Δ-rank bound.\r\n" + "Keep both controls. " * 7 + "  "
        phases = [{"name": "理论", "items": [exact, "Try the negative control"]},
                  {"name": "Review", "items": ["Check the error bound"]}]
        request = {"request": "native/call-1", "phases": phases}
        created = self.op(0, "todo_create", **request)
        first, edited, reviewed = created["tasks"]
        for task in created["tasks"]:
            self.assertRegex(task, r"\Atodo-task-[a-f0-9]{32}-[0-9]+\Z")
        snapshot = {row["id"]: row for row in self.todo()["tasks"]}
        plan = snapshot[created["plan"]]
        theory, review = (snapshot[snapshot[task]["parent"]] for task in (first, reviewed))
        self.assertEqual((plan["state"], plan["parent"]), ("group", None))
        self.assertEqual((theory["state"], theory["parent"], theory["phase"]), ("group", plan["id"], "理论"))
        self.assertEqual((review["state"], review["parent"], review["phase"]), ("group", plan["id"], "Review"))
        self.assertEqual((snapshot[first]["kind"], snapshot[edited]["parent"]), ("research-agent", theory["id"]))
        self.assertTrue(snapshot[first]["title"].startswith("Derive the Δ-rank bound. Keep both controls."))
        self.assertLessEqual(len(snapshot[first]["title"]), 80)
        self.assertEqual(self.op(0, "board", task=first)["tasks"][0]["work"], exact)
        for group in (plan, theory, review):
            with self.assertRaisesRegex(TaskError, "no longer queued"):
                self.op(0, "claim", task=group["id"])

        stale = self.op(1, "claim", task=first)
        self.op(1, "release", **stale)
        current = self.op(1, "claim", task=first)
        with self.assertRaisesRegex(TaskError, "stale claim"):
            self.op(1, "finish", **stale, result="Old claim")
        self.op(1, "finish", **current, result="The bound is sharp on the control.")
        self.assertEqual(self.op(0, "deliverable", task=first),
                         {"result": "The bound is sharp on the control.", "independently_accepted": False})
        self.op(0, "revise", task=edited, expected=1, reason="Add specificity", changes={"work": "Run the exact null control"})

        with Store(self.project, read_only=True) as store:
            before = tuple(store.db.iterdump())
        self.assertEqual(self.op(0, "todo_create", **request), created)
        self.assertEqual(self.op(0, "todo_create", **request, plan=plan["id"]), created)
        with self.assertRaisesRegex(TaskError, "already binds different content"):
            self.op(0, "todo_create", **request, plan="existing")
        with self.assertRaisesRegex(TaskError, "already binds different content"):
            self.op(0, "todo_create", request=request["request"],
                    phases=[{**phases[0], "items": [exact.rstrip(), phases[0]["items"][1]]}, phases[1]])
        with self.assertRaisesRegex(TaskError, "equivalent work already exists"):
            self.op(0, "todo_create", request="native/call-2", phases=[{"name": "Other", "items": [exact]}])
        with Store(self.project, read_only=True) as store:
            self.assertEqual(tuple(store.db.iterdump()), before)

    def test_native_todo_create_separates_initial_plans_and_honors_explicit_parent(self):
        phases = [{"name": "Tasks", "items": ["Review the same proof"]}]
        args = {"request": "init-1", "initial": True, "phases": phases}
        first = self.op(0, "todo_create", **args)
        second = self.op(1, "todo_create", **args)
        empty_args = {"request": "init-2", "initial": True, "phases": []}
        empty = self.op(0, "todo_create", **empty_args)
        self.assertEqual(empty["tasks"], [])
        self.assertEqual(self.op(0, "todo_create", **empty_args), empty)
        self.assertEqual(len({first["plan"], second["plan"], empty["plan"]}), 3)
        self.assertNotEqual(first["tasks"], second["tasks"])
        for parent in (empty["plan"], "existing"):
            with self.subTest(parent=parent):
                put = self.op(0, "todo_create", request=f"append-{parent}", plan=parent, phases=phases)
                self.assertEqual(put["plan"], parent)
                [task] = self.op(0, "board", task=put["tasks"][0])["tasks"]
                [group] = self.op(0, "board", task=task["parent"])["tasks"]
                self.assertEqual((task["work"], group["parent"], group["state"]), (phases[0]["items"][0], parent, "group"))

    def test_native_todo_checks_the_real_phase_scope_and_exact_revision(self):
        self.origins.append({"session": "other", "root": "other", "native": "Main", "role": "main", "depth": 0})
        receiver = self.op(3, "join")["actor"]
        original = self.op(0, "todo_create", request="native-root", initial=True,
                           phases=[{"name": "Delegated phase", "items": ["Record the first control"]}])
        plan, first = original["plan"], original["tasks"][0]
        phase = self.op(0, "board", task=first)["tasks"][0]["parent"]
        self.op(0, "assign", task=phase, expected=1, fence=0, to=receiver)
        self.op(0, "revise", task=plan, expected=1, reason="Name the plan", changes={"title": "Exact plan"})
        request = {"request": "another-control", "plan": plan, "expected": 2,
                   "phases": [{"name": "Delegated phase", "items": ["Record the second control"]}]}
        with Store(self.project, read_only=True) as store:
            before = tuple(store.db.iterdump())
        for actor in (0, 1):
            with self.assertRaisesRegex(TaskError, "outside your Todo scope"):
                self.op(actor, "todo_create", **request)
        with self.assertRaisesRegex(TaskError, "outside your Todo scope"):
            self.op(3, "todo_create", **{**request, "phases": [*request["phases"], {"name": "Foreign sibling", "items": ["Do not create"]}]})
        with self.assertRaisesRegex(TaskError, "revision changed"):
            self.op(3, "todo_create", **{**request, "expected": 1})
        with Store(self.project, read_only=True) as store:
            self.assertEqual(tuple(store.db.iterdump()), before)
        appended = self.op(3, "todo_create", **request)["tasks"][0]
        self.assertEqual(self.op(3, "board", task=appended)["tasks"][0]["parent"], phase)

        with self.assertRaisesRegex(TaskError, "outside your Todo scope"):
            self.op(0, "todo_order", task=appended, expected=1, position=1)
        with self.assertRaisesRegex(TaskError, "revision changed"):
            self.op(3, "todo_order", task=appended, expected=2, position=1)
        with Store(self.project) as store, store.tx():
            store.db.execute("""CREATE TABLE ru_todo_order(task TEXT PRIMARY KEY REFERENCES ru_assignments(task),
                position INTEGER NOT NULL CHECK(position BETWEEN 1 AND 512)) WITHOUT ROWID""")
            store.db.execute("INSERT INTO ru_todo_order VALUES(?,?)", (phase, 2))
        self.assertEqual(self.op(3, "todo_order", task=appended, expected=1, position=1025),
                         {"task": appended, "revision": 1, "position": 1025})
        projected = {item["id"]: item for item in self.todo()["tasks"]}
        self.assertEqual(projected[appended]["position"], 1025)
        self.assertEqual(projected[phase]["position"], 2)
        self.assertNotIn("position", projected[first])
        self.assertEqual(projected[appended]["revision"], 1)
        [order] = [event for event in self.op(3, "board", task=appended)["tasks"][0]["history"] if event["name"] == "research_task_ordered"]
        self.assertEqual(order["data"], {"actor": receiver, "revision": 1, "position": 1025})

    def test_private_todo_publication_binds_source_and_does_not_inherit_acceptance(self):
        plan = self.op(0, "todo_create", request="publish-target", initial=True, phases=[])["plan"]
        source = {"session": "root", "entry": "private-branch-entry",
                  "origin": {"kind": "legacy", "session": "root", "entry": "omp-legacy-entry"}}
        request = {"request": "publish-private", "plan": plan, "expected": 1, "source": source,
                   "phases": [{"name": "Verification", "items": ["Record duplicate legacy work", "Record duplicate legacy work"]}]}
        with self.assertRaisesRegex(TaskError, "source belongs to another session"):
            self.op(1, "todo_create", **request)
        result = self.op(0, "todo_create", **request)
        self.assertEqual((result["plan"], len(set(result["tasks"]))), (plan, 2))
        with Store(self.project, read_only=True) as store:
            before = tuple(store.db.iterdump())
        self.assertEqual(self.op(0, "todo_create", **request), result)
        with self.assertRaisesRegex(TaskError, "binds different content"):
            self.op(0, "todo_create", **{**request, "source": {**source, "entry": "another-snapshot"}})
        with Store(self.project, read_only=True) as store:
            self.assertEqual(tuple(store.db.iterdump()), before)
        for task in result["tasks"]:
            [work] = self.op(0, "board", task=task, revision=1)["tasks"]
            self.assertEqual((work["selected_revision"]["todo_source"], work["state"], work.get("review")),
                             (source, "queued", None))
        leaf = result["tasks"][0]
        self.op(0, "finish", **self.op(0, "claim", task=leaf, expected=1), result="Rechecked imported work")
        self.assertEqual(self.op(0, "deliverable", task=leaf),
                         {"result": "Rechecked imported work", "independently_accepted": False})

    def test_native_todo_bridge_bootstraps_and_joins_only_approved_family(self):
        fresh = self.root / "fresh-todo"
        fresh.mkdir()
        driver = [sys.executable, "-B", str(TOOLS / "tasks.py"), "--project", str(fresh), "collaborate"]
        main, peer, nested = self.origins

        def call(origin, request, items, expected=0):
            data = {"request": request, "phases": [{"name": "Tasks", "items": items}]}
            result = subprocess.run(driver, input=json_text({"origin": origin, "action": "todo_create", "data": data}),
                                    capture_output=True, encoding="utf-8", timeout=8)
            self.assertEqual(result.returncode, expected, result.stderr)
            return json.loads(result.stdout) if expected == 0 else result.stderr

        self.assertIn("no tasks registered", call(peer, "early-peer", ["Peer work"], expected=2))
        self.assertIn("original work", call(main, "bad-init", ["Valid work", "\0"], expected=2))
        self.assertFalse((fresh / ".ru-tasks").exists())
        created = call(main, "main", ["Gather observations"])
        self.assertIn("parent has not joined", call(nested, "early-nested", ["Child work"], expected=2))
        auth_read = subprocess.run(driver, input=json_text({"origin": peer, "action": "todo_board", "data": {}}),
                                   capture_output=True, encoding="utf-8", timeout=8)
        self.assertEqual((auth_read.returncode, auth_read.stdout), (2, ""))
        self.assertIn("join the project first", auth_read.stderr)
        self.assertIn("outside the collaboration role", call({**peer, "role": "research-falsifier"}, "blind", ["Denied"], expected=2))
        appended = call(peer, "peer", ["Check a counterexample"])
        self.assertEqual(appended["plan"], created["plan"])
        with Store(fresh, read_only=True) as store:
            rows = store.tasks()
            self.assertEqual(len(rows), 4)
            self.assertEqual(rows[created["tasks"][0]]["spec"]["parent"], rows[appended["tasks"][0]]["spec"]["parent"])
            self.assertEqual(len(Project(store).snapshot()["members"]), 2)

    def test_define_reports_invalid_batch_and_preserves_valid_optional_fields(self):
        source = self.project / "measurements.txt"
        source.write_text("12 mm\n", encoding="ascii")
        with Store(self.project) as store, store.tx():
            Project(store).evidence.publish({"id": "measurement", "expected": 0, "subject": "length",
                "acquisition": "control run", "unit": "mm", "category": "observation", "path": source.name,
                "sha256": sha256(source), "lines": [1, 1]})

        driver = [sys.executable, "-B", str(TOOLS / "tasks.py"), "--project", str(self.project), "collaborate"]

        def define(tasks):
            return subprocess.run(driver, input=json_text({"origin": self.origins[1], "action": "define", "data": {"tasks": tasks}}),
                                  capture_output=True, encoding="utf-8", timeout=8)

        def ledger():
            with Store(self.project, read_only=True) as store:
                return tuple(store.db.iterdump())

        group = {"id": "stage", "work": "Calibration", "group": True, "phase": "测量"}
        control = {"id": "control", "parent": "stage", "work": "Calibrate the instrument",
                   "spec": {"acceptance": "Verify the zero reading"}}
        deps = [{"task": "control", "require": "acceptance"}, {"task": "existing", "require": "execution"}]
        spec = {"context": "Room temperature", "goal": "Estimate drift", "constraints": "Preserve raw readings",
                "deliverables": "Drift estimate", "acceptance": "Check against the reference"}
        check = {"id": "drift", "title": "Instrument drift", "parent": "stage", "work": "Estimate drift from the readings",
                 "deps": deps, "evidence": [["measurement", 1]], "spec": spec, "phase": "测量"}
        replica = {**check, "id": "replica"}
        before = ledger()
        for batch, path, field in (
            ([group, control, {"id": check["id"], "title": check["title"], "spec": spec}, replica],
             "data.tasks[2].work", "spec.goal"),
            ([group, control, {**check, "spec": {**spec, "review": "Check the result"}}, replica],
             "data.tasks[2].spec", '"review"'),
            ([group, control, check, replica], "data.tasks[3] (replica)", "drift"),
        ):
            result = define(batch)
            self.assertEqual((result.returncode, result.stdout), (2, ""), result.stderr)
            self.assertIn(f"Research Ultra: define rejected: {path}", result.stderr)
            self.assertIn(field, result.stderr)
            self.assertEqual(ledger(), before)

        batch = [group, control, check, {**replica, "replication": "Independently acquired calibration series"}]
        result = define(batch)
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout)["registered"], [task["id"] for task in batch])
        [stage] = self.op(1, "board", task="stage")["tasks"]
        self.assertEqual((stage["state"], stage["phase"]), ("group", group["phase"]))
        [saved] = self.op(1, "board", task="replica")["tasks"]
        self.assertEqual({key: saved[key] for key in batch[-1]}, batch[-1])
        self.assertEqual(self.op(1, "define", tasks=batch), {"registered": []})

    def test_legacy_todo_restores_work_from_a_matching_redeclaration(self):
        task = {"id": "audit", "work": "Compare  both rank explanations.\nPreserve the control."}
        self.op(0, "define", tasks=[task])
        claim = self.op(1, "claim", task="audit")
        with Store(self.project) as store:
            store.db.execute("DELETE FROM ru_todo_revisions WHERE task=?", ("audit",))
        mixed = next(row for row in self.todo()["tasks"] if row["id"] == "audit")
        self.assertEqual((mixed["creator"], mixed["creator_root"], mixed["owner"], mixed["revision"]),
                         (self.members[0], "root", self.members[1], 1))
        with Store(self.project) as store:
            store.db.execute("ALTER TABLE ru_assignments DROP COLUMN work_json")
            store.db.execute("DROP TABLE ru_todo_revisions")
            store.db.execute("DROP TRIGGER ru_todo_respect_offer")
            store.db.execute("DROP TRIGGER ru_todo_consume_offer")
            store.db.execute("DROP TABLE ru_todo_assignees")
            store.db.execute("DROP INDEX ru_task_history")
        legacy_projection = next(row for row in self.todo()["tasks"] if row["id"] == "audit")
        self.assertEqual(legacy_projection, mixed)
        with Store(self.project, read_only=True) as store:
            project = Project(store)
            actor, main = project.participant(self.origins[2], join=False)
            [legacy] = project.execute(actor, main, "board", {"task": "audit"})["tasks"]
        self.assertIsNone(legacy["work"])
        with self.assertRaisesRegex(TaskError, "task identity or evidence closure changed"):
            self.op(0, "define", tasks=[{**task, "work": "Replace the control."}])
        self.assertEqual(self.op(0, "define", tasks=[task]), {"registered": []})
        self.op(0, "define", tasks=[{**task, "work": " ".join(task["work"].lower().split())}])
        [restored] = self.op(2, "board", task="audit")["tasks"]
        self.assertEqual(restored, {**legacy, "work": task["work"]})
        self.op(1, "finish", **claim, result="Both controls recovered.")

    def test_long_markdown_collaboration_uses_revision_cas_and_exact_history(self):
        original = "  # 研究条件 · Δ\r\n\r\n" + ("- 比较 $\\Delta=0$；保留反例 🌗。\n" * 340) + "\n末尾  "
        specification = {"context": "  两个数据集\n", "goal": "解释共轭对称性", "constraints": "保留阴性对照",
                         "deliverables": "公式与误差表", "acceptance": "独立核对奇异值排序"}
        self.op(1, "define", tasks=[{"id": "rank", "work": original, "title": "比较机制", "spec": specification, "phase": "理论"}])
        summary = next(row for row in self.op(2, "join")["tasks"] if row["id"] == "rank")
        self.assertEqual(summary["work"], original[:240])
        self.assertTrue(summary["work_truncated"])
        self.assertEqual(summary["work_locator"], {"task": "rank"})
        self.assertNotIn("spec", summary)
        with self.assertRaisesRegex(TaskError, "outside your Todo scope"):
            self.op(2, "revise", task="rank", expected=1, reason="Unauthorized", changes={"title": "Other"})
        barrier = Barrier(2)

        def revise(index):
            barrier.wait(timeout=3)
            work = original + f"\n### 额外控制 {index}  "
            try:
                self.op(index, "revise", task="rank", expected=1, reason=f"Add control {index}", changes={"work": work})
                return work
            except TaskError as error:
                self.assertEqual(str(error), "task revision changed")
                return None

        with ThreadPoolExecutor(2) as pool:
            [committed] = [work for work in pool.map(revise, (0, 1)) if work is not None]
        args = {"origin": self.origins[2], "action": "board", "data": {"task": "rank", "revision": 1}}
        opened = subprocess.run([sys.executable, "-B", str(TOOLS / "tasks.py"), "--project", str(self.project), "collaborate"],
                                input=json_text(args), capture_output=True, encoding="utf-8", timeout=8)
        self.assertEqual(opened.returncode, 0, opened.stderr)
        [current] = json.loads(opened.stdout)["tasks"]
        self.assertEqual((current["revision"], current["work"], current["spec"]), (2, committed, specification))
        self.assertEqual(current["selected_revision"]["work"], original)
        self.assertEqual(current["creator"], self.members[1])
        self.assertEqual([item["name"] for item in current["history"]], ["research_task_revised", "research_task_defined"])
        with self.assertRaisesRegex(TaskError, "task revision changed"):
            self.op(2, "claim", task="rank", expected=1)
        for equivalent in (original, committed):
            with self.assertRaisesRegex(TaskError, "equivalent work already exists: rank"):
                self.op(0, "define", tasks=[{"id": "duplicate", "work": equivalent}])
        self.assertEqual(self.op(2, "define", tasks=[{"id": "replica", "work": original, "replication": "held-out sequence"}]),
                         {"registered": ["replica"]})

    def test_group_hierarchy_and_offer_do_not_create_reservations(self):
        self.op(0, "define", tasks=[{"id": "phase", "work": "Mechanics", "phase": "理论", "group": True},
            {"id": "branch", "parent": "phase", "work": "Rival designs", "group": True},
            {"id": "summary", "parent": "branch", "work": "Synthesize both tests", "deps": [{"task": "leaf", "require": "execution"}]},
            {"id": "leaf", "parent": "summary", "work": "Run a distinct negative control"}])
        with self.assertRaisesRegex(TaskError, "dependency or parent cycle"):
            self.op(0, "revise", task="phase", expected=1, reason="Try nested phase", changes={"parent": "leaf"})
        with self.assertRaisesRegex(TaskError, "dependency or parent cycle"):
            self.op(0, "revise", task="leaf", expected=1, reason="Try reverse dependency",
                    changes={"deps": [{"task": "summary", "require": "execution"}]})
        with self.assertRaisesRegex(TaskError, "cannot target presentation groups"):
            self.op(0, "revise", task="leaf", expected=1, reason="Try presentation group as gate",
                    changes={"deps": [{"task": "phase", "require": "execution"}]})
        with self.assertRaisesRegex(TaskError, "no longer queued"):
            self.op(0, "claim", task="branch")
        offered = self.op(0, "assign", task="leaf", expected=1, fence=0, to=self.members[2])
        with self.assertRaisesRegex(TaskError, "task generation changed"):
            self.op(0, "assign", task="leaf", expected=1, fence=0, to=self.members[1])
        with self.assertRaisesRegex(TaskError, "assigned to another Agent"):
            self.op(1, "claim", task="leaf")
        [leaf] = self.op(1, "board", task="leaf")["tasks"]
        self.assertEqual((leaf["state"], leaf["owner"], leaf["assignee"]), ("queued", None, self.members[2]))
        self.assertEqual(self.op(1, "board")["agent_slots"]["in_use"], 0)
        claim = self.op(2, "claim", task="leaf", expected=1)
        self.assertEqual(claim["fence"], offered["fence"] + 1)
        self.op(2, "checkpoint", **claim, expected=0, action="retain", focus="baseline", next="derive",
                obligations=["preserve both controls"])
        patch_task = {"task": "leaf", "expected": 1, "reason": "Add a matched control", "changes": {"work": "Run both matched controls"}}
        with self.assertRaisesRegex(TaskError, "current owner must release"):
            self.op(0, "revise", **patch_task, fence=claim["fence"])
        with self.assertRaisesRegex(TaskError, "claim generation"):
            self.op(2, "revise", **patch_task)
        self.op(2, "revise", **patch_task, fence=claim["fence"])
        with self.assertRaisesRegex(TaskError, "stale claim"):
            self.op(2, "finish", **claim, result="Obsolete finding")
        self.assertEqual(self.op(2, "restore", task="leaf")["status"], "checkpoint_task_revised")
        self.op(2, "finish", **self.op(2, "claim", task="leaf", expected=2), result="Controls independently recorded")
        with Store(self.project, read_only=True) as store:
            by_id = {row["id"]: row for row in view(store)["tasks"]}
        self.assertEqual((by_id["phase"]["phase"], by_id["phase"]["group"], by_id["branch"]["state"]), ("理论", True, "group"))
        self.assertEqual((by_id["leaf"]["finisher"], by_id["leaf"]["review"], by_id["leaf"]["revision"]),
                         (self.members[2], "delivered", 2))
        self.assertNotIn("blocked", by_id["summary"])
        self.assertNotIn("work", by_id["leaf"])
        self.assertNotIn("assignee", by_id["leaf"])

    def test_reopen_archives_withdrawn_gate_and_does_not_revive_stale_claim(self):
        source = self.project / "measurements.txt"
        source.write_text("8 mm\n", encoding="utf-8")
        evidence = {"id": "control", "subject": "instrument", "acquisition": "series", "unit": "mm",
                    "category": "observation", "path": source.name, "lines": [1, 1]}
        with Store(self.project) as store, store.tx():
            Project(store).evidence.publish(evidence | {"expected": 0, "sha256": sha256(source)})
        self.op(0, "define", tasks=[{"id": "measure", "work": "Assess the control", "evidence": [["control", 1]],
                                    "spec": {"acceptance": "An independent comparison"}},
            {"id": "follower", "work": "Check relative sensitivity", "deps": [{"task": "measure", "require": "acceptance"}]}])
        self.op(1, "finish", **self.op(1, "claim", task="measure"), result="Eight millimetres")
        [measured] = self.op(0, "board", task="measure")["tasks"]
        self.assertEqual(measured["review"], "awaiting_review")
        proof = self.project / "proof.txt"
        proof.write_text("Independent comparison", encoding="utf-8")
        with Store(self.project) as store:
            attest(store, "measure", "acceptance", proof.name)
        stale = self.op(2, "claim", task="follower")
        source.write_text("13 mm\n", encoding="utf-8")
        with Store(self.project) as store, store.tx():
            Project(store).evidence.publish(evidence | {"expected": 1, "sha256": sha256(source)})
        [invalid] = self.op(0, "board", task="measure")["tasks"]
        self.assertEqual((invalid["state"], invalid["review"]), ("invalid_evidence", "invalid_evidence"))
        with self.assertRaisesRegex(TaskError, "invalid_evidence"):
            self.op(2, "finish", **stale, result="Late work")
        with self.assertRaisesRegex(TaskError, "not current"):
            self.op(0, "reopen", task="measure", expected=1, reason="Use the corrected control")
        with self.assertRaisesRegex(TaskError, "requires a current replacement"):
            self.op(0, "reopen", task="measure", expected=1, reason="Use no control", changes={"evidence": []})
        renewed = self.op(0, "reopen", task="measure", expected=1, reason="Use the corrected control",
                          changes={"evidence": [["control", 2]]})
        self.assertEqual((renewed["state"], renewed["revision"]), ("queued", 2))
        self.op(2, "release", **stale)
        with self.assertRaisesRegex(TaskError, "task revision changed"):
            self.op(0, "reopen", task="measure", expected=1, reason="Replay the older request")
        with self.assertRaisesRegex(TaskError, "no current deliverable"):
            self.op(0, "deliverable", task="measure")
        [new] = self.op(1, "board", task="measure", revision=1)["tasks"]
        outcome = new["selected_revision"]["outcome"]
        self.assertEqual((outcome["finding"], outcome["evidence"], new["evidence"]),
                         ("Eight millimetres", [["control", 1]], [["control", 2]]))
        self.assertEqual(outcome["gates"]["acceptance"]["sha256"], sha256(proof))
        self.op(1, "finish", **self.op(1, "claim", task="measure", expected=2), result="Thirteen millimetres")
        with self.assertRaisesRegex(TaskError, "not signed or revoked"):
            self.op(2, "claim", task="follower")
        self.assertFalse(self.op(0, "deliverable", task="measure")["independently_accepted"])

    def test_rejected_science_reopens_as_preregistered_successor_atomically(self):
        self.op(0, "define", tasks=[{"id": "experiment", "work": "Discriminate the two rank mechanisms"}])
        self.op(0, "science_question", id="rank", question="Does rank fall under masking?", scope="synthetic matrices",
                hypotheses=[{"id": "stable", "mechanism": "redundancy", "conditions": "masked", "falsifier": "rank falls"},
                            {"id": "drop", "mechanism": "sole support", "conditions": "masked", "falsifier": "rank retained"}])
        science = {"question": "rank", "intervention": "Mask one column", "controls": {"positive": "rank one", "negative": "zero matrix"},
                   "stop": "Check all frozen matrices", "outcomes": ["up", "down"], "predictions": {"stable": ["up"], "drop": ["down"]},
                   "upper": {"seconds": 8, "quota": 0, "gpu_seconds": 0}}
        protocol = self.op(0, "science_experiment", **science, id="contrast", task="experiment")["protocol"]
        with self.assertRaisesRegex(TaskError, "research protocol is frozen"):
            self.op(0, "revise", task="experiment", expected=1, reason="Change registered work", changes={"work": "Omit the negative control"})
        self.op(1, "finish", **self.op(1, "claim", task="experiment"), result="Contrast was inconclusive")
        review = self.project / "review.json"
        checks = {axis: {"passed": axis != "fairness", "witness": "deliverable", "observation": "Exact countercheck"} for axis in AXES}
        review.write_text(json_text({"protocol": protocol, "checks": checks, "failure": "design", "note": "Mask both regimes"}), encoding="ascii")
        with Store(self.project) as store:
            attest(store, "experiment", "evidence", review.name)
        [before] = self.op(0, "board", task="experiment")["tasks"]
        self.assertEqual(before["review"], "rejected")
        args = {"task": "experiment", "expected": 1, "reason": "Retest under the matched control", "successor": "new-experiment"}
        with self.assertRaisesRegex(TaskError, "unknown research question"):
            self.op(0, "reopen", **args, science=science | {"id": "matched", "question": "missing"})
        self.assertEqual(self.op(0, "board", task="experiment")["tasks"], [before])
        with self.assertRaisesRegex(TaskError, "unknown task"):
            self.op(0, "board", task="new-experiment")
        updated = self.op(0, "reopen", **args, science=science | {"id": "matched", "intervention": "Mask both regimes"})
        self.assertEqual((updated["successor"], updated["state"], updated["revision"]), ("new-experiment", "invalid_evidence", 2))
        [history] = self.op(0, "board", task="experiment", revision=1)["tasks"]
        self.assertEqual(history["selected_revision"]["outcome"]["finding"], "Contrast was inconclusive")
        with Store(self.project) as store:
            self.assertEqual(store.gates()[("experiment", "evidence")]["science_protocol"], protocol)
        self.op(2, "finish", **self.op(2, "claim", task="new-experiment", expected=1), result="Matched comparison delivered")
        [new] = self.op(0, "board", task="new-experiment")["tasks"]
        self.assertEqual(new["review"], "awaiting_review")

    def test_operator_message_metadata_is_root_scoped_and_idempotent(self):
        root = {"session": "another-root", "root": "another-root", "native": "Another", "role": "main", "depth": 0}
        self.origins.append(root)
        other = self.op(3, "join")["actor"]
        data = {"task": "existing", "key": "counterexample", "text": "Use the counterexample with a rank-one control.",
                "topic": "falsification", "visibility": "operator"}
        with self.assertRaisesRegex(TaskError, "direct same-root recipient"):
            self.op(1, "send", **data, to=other)
        with self.assertRaisesRegex(TaskError, "direct same-root recipient"):
            self.op(1, "send", **data, to="team")
        first = self.op(1, "send", **data, to=self.members[2])
        self.assertTrue(self.op(1, "send", **data, to=self.members[2])["duplicate"])
        with self.assertRaisesRegex(TaskError, "different content"):
            self.op(1, "send", **(data | {"visibility": "private"}), to=self.members[2])
        [received] = self.op(2, "inbox")["messages"]
        self.assertEqual((received["id"], received["topic"], received["visibility"], received["body"]),
                         (first["message"], "falsification", "operator", data["text"]))
        self.assertEqual(self.op(0, "inbox")["messages"], [])
        self.assertEqual(self.op(3, "inbox")["messages"], [])

    def test_same_evidence_revision_fences_legacy_checkpoint_reader(self):
        source = self.project / "checkpoint-source.txt"
        source.write_text("Fixed scope evidence\n", encoding="ascii")
        with Store(self.project) as store, store.tx():
            Project(store).evidence.publish({"id": "fixed", "expected": 0, "category": "observation",
                "subject": "fixed source", "unit": "integer", "acquisition": "baseline", "path": source.name,
                "sha256": sha256(source), "lines": [1, 1]})
        evidence = [["fixed", 1]]
        self.op(0, "define", tasks=[{"id": "solver", "work": "Use the old research plan", "evidence": evidence}])
        claim = self.op(1, "claim", task="solver")
        prior = self.op(1, "checkpoint", **claim, expected=0, action="offload", focus="Old plan", next="Old next step",
                        obligations=["Old obligations"])
        self.op(1, "release", **claim)
        self.op(0, "revise", task="solver", expected=1, reason="Update the plan without replacing evidence",
                changes={"work": "Use the new research plan"})
        with Store(self.project, read_only=True) as store:
            # This is the 0.2.2 read path. It knows the old checkpoint table and can still validate the same evidence.
            row = store.db.execute("SELECT * FROM ru_checkpoints WHERE task=? ORDER BY revision DESC LIMIT 1", ("solver",)).fetchone()
            body = json.loads(row["body"])
            Project(store).evidence.check(body["evidence"], verify=True)
            self.assertEqual(row["revision"], 1)
            self.assertEqual(body, {"evidence": evidence, "status": "checkpoint_task_revised", "task_revision": 2})
            archived = store.db.execute("SELECT a.body,e.name FROM ru_checkpoint_archive a JOIN events e ON e.seq=a.invalidated_by "
                                        "WHERE a.task=? AND a.revision=?", ("solver", 1)).fetchone()
            self.assertEqual((fingerprint(json.loads(archived["body"])), archived["name"]),
                             (prior["digest"], "research_task_revised"))
        self.assertEqual(self.op(1, "restore", task="solver"), {"task": "solver", "revision": 1, "status": "checkpoint_task_revised"})
        fresh = self.op(1, "claim", task="solver", expected=2)
        with self.assertRaisesRegex(TaskError, "current offload checkpoint required"):
            self.op(1, "offload_ready", **fresh)
        self.op(1, "checkpoint", **fresh, expected=1, action="retain", focus="New plan", next="New next step",
                obligations=["New obligations"])
        self.assertEqual(self.op(1, "restore", task="solver")["next"], "New next step")

    def test_concurrent_claim_capacity_transfer_and_aba(self):
        self.op(0, "define", tasks=[{"id": "solver", "work": "first mechanism"}, {"id": "rival", "work": "rival mechanism"}])
        command = self.command("worker", "env", "worker.out")
        command["resources"]["agent"] = 1
        with Store(self.project) as store:
            store.submit(self.plan(command))
            store.approve(["worker"])
        ready = Barrier(2)

        def try_claim(index):
            ready.wait(timeout=3)
            try:
                return index, self.op(index, "claim", task="solver")
            except TaskError as error:
                self.assertIn("already claimed", str(error))
                return index, None

        with ThreadPoolExecutor(2) as pool:
            results = list(pool.map(try_claim, (1, 2)))
        [(owner, claim)] = [(i, result) for i, result in results if result is not None]
        self.assertEqual(claim, {"task": "solver", "fence": 1})
        with self.assertRaisesRegex(TaskError, "reserved"):
            self.op(0, "claim", task="rival")
        self.assertEqual(self.run_tasks("worker")["targets"], {"worker": "queued"})
        self.assertFalse((self.project / "worker.out").exists())
        self.op(owner, "release", **claim)
        next_claim = self.op(0, "claim", task="solver")
        self.op(0, "transfer", **next_claim, to=self.members[owner])
        with self.assertRaisesRegex(TaskError, "stale claim"):
            self.op(owner, "finish", **claim, result="stale result")
        current = self.op(owner, "claim", task="solver")
        self.op(owner, "finish", **current, result="current result")
        self.assertEqual(self.op(2, "deliverable", task="solver"), {"result": "current result", "independently_accepted": False})
        with self.assertRaisesRegex(TaskError, "equivalent work"):
            self.op(0, "define", tasks=[{"id": "redundant", "work": "FIRST   mechanism"}])
        self.assertNotIn("redundant", [row["id"] for row in self.op(0, "board")["tasks"]])
        self.assertEqual(self.run_tasks("worker")["targets"], {"worker": "succeeded"})
        # Permuting equivalent typed prerequisites must not allocate a second task.
        deps = [{"task": name, "require": "execution"} for name in ("worker", "solver")]
        self.op(0, "define", tasks=[{"id": "postcheck", "work": "check both results", "deps": deps}])
        with self.assertRaisesRegex(TaskError, "equivalent work already exists: postcheck"):
            self.op(1, "define", tasks=[{"id": "duplicate", "work": "check both results", "deps": deps[::-1]}])
        self.assertEqual(self.op(2, "claim", task="postcheck")["fence"], 1)

    def test_direct_mail_persists_until_own_ack_and_scope(self):
        first = self.op(1, "send", to=self.members[2], key="diagnostic-1", text="Current calibration uses millimetres.", priority=2)
        repeat = self.op(1, "send", to=self.members[2], key="diagnostic-1", text="Current calibration uses millimetres.", priority=2)
        self.assertEqual(first["message"], repeat["message"])
        self.assertTrue(repeat["duplicate"])
        with self.assertRaisesRegex(TaskError, "different content"):
            self.op(1, "send", to=self.members[2], key="diagnostic-1", text="changed")
        self.assertEqual(self.op(0, "inbox")["messages"], [])
        self.assertEqual(self.op(0, "inbox_tip"), {"latest": None})
        self.assertEqual(self.op(2, "inbox_tip"), {"latest": first["message"]})
        with self.assertRaisesRegex(TaskError, "not addressed"):
            self.op(0, "ack", messages=[first["message"]])
        message, = self.op(2, "inbox")["messages"]
        self.assertEqual(message["body"], "Current calibration uses millimetres.")
        self.assertEqual(self.op(2, "inbox")["messages"], [message])
        self.op(2, "ack", messages=[message["id"]])
        self.assertEqual(self.op(2, "inbox")["messages"], [])
        self.assertEqual(self.op(2, "inbox_tip"), {"latest": None})
        self.op(2, "subscribe", task="existing")
        sent = self.op(1, "send", to="subscribers", task="existing", key="concern", text="Independent control missing.")
        self.assertEqual(sent["recipients"], [self.members[2]])
        self.op(2, "unsubscribe", task="existing")
        self.assertEqual(self.op(2, "inbox")["messages"][0]["id"], sent["message"])
        with self.assertRaisesRegex(TaskError, "no distinct recipient"):
            self.op(1, "send", to="subscribers", task="existing", key="later", text="Read the new version.")
        self.origins.append({**self.origins[2], "role": "research-falsifier"})
        with self.assertRaisesRegex(TaskError, "outside the collaboration role"):
            self.op(3, "join")

    def test_evidence_correction_fences_cpu_and_late_agent_result(self):
        evidence = self.project / "acquisition.txt"
        evidence.write_text("sensor 8\n", encoding="utf-8")
        props = {"id": "calibration", "subject": "instrument", "acquisition": "series-a", "unit": "mm",
                 "category": "observation", "sha256": sha256(evidence), "path": evidence.name, "lines": [1, 1]}
        with Store(self.project) as store, store.tx():
            index = Project(store).evidence
            index.publish({**props, "expected": 0})
            index.publish({**props, "id": "control", "acquisition": "series-b", "expected": 0})
        self.op(0, "define", tasks=[{"id": "evaluate", "work": "use calibration", "evidence": [["calibration", 1], ["control", 1]]},
                                    {"id": "pending", "work": "try rival", "evidence": [["calibration", 1]]}])
        no_headroom = self.op(1, "claim_with_evidence", task="evaluate", bytes=0)
        self.assertEqual(no_headroom["carry"], {"status": "unverified_or_insufficient_headroom"})
        first = self.op(1, "claim_with_evidence", task="evaluate", bytes=20)
        self.assertEqual(first["carry"]["status"], "unavailable")
        claim = self.op(1, "claim_with_evidence", task="evaluate", bytes=4096)
        self.assertEqual(claim["fence"], first["fence"])
        self.assertEqual(claim["fence"], no_headroom["fence"])
        self.assertEqual(claim["carry"]["status"], "ready")
        claim = {key: claim[key] for key in ("task", "fence")}
        packet = self.op(1, "packet", task="evaluate", bytes=4096)["records"]
        self.assertEqual([x["acquisition"] for x in packet], ["series-a", "series-b"])
        self.assertEqual(packet[0]["text"], packet[1]["text"])
        with self.assertRaisesRegex(TaskError, "exceeds packet headroom"):
            self.op(1, "packet", task="evaluate", bytes=20)
        self.op(1, "checkpoint", **claim, expected=0, action="append", focus="complete control", next="repeat with revision",
                obligations=["compare both acquisitions"])
        self.op(1, "transfer", **claim, to=self.members[2])
        self.assertEqual(self.op(2, "restore", task="evaluate")["obligations"], ["compare both acquisitions"])
        self.op(2, "finish", **self.op(2, "claim", task="evaluate"), result="comparison using v1")
        (self.project / "accepted.txt").write_text("Reviewed the independent controls.", encoding="utf-8")
        downstream = self.command("followup", "env", "followup.out", deps=[{"task": "evaluate", "require": "acceptance"}])
        with Store(self.project) as store:
            store.submit(self.plan(downstream))
            store.approve(["followup"])
            attest(store, "evaluate", "acceptance", "accepted.txt")
        self.assertTrue(self.op(0, "deliverable", task="evaluate")["independently_accepted"])
        pending = self.op(1, "claim", task="pending")
        self.op(1, "checkpoint", **pending, expected=0, action="offload", focus="rival", next="recheck calibration",
                obligations=["preserve the current calibration"])
        with Store(self.project) as store:
            store.approve(["existing"])
            external(store, "existing", reference="independent-work")
        with self.assertRaisesRegex(TaskError, "pending project work"):
            self.op(1, "offload_ready", **pending)
        with Store(self.project) as store:
            external(store, "existing")
        self.assertEqual(self.op(1, "offload_ready", **pending)["action"], "offload")
        with Store(self.project) as store, store.tx():
            Project(store).evidence.publish({**props, "expected": 1, "acquisition": "corrected series"})
        with self.assertRaisesRegex(TaskError, "not current"):
            self.op(2, "restore", task="evaluate")
        with self.assertRaisesRegex(TaskError, "not current"):
            self.op(1, "offload_ready", **pending)
        with self.assertRaisesRegex(TaskError, "not current"):
            self.op(1, "finish", **pending, result="late completion")
        self.assertEqual(self.run_tasks("followup")["targets"], {"followup": "queued"})
        self.assertFalse((self.project / "followup.out").exists())
        self.assertEqual(self.op(0, "knowledge", query="series-b")["matches"][0]["version"], 1)

    def test_offload_authorization_expires_before_the_next_claim_or_checkpoint(self):
        source = self.project / "control.txt"
        source.write_bytes(b"193 mm\n")
        with Store(self.project) as store, store.tx():
            Project(store).evidence.publish({"id": "negative", "expected": 0, "category": "negative",
                "subject": "acceptance control", "unit": "mm", "acquisition": "fixture-a", "path": source.name,
                "sha256": sha256(source), "lines": [1, 1]})
        self.op(0, "define", tasks=[{"id": "phase", "work": "check scope"},
                                    {"id": "leaf", "parent": "phase", "work": "independent acquisition"}])
        claim = self.op(1, "claim", task="phase")
        checkpoint = {"focus": "current source", "next": "check bounds", "obligations": ["compare the 200 mm limit"]}
        self.op(1, "checkpoint", **claim, expected=0, action="offload", **checkpoint)
        with self.assertRaisesRegex(TaskError, "all project Agent claims are reserved"):
            self.op(2, "claim", task="leaf")
        self.op(1, "release", **claim)
        self.op(2, "finish", **self.op(2, "claim", task="leaf"), result="Independent result")
        self.op(0, "science_question", id="first", question="Does the control meet the limit?", scope="millimetres",
                hypotheses=[{"id": "within", "mechanism": "bounded response", "conditions": "current acquisition", "falsifier": "above 200"},
                            {"id": "above", "mechanism": "unbounded response", "conditions": "current acquisition", "falsifier": "at most 200"}])
        self.op(0, "science_experiment", id="limit", task="phase", question="first", intervention="read the exact control",
                controls={"positive": "200 mm", "negative": "201 mm"}, stop="read once", outcomes=["pass", "fail"],
                predictions={"within": ["pass"], "above": ["fail"]}, upper={"seconds": 5, "quota": 0, "gpu_seconds": 0},
                evidence=[["negative", 1]])
        fresh = self.op(1, "claim", task="phase")
        self.assertEqual(fresh["fence"], 3)
        stale = {"task": "phase", "revision": 1, "status": "checkpoint_evidence_changed"}
        self.assertEqual(self.op(1, "restore", task="phase"), stale)
        self.assertEqual(self.op(1, "restore_with_evidence", task="phase", bytes=0),
                         {**stale, "carry": {"status": "unverified_or_insufficient_headroom"}})
        renewed = self.op(1, "restore_with_evidence", task="phase", bytes=4096)
        current = renewed.pop("carry")
        self.assertEqual(renewed, stale)
        self.assertEqual([(r["id"], r["version"], r["text"]) for r in current["records"]], [("negative", 1, "193 mm\n")])
        with self.assertRaisesRegex(TaskError, "stale claim"):
            self.op(1, "finish", **claim, result="old conclusion")
        with self.assertRaisesRegex(TaskError, "current offload checkpoint required"):
            self.op(1, "offload_ready", **fresh)
        self.op(1, "checkpoint", **fresh, expected=1, action="offload", **checkpoint)
        self.assertEqual(self.op(1, "offload_ready", **fresh, revision=2)["evidence"], [["negative", 1]])
        restored = self.op(1, "restore_with_evidence", task="phase", bytes=4096)
        carried = restored.pop("carry")
        self.assertEqual(self.op(1, "restore", task="phase"), restored)
        self.assertEqual(restored["evidence"], [["negative", 1]])
        self.assertEqual(carried["records"][0]["text"], "193 mm\n")
        self.op(1, "checkpoint", **fresh, expected=2, action="retain", **checkpoint)
        with self.assertRaisesRegex(TaskError, "current offload checkpoint required"):
            self.op(1, "offload_ready", **fresh, revision=2)

    def test_reattest_same_proof_at_same_time_has_new_generation(self):
        def work(name, **kwargs):
            return self.command(name, "env", f"{name}.out", **kwargs)
        with Store(self.project) as store:
            store.submit(self.plan(work("source"), work("derived", deps=[{"task": "source", "require": "acceptance"}]),
                                   work("descendant", deps=[{"task": "derived", "require": "execution"}])))
            store.approve(["source", "derived", "descendant"])
        self.run_tasks("source")
        (self.project / "proof.txt").write_text("independent", encoding="utf-8")
        with patch("task_protocol.wall", return_value=12345.0):
            with Store(self.project) as store:
                attest(store, "source", "acceptance", "proof.txt")
            self.assertEqual(self.run_tasks("derived")["targets"], {"derived": "succeeded"})
            with Store(self.project) as store:
                attest(store, "source", "acceptance", None)
                attest(store, "source", "acceptance", "proof.txt")
        self.assertEqual(self.run_tasks("descendant")["targets"], {"descendant": "queued"})

    def test_withdrawn_approval_during_external_adoption(self):
        with Store(self.project) as store:
            store.approve(["existing"])
        before_tx, release = Event(), Event()
        normal_tx = Store.tx
        intercept = ContextVar("intercept", default=False)

        def synchronized(store):
            if intercept.get():
                before_tx.set()
                self.assertTrue(release.wait(3))
            return normal_tx(store)

        def adopt():
            intercept.set(True)
            with Store(self.project) as store:
                external(store, "existing", reference="already-running")

        with patch.object(Store, "tx", synchronized), ThreadPoolExecutor(1) as pool:
            attempt = pool.submit(adopt)
            try:
                self.assertTrue(before_tx.wait(3))
                with Store(self.project) as store:
                    store.approve(["existing"], approved=False)
            finally:
                release.set()
            with self.assertRaisesRegex(TaskError, "approval"):
                attempt.result(timeout=3)
        self.assertEqual(self.op(0, "board")["tasks"][0]["state"], "queued")

    def test_executable_composition_and_scoped_experience(self):
        definitions = {"reference": ("base.py", "sum(x*x for x in values)"),
                       "invariant": ("invariant.py", "sum(map(lambda x: x*x, values))"),
                       "domain": ("domain.py", "sum(x**2 for x in reversed(values))"),
                       "composition": ("solve.py", "sum(map(lambda x: x**2, reversed(values)))")}
        cohorts = {"original": ("collection-a", "1 3 7 12"), "copied": ("COLLECTION-A", "1 3 7 12"),
                   "fresh": ("collection-b", "2 4 8 16"), "changed": ("collection-c", "3 5 9 17"),
                   "manual": ("collection-d", "4 6 10 18"), "legacy": ("collection-old", "1")}
        cohorts["fresh-control"] = cohorts["fresh"]
        with Store(self.project) as store:
            tasks = []
            for cohort, (acquisition, data) in cohorts.items():
                (self.project / cohort).mkdir()
                source = f"{cohort}/cases.txt"
                (self.project / source).write_text(data, encoding="ascii")
                measurement = sha256(self.project / source)
                with store.tx():
                    Project(store).evidence.publish({"id": cohort, "expected": 0, "category": "observation",
                        "subject": "sum of measured squares", "unit": "integer", "acquisition": acquisition,
                        "path": source, "sha256": measurement, "lines": [1, 1]})
                for lane, (script, expression) in definitions.items():
                    if lane == "composition" and cohort in ("copied", "changed"):
                        expression = f"({expression}) + 1"
                    if lane == "reference" and cohort == "copied":
                        expression = "sum(x**2 for x in values)"
                    if lane == "invariant" and cohort != "legacy":
                        expression = f"({expression}) + 1"
                    implementation = f"{cohort}/{script}"
                    (self.project / implementation).write_text(
                        "from pathlib import Path\nimport sys\nvalues = list(map(int, Path('cases.txt').read_text().split()))\n"
                        f"Path(Path(sys.argv[1]).name).write_text(str({expression}))\n", encoding="ascii")
                    name = f"{cohort}-{lane}"
                    output = f"{cohort}/{lane}.out"
                    tasks.append({"id": name, "cwd": cohort, "argv": [sys.executable, "-B", script, output],
                        "timeout": 3, "resources": {"cpu": 1, "ram_mib": 64},
                        "deps": [{"task": f"{cohort}-domain", "require": "acceptance"}]
                        if lane == "composition" and cohort != "legacy" else [],
                        "inputs": {source: measurement, implementation: sha256(self.project / implementation)}, "artifacts": [output]})
            store.submit(self.plan(*tasks))
            store.approve([task["id"] for task in tasks])

        def enroll(cohort):
            return self.op(0, "harness_enroll", id=cohort, family=cohort, cue="arithmetic", context="exact integer sums",
                           reference=f"{cohort}-reference", component="native", acquisitions=[[cohort, 1]])

        def stage(cohort, lane):
            return self.op(1, "harness_stage", episode=cohort, lane=lane, task=f"{cohort}-{lane}", component=lane,
                           rationale="Measure the frozen operation on the registered acquisition.")

        def transfer(cohort):
            return self.op(1, "harness_transfer", episode=cohort, task=f"{cohort}-composition",
                           rationale="Repeat the earlier accepted implementation on the new acquisition.")

        def probe(cohort):
            stage(cohort, "invariant")
            stage(cohort, "domain")
            probes = (f"{cohort}-invariant", f"{cohort}-domain")
            self.assertEqual(self.run_tasks(*probes)["targets"], {task: "succeeded" for task in probes})

        def grade(cohort, expected, lanes=("reference", "composition")):
            for lane in lanes:
                self.assertEqual(int((self.project / cohort / f"{lane}.out").read_text()), expected)
                proof = f"{cohort}-{lane}.proof"
                (self.project / proof).write_text(f"Independent sum of squares {expected}", encoding="ascii")
                with Store(self.project) as store:
                    attest(store, f"{cohort}-{lane}", "acceptance", proof)

        enroll("legacy")
        self.run_tasks("legacy-reference")
        probe("legacy")
        with Store(self.project) as store, store.tx():
            # rc.3 stored this arm without any probe acceptance dependencies.
            row = store.tasks()["legacy-composition"]
            Project(store).evidence.bind(row["id"], [["legacy", 1]])
            store.db.execute("INSERT INTO ru_harness_arms VALUES(?,?,?,?,?,?)", ("legacy", "composition", row["id"],
                             "composition", "Legacy binary observation recipe", row["digest"]))
        self.run_tasks("legacy-composition")
        grade("legacy", 1)
        history = self.op(0, "harness_inspect", episode="legacy")
        self.assertEqual(history["state"], "unsupported_composition")
        self.assertEqual(history["arms"]["composition"]["state"], "succeeded")
        # Retrospectively signing both probes cannot change the immutable dependency specification.
        grade("legacy", 1, ("invariant", "domain"))
        with patch.dict(os.environ, {KNOWLEDGE_ENV: str(self.root / "legacy.sqlite")}), Store(self.project) as source:
            bank = Knowledge(source)
            bank.enroll("legacy-donor", initialize=True)
            with self.assertRaisesRegex(TaskError, "qualified probe dependencies"):
                bank.publish({"id": "old-method", "expected": 0, "kind": "method", "title": "Legacy composition",
                    "statement": "Binary arithmetic", "conditions": "Exact integer sums", "falsifier": "Recompute from source",
                    "episode": "legacy", "audience": ["legacy-donor"]})

        self.op(0, "science_question", id="probe-math", question="Is the shortcut an exact integer sum?", scope="frozen integer data",
            hypotheses=[{"id": "exact", "mechanism": "identical arithmetic", "conditions": "fixed values", "falsifier": "different sum"},
                        {"id": "bias", "mechanism": "one extra unit", "conditions": "fixed values", "falsifier": "same sum"}])
        witness = self.op(0, "science_experiment", id="bias-check", question="probe-math", task="original-invariant",
            intervention="use the shortcut on the frozen integers", controls={"positive": "integer oracle", "negative": "offset by one"},
            stop="one execution", upper={"seconds": 3, "quota": 0, "gpu_seconds": 0}, evidence=[["original", 1]],
            outcomes=["same", "different"], predictions={"exact": ["same"], "bias": ["different"]})

        self.assertIsNone(enroll("original")["prior_episode"])
        with self.assertRaisesRegex(TaskError, "no current prior operation"):
            transfer("original")
        self.run_tasks("original-reference")
        with self.assertRaisesRegex(TaskError, "both actual probe results"):
            stage("original", "composition")
        probe("original")
        self.assertEqual(int((self.project / "original/invariant.out").read_text()), 204)
        rejection = self.project / "original/rejected.json"
        rejection.write_text(json_text({"protocol": witness["protocol"], "outcome": "different", "note": "204 differs from the exact sum 203",
            "failure": "implementation", "checks": {axis: {"passed": axis != "math", "witness": "original/invariant.out",
                "observation": "Exact sum verified independently"} for axis in AXES}}), encoding="ascii")
        with Store(self.project) as store:
            attest(store, "original-invariant", "evidence", "original/rejected.json")
        with self.assertRaisesRegex(TaskError, "selected probes require current independent acceptance"):
            stage("original", "composition")
        grade("original", 203, ("domain",))
        stage("original", "composition")
        self.run_tasks("original-composition")
        self.assertEqual(self.op(0, "harness_inspect", episode="original")["state"], "awaiting_independent_acceptance")
        grade("original", 203)
        following = {"id": "next-round", "parent": "original", "family": "original", "cue": "arithmetic",
                     "context": "exact integer sums", "reference": "original-composition", "component": "composition"}
        self.op(0, "harness_enroll", **following)
        self.assertEqual(self.op(1, "harness_inspect", episode="next-round")["arms"]["reference"]["task"], "original-composition")

        decisions = []
        for cohort, experience in (("fresh-control", False), ("fresh", True)):
            self.assertEqual(enroll(cohort)["prior_episode"], "original")
            self.run_tasks(f"{cohort}-reference")
            stage(cohort, "invariant")
            stage(cohort, "domain")
            advance = {"kind": "harness", "data": {"episode": cohort, "seconds": 3, "experience": experience}}
            run = self.run_tasks(advance=advance)
            selected = run["research_step"]
            task = selected["task"]
            self.assertEqual(run["targets"], {task: "succeeded"})
            self.assertEqual(bool(selected["experience"]), experience)
            answer = int((self.project / cohort / f"{selected['lane']}.out").read_text())
            expected = sum(n * n for n in (2, 4, 8, 16))
            decisions.append((selected["lane"], answer == expected))
            with Store(self.project) as store:
                spawned, = store.db.execute("SELECT data FROM events WHERE task=? AND name='spawned'", (task,)).fetchall()
                self.assertEqual(json.loads(spawned[0])["research_step"], selected)
        self.assertEqual(decisions, [("invariant", False), ("domain", True)])

        self.assertIsNone(enroll("copied")["prior_episode"])
        with self.assertRaisesRegex(TaskError, "no current prior operation"):
            transfer("copied")
        self.assertEqual(enroll("changed")["prior_episode"], "original")
        self.run_tasks("changed-reference")
        probe("changed")
        with self.assertRaisesRegex(TaskError, "match the earlier executable and implementation files"):
            transfer("changed")
        self.assertNotIn("composition", self.op(0, "harness_inspect", episode="changed")["arms"])
        self.assertFalse((self.project / "changed/composition.out").exists())

        self.assertEqual(self.op(0, "harness_inspect", episode="fresh")["transfer"], "unobserved")
        self.run_tasks("fresh-invariant")
        grade("fresh", 340, ("domain",))
        self.assertEqual(transfer("fresh")["prior_episode"], "original")
        self.run_tasks("fresh-composition")
        grade("fresh", 340)
        self.assertEqual(self.op(0, "harness_inspect", episode="fresh")["transfer"], "prior_operation_executed_and_accepted")
        enroll("manual")
        self.run_tasks("manual-reference")
        probe("manual")
        grade("manual", 476, ("domain",))
        stage("manual", "composition")
        self.run_tasks("manual-composition")
        grade("manual", 476)
        self.assertEqual(self.op(0, "harness_inspect", episode="manual")["transfer"], "matching_operation_without_transfer")
        recipient = self.root / "recipient"
        (recipient / "fresh").mkdir(parents=True)
        with patch.dict(os.environ, {KNOWLEDGE_ENV: str(self.root / "legacy.sqlite")}):
            with Store(self.project) as donor:
                specs = [row["spec"] for name, row in donor.tasks().items() if name.removeprefix("fresh-") in definitions]
            for name in {path for spec in specs for path in spec["inputs"]}:
                shutil.copyfile(self.project / name, recipient / name)
            declarations = [{key: spec[key] for key in ("id", "cwd", "argv", "timeout", "resources", "deps", "inputs", "artifacts")} for spec in specs]
            with Store(recipient, create=True) as destination:
                destination.submit(self.plan(*declarations))
                destination.approve([spec["id"] for spec in specs])
                with destination.tx():
                    Project(destination, setup=True).evidence.publish({"id": "fresh", "expected": 0, "category": "observation",
                        "subject": "sum of measured squares", "unit": "integer", "acquisition": "collection-b",
                        "path": "fresh/cases.txt", "sha256": sha256(recipient / "fresh/cases.txt"), "lines": [1, 1]})
                Knowledge(destination).enroll("fresh-receiver")
            with Store(self.project) as donor:
                release = Knowledge(donor).publish({"id": "exact-squares", "expected": 0, "kind": "method", "title": "Exact squares composition",
                    "statement": "Compute a sum of squares over a reversed iterable.", "conditions": "Exact integer sums",
                    "falsifier": "Compare against the fresh reference oracle", "episode": "original", "audience": ["fresh-receiver"]})
            with patch.object(self, "project", recipient):
                self.op(0, "join")
                self.op(1, "join")
                self.assertIsNone(enroll("fresh")["prior_episode"])
                self.op(0, "knowledge_link", id="exact-squares", version=1, local="shared-method", expected=0)
                with Store(recipient) as destination:
                    card = Knowledge(destination).open({"id": "exact-squares", "version": 1})
                self.assertEqual(card["method"], {"cue": "arithmetic", "context": "exact integer sums", "component": "composition"})
                self.run_tasks("fresh-reference")
                probe("fresh")
                grade("fresh", 340, ("domain",))
                result = self.op(1, "harness_transfer", episode="fresh", task="fresh-composition", knowledge=["shared-method", 1],
                                 rationale="Compare the reviewed method against the fresh reference.")
                self.assertEqual(result["knowledge"], ["exact-squares", 1, release["digest"]])
                self.assertEqual(self.run_tasks("fresh-composition")["targets"], {"fresh-composition": "succeeded"})
                grade("fresh", 340)
                accepted = self.op(0, "harness_inspect", episode="fresh")
                self.assertEqual(accepted["transfer"], "shared_operation_executed_and_accepted")
                self.assertEqual(accepted["shared_transfer"], result["knowledge"])
            with Store(self.project) as donor:
                attest(donor, "original-composition", "acceptance", None)
                attest(donor, "original-composition", "acceptance", "original-composition.proof")
            with patch.object(self, "project", recipient):
                expired = self.op(0, "harness_inspect", episode="fresh")
                self.assertEqual(expired["state"], "execution_failed_or_invalidated")
                self.assertIsNone(expired["shared_transfer"])
        with Store(self.project) as store:
            attest(store, "manual-domain", "acceptance", None)
        self.assertEqual(self.op(0, "harness_inspect", episode="manual")["state"], "execution_failed_or_invalidated")
        with Store(self.project) as store, store.tx():
            Project(store).evidence.withdraw("original", 1, "source acquisition invalidated")
        expired = self.op(0, "harness_inspect", episode="fresh")
        self.assertIsNone(expired["experience"])
        self.assertEqual(expired["transfer"], "unobserved")

    def test_adaptive_science_executes_scoped_probe_then_reviewed_branch(self):
        hidden = self.project / "case.txt"
        hidden.write_text("3", encoding="ascii")
        operations = {"greedy": "n % 3", "coarse": "n // 3", "left": "n if n < 3 else 0",
                      "right": "n - 3 if n >= 3 else 0"}
        with Store(self.project) as store:
            # Equal actions and measurement bytes, independent output destinations.
            operations.update({f"plain-{name}": operations[name] for name in ("greedy", "left", "right")})
            store.submit(self.plan(*({"id": name, "argv": [sys.executable, "-B", "-c",
                "from pathlib import Path;import sys;n=int(Path('case.txt').read_text());Path(sys.argv[1]).write_text(str(" + expr + "))",
                f"{name}.out"], "inputs": {hidden.name: sha256(hidden)}, "artifacts": [f"{name}.out"],
                "resources": {"cpu": 1, "ram_mib": 64}, "timeout": 3} for name, expr in operations.items())))
            store.approve([name for name in operations if name != "coarse"])
        hypotheses = [{"id": f"h{i}", "mechanism": f"unit {i} differs", "conditions": "single nonzero unit",
                       "falsifier": f"unit {i} is zero"} for i in range(6)]
        caps = {"seconds": 6, "quota": 0, "gpu_seconds": 0}
        question = {"id": "fault", "question": "Which of the six units differs?", "scope": "one nonzero unit",
                    "hypotheses": hypotheses, "importantPairs": [["h0", "h3"]],
                    "knowledgeScope": {"topics": ["block-diagnostics"], "facts": ["one-fault"]}}
        def probe(name, outcomes, seconds=3):
            return {"id": name, "question": "fault", "task": name, "stop": "once",
                    "upper": {**caps, "seconds": seconds}, "intervention": f"measure {name} diagnostic",
                    "controls": {"positive": "known low unit", "negative": "zero-change group"},
                    "outcomes": sorted(set(outcomes)), "predictions": {f"h{i}": [outcome] for i, outcome in enumerate(outcomes)}}

        def review(protocol, task, value):
            self.assertEqual(int((self.project / f"{task}.out").read_text()), value)
            artifact = f"{task}.out"
            path = self.project / f"{task}.review"
            path.write_text(json_text({"protocol": protocol["protocol"], "outcome": f"v{value}", "note": "Checked the frozen unit by index",
                "checks": {axis: {"passed": True, "witness": artifact, "observation": "Independent arithmetic control"} for axis in AXES}}), encoding="ascii")
            with Store(self.project) as store:
                attest(store, task, "acceptance", path.name)

        with patch.dict(os.environ, {KNOWLEDGE_ENV: str(self.root / "diagnostics.sqlite")}):
            donor = self.root / "donor"
            donor.mkdir()
            with Store(donor, create=True) as source:
                with source.tx():
                    bank_evidence = Project(source, setup=True).evidence
                    raw = donor / "diagnostic.txt"
                    raw.write_text("Two groups with a single nonzero unit suffice for a coarse test.", encoding="ascii")
                    bank_evidence.publish({"id": "support", "expected": 0, "category": "negative", "subject": "block diagnostic",
                        "acquisition": "distinct-source", "unit": "group", "path": raw.name, "sha256": sha256(raw), "lines": [1, 1]})
                bank = Knowledge(source)
                bank.enroll("diagnostics", initialize=True)
            with Store(self.project) as receiver:
                Knowledge(receiver).enroll("algebra")
            self.op(0, "science_question", **question)
            self.op(0, "science_question", **{**question, "id": "wrong-scope", "knowledgeScope": {
                "topics": ["block-diagnostics"], "facts": ["one-fault", "both-blocks"]}})
            probes = [probe("greedy", ["v0", "v1", "v2"] * 2, 4), probe("left", ["v0", "v1", "v2", "v0", "v0", "v0"]),
                      probe("right", ["v0", "v0", "v0", "v0", "v1", "v2"])]
            _, _, right = [self.op(0, "science_experiment", **candidate) for candidate in probes]
            self.op(0, "science_question", **{**question, "id": "fault-unassisted"})
            for candidate in probes:
                target = "plain-" + candidate["task"]
                entry = self.op(0, "science_experiment", **{**candidate, "id": target, "task": target, "question": "fault-unassisted"})
                if target == "plain-greedy":
                    unassisted = entry
            data = {"question": "fault", "remaining": caps}
            advance = {"kind": "science", "data": data}
            with Store(self.project) as receiver:
                baseline = Discovery(receiver).status(data, choose=True)
                self.assertEqual((baseline["task"], baseline["worst_after_policy"]), ("greedy", 2))
            baseline_data = {"question": "fault-unassisted", "remaining": caps}
            plain = self.run_tasks(advance={"kind": "science", "data": baseline_data})
            self.assertEqual(plain["targets"], {"plain-greedy": "succeeded"})
            review(unassisted, "plain-greedy", 0)
            plain_next = self.run_tasks(advance={"kind": "science", "data": {**baseline_data, "remaining": {**caps, "seconds": 2}}})
            self.assertEqual(plain_next["research_step"]["state"], "no_executable_step")
            self.assertEqual(self.op(0, "discovery", **baseline_data)["frontier"]["remaining_hypotheses"], ["h0", "h3"])
            proposed = probe("coarse", ["v0"] * 3 + ["v1"] * 3)
            with Store(donor) as source:
                Knowledge(source).publish({"id": "screen", "expected": 0, "kind": "counterexample", "title": "Use block screening",
                    "statement": "A globally strong one-shot diagnostic can spend the budget needed for a resolving counterexample.",
                    "conditions": "One differing unit in two blocks", "falsifier": "Run the matching branch control",
                    "evidence": [["support", 1]], "audience": ["algebra"], "application": {
                        "topics": ["block-diagnostics"], "requires": ["one-fault"], "excludes": ["both-blocks"],
                        "design": {key: proposed[key] for key in ("intervention", "controls", "outcomes", "predictions")}}})
            matched, = self.op(0, "discovery", **data)["knowledge_matches"]
            self.assertEqual((matched["id"], matched["excluded_by"], matched["has_design"]), ("screen", [], True))
            wrong, = self.op(0, "discovery", **{**data, "question": "wrong-scope"})["knowledge_matches"]
            self.assertEqual(wrong["excluded_by"], ["both-blocks"])
            self.op(0, "knowledge_link", id="screen", version=1, local="linked-screen", expected=0)
            declaration = {key: proposed[key] for key in ("id", "question", "task", "stop", "upper")}
            declaration["design"] = ["linked-screen", 1]
            with self.assertRaisesRegex(TaskError, "matching declared scope"):
                self.op(0, "science_experiment", **{**declaration, "question": "wrong-scope"})
            first = self.op(0, "science_experiment", **declaration)
            with Store(self.project) as receiver:
                receiver.approve(["coarse"])
            run = self.run_tasks(advance=advance)
            self.assertEqual(run["targets"], {"coarse": "succeeded"})
            self.assertEqual(run["research_step"]["worst_after_policy"], 1)
            self.assertEqual(run["research_step"]["branches"]["v1"]["next"], "right")
            self.assertEqual(self.run_tasks(advance=advance)["research_step"]["state"], "awaiting_independent_review")
            review(first, "coarse", 1)
            next_step = {**advance, "data": {**data, "remaining": {**caps, "seconds": 3}}}
            from tasks import Attempt
            execute = Attempt.work

            def revoke_before_spawn(attempt):
                with Store(self.project) as receiver:
                    attest(receiver, "coarse", "acceptance", None)
                return execute(attempt)

            with patch.object(Attempt, "work", revoke_before_spawn):
                deferred = self.run_tasks(advance=next_step)
            self.assertEqual(deferred["targets"], {"right": "queued"})
            self.assertIn("selection changed", deferred["reasons"]["right"])
            self.assertFalse((self.project / "right.out").exists())
            review(first, "coarse", 1)
            self.assertEqual(self.run_tasks(advance=next_step)["targets"], {"right": "succeeded"})
            review(right, "right", 0)
            state = self.op(0, "discovery", **data)
            self.assertEqual(state["frontier"]["remaining_hypotheses"], ["h3"])
            with Store(self.project) as receiver:
                spawned = [row[0] for row in receiver.db.execute("SELECT task FROM events WHERE name='spawned' ORDER BY seq")]
                self.assertEqual(spawned, ["plain-greedy", "coarse", "right"])
            with Store(donor) as source, source.tx():
                Project(source).evidence.withdraw("support", 1, "scope no longer valid")
            revised = self.op(0, "discovery", **data)
            self.assertEqual(revised["knowledge_matches"], [])
            self.assertEqual(len(revised["frontier"]["remaining_hypotheses"]), 4)
            self.assertNotIn("coarse", {link["experiment"] for link in revised["relations"]})

    def test_shared_revision_fences_an_inflight_claim_and_descendant(self):
        donor, outsider = self.root / "donor", self.root / "outsider"
        with patch.dict(os.environ, {KNOWLEDGE_ENV: str(self.root / "knowledge.sqlite")}):
            for path, name in ((donor, "source"), (self.project, "receiver"), (outsider, "outside")):
                path.mkdir(exist_ok=True)
                with Store(path, create=True) as store:
                    with store.tx():
                        Project(store, setup=True)
                    Knowledge(store).enroll(name, initialize=name == "source")
            source = donor / "private-note.txt"
            source.write_text("PUBLISHER PRIVATE MARKER\n", encoding="ascii")
            with Store(donor) as store:
                with store.tx():
                    observation = {"id": "support", "expected": 0, "category": "observation",
                        "subject": "basis weights", "acquisition": "basis-a", "unit": "relative", "path": source.name,
                        "sha256": sha256(source), "lines": [1, 1]}
                    Project(store).evidence.publish(observation)
                release = {"id": "weighted-basis", "expected": 0, "kind": "counterexample", "title": "Weighted basis control",
                    "statement": "The basis change is orthogonal only in the declared metric.", "conditions": "Unequal basis weights",
                    "falsifier": "Recompute the weighted Gram matrix", "audience": ["receiver"], "evidence": [["support", 1]]}
                card = Knowledge(store).publish(release)
                Knowledge(store).publish({**release, "id": "next-control", "kind": "experiment", "title": "Weighted control experiment",
                                          "requires": [[card["id"], 1]]})
            with Store(outsider) as store:
                self.assertEqual(Knowledge(store).search({"query": "weighted"})["matches"], [])
                with self.assertRaisesRegex(TaskError, "unavailable or withdrawn"):
                    Knowledge(store).open({"id": card["id"], "version": 1})
            with Store(self.project) as store:
                visible = Knowledge(store).open({"id": "next-control", "version": 1})
                self.assertEqual(visible["dependencies"][0]["digest"], card["digest"])
                self.assertNotIn("PUBLISHER PRIVATE MARKER", json_text(visible))
                self.assertNotIn(source.name, json_text(visible))
                with store.tx():
                    Knowledge(store).link({"id": "next-control", "version": 1, "local": "required-control", "expected": 0})
                    # An older driver has no knowledge-bank lock. The live source snapshot still fences its writes.
                    path = donor / ".ru-tasks/state.sqlite"
                    with closing(sqlite3.connect(path, timeout=0)) as legacy:
                        with self.assertRaisesRegex(sqlite3.OperationalError, "locked"):
                            legacy.execute("BEGIN IMMEDIATE")
                with closing(sqlite3.connect(path, timeout=0)) as legacy:
                    legacy.execute("BEGIN IMMEDIATE")
                    legacy.rollback()
            self.op(0, "define", tasks=[{"id": "test-basis", "work": "test the compatible metric", "evidence": [["required-control", 1]]}])
            claim = self.op(0, "claim_with_evidence", task="test-basis", bytes=8192)
            self.op(0, "define", tasks=[{"id": "follow-basis", "work": "independent basis control",
                                       "evidence": [["required-control", 1]]}])
            self.assertIn("weighted Gram matrix", claim["carry"]["records"][0]["text"])
            with Store(self.project) as store:
                store.submit(self.plan(self.command("future", "env", "future.out", deps=[{"task": "replay", "require": "execution"}]),
                                       self.command("replay", "env", "replay.out", deps=[{"task": "test-basis", "require": "execution"}])))
                store.approve(["replay", "future"])
            with Store(donor) as store:
                with store.tx():
                    Project(store).evidence.withdraw("support", 1, "measurement invalidated")
                with self.assertRaisesRegex(TaskError, r"evidence version is not current: support@1$"):
                    Knowledge(store).open({"id": card["id"], "version": 1})
            with Store(self.project) as store:
                for item in (card["id"], "next-control"):
                    with self.assertRaisesRegex(TaskError, r"^shared knowledge source is no longer valid$"):
                        Knowledge(store).open({"id": item, "version": 1})
                self.assertEqual(Knowledge(store).search({"query": "weighted"})["matches"], [])
            with self.assertRaisesRegex(TaskError, r"^shared knowledge source is no longer valid$"):
                self.op(0, "packet", task="test-basis", bytes=8192)
            with self.assertRaisesRegex(TaskError, r"^project evidence changed: shared knowledge source is no longer valid$"):
                self.op(0, "finish", task="test-basis", fence=claim["fence"], result="stale observation")
            task = next(row for row in self.op(0, "board")["tasks"] if row["id"] == "follow-basis")
            self.assertEqual(task["blocked"], "project evidence changed: shared knowledge source is no longer valid")
            todo = {row["id"]: row for row in self.todo()["tasks"]}
            self.assertEqual(todo["follow-basis"]["blocked"], task["blocked"])
            self.assertEqual((todo["test-basis"]["state"], todo["test-basis"]["owner"], todo["test-basis"]["blocked"]),
                             ("claimed", self.members[0], task["blocked"]))
            with Store(donor) as store:
                Knowledge(store).withdraw(card["id"], 1, "basis labels were not reliable")
            with self.assertRaisesRegex(TaskError, "project evidence changed"):
                self.op(0, "finish", task="test-basis", fence=claim["fence"], result="stale control")
            self.assertEqual(self.run_tasks("future")["targets"], {"future": "queued"})
            with Store(self.project) as store:
                self.assertEqual(Knowledge(store).search({"query": "weighted"})["matches"], [])
                self.assertFalse((self.project / "future.out").exists())
                with self.assertRaisesRegex(sqlite3.IntegrityError, "requires current admission"):
                    store.db.execute("UPDATE tasks SET state='running' WHERE id='future'")
            with Store(donor) as store:
                with self.assertRaisesRegex(TaskError, "version or publication authority"):
                    Knowledge(store).publish(release)
                with store.tx():
                    Project(store).evidence.publish({**observation, "expected": 1})
                replacement = Knowledge(store).publish({**release, "expected": 2, "evidence": [["support", 2]],
                                                        "statement": "Corrected scope for the weighted basis."})
            self.assertEqual(replacement["version"], 3)
            with Store(self.project) as store:
                self.assertEqual(Knowledge(store).open({"id": card["id"], "version": 3})["statement"], "Corrected scope for the weighted basis.")
                with self.assertRaisesRegex(TaskError, "unavailable or withdrawn"):
                    Knowledge(store).open({"id": "next-control", "version": 1})

    def test_blind_status_cannot_distinguish_short_sealed_verdicts(self):
        sample = self.project / "source.txt"
        sample.write_text("fixed measurement\n", encoding="ascii")
        with Store(self.project) as store, store.tx():
            Project(store).evidence.publish({"id": "sample", "expected": 0, "category": "observation", "subject": "blind control",
                "acquisition": "series-one", "unit": "mm", "path": sample.name, "sha256": sha256(sample), "lines": [1, 1]})
            blind.enroll(store, {"id": "pair", "question": "Does the control pass?", "outputTokens": 2048, "evidence": [["sample", 1]]})
            store.db.execute("UPDATE ru_blind_pairs SET state='running',route='local' WHERE id='pair'")
            views = []
            for answer in ("pass", "fail"):
                store.db.execute("INSERT OR REPLACE INTO ru_blind_reports VALUES('pair','sol','sealed',?,?)",
                                 (json_text({"report_sha256": fingerprint(answer)}), answer))
                views.append(blind.inspect(store, "pair"))
            self.assertEqual(views[0], views[1])
            with self.assertRaisesRegex(TaskError, "both reports"):
                blind.inspect(store, "pair", reveal=True)
            store.db.execute("INSERT INTO ru_blind_reports VALUES('pair','astra','sealed',?,?)",
                             (json_text({"report_sha256": fingerprint("pass")}), "pass"))
            store.db.execute("UPDATE ru_blind_pairs SET state='sealed' WHERE id='pair'")
            self.assertEqual([report["text"] for report in blind.inspect(store, "pair", reveal=True)["reports"]], ["fail", "pass"])

    def test_scientific_semantics_and_withdrawal_change_next_action(self):
        raw = self.project / "input.txt"
        raw.write_text("2 1 2 -1", encoding="ascii")
        with Store(self.project) as store:
            with store.tx():
                Project(store).evidence.publish({"id": "weights", "expected": 0, "category": "observation",
                    "subject": "normalized design", "unit": "dimensionless", "acquisition": "fixture", "path": raw.name,
                    "sha256": sha256(raw), "lines": [1, 1]})
            implementation = ("from pathlib import Path; import math,sys; "
                "a,b,c,d=map(float,Path('input.txt').read_text().split()); "
                "x,y,z,w=(.8*a-.6*b,.6*a+.8*b,.8*c-.6*d,.6*c+.8*d); "
                "p,r,q=x*x+z*z,y*y+w*w,x*y+z*w; "
                "gap=(p+r-math.hypot(p-r,2*q))/8; "
                "Path(sys.argv[1]).write_text(str(gap if sys.argv[2]=='rank-one' else 0.))")
            store.submit(self.plan(*({"id": t, "argv": [sys.executable, "-B", "-c", implementation, f"{t}.out",
                "full-rank" if t == "higher-score" else "rank-one"], "timeout": 3, "resources": {"cpu": 1, "ram_mib": 64},
                "inputs": {raw.name: sha256(raw)}, "artifacts": [f"{t}.out"],
                "deps": [{"task": "existing", "require": "execution"}] if t == "blocked" else []}
                for t in ("rotation", "higher-score", "independent", "blocked"))))
            store.approve(["rotation", "higher-score", "independent", "blocked"])
        self.op(1, "science_question", id="capacity", question="Does a negative coefficient cause the gap?", scope="equal basis weights",
                hypotheses=[{"id": "rank", "mechanism": "singular value bound", "conditions": "equal basis weights",
                             "falsifier": "gap vanishes under orthogonal rotation"},
                            {"id": "negative", "mechanism": "negative coefficients required", "conditions": "nonnegative rotation",
                             "falsifier": "gap persists", "risk": "high"}])
        budget = {"seconds": 10, "quota": 0, "gpu_seconds": 0}
        common = {"question": "capacity", "intervention": "orthogonal change of basis", "stop": "after exact oracle",
                  "controls": {"positive": "known rank-two baseline", "negative": "collinear rank-one"},
                  "outcomes": ["gap", "no-gap"], "predictions": {"rank": ["gap"], "negative": ["no-gap"]},
                  "upper": budget}
        first = self.op(1, "science_experiment", id="exact", task="rotation", evidence=[["weights", 1]], **common)
        bad = self.op(2, "science_experiment", id="score", task="higher-score", parent="exact", **common)
        self.op(1, "science_experiment", id="next", task="independent", **common)
        self.op(1, "science_experiment", id="blocked", task="blocked", **{**common, "upper": {**budget, "seconds": 4}})
        with Store(self.project) as store, store.tx():
            with self.assertRaisesRegex(sqlite3.IntegrityError, "requires the 0.2 discovery"):
                store.db.execute("UPDATE tasks SET state='running',allocation='{}' WHERE id='rotation'")
        self.run_tasks("rotation", "higher-score")
        # B^T B is diag(8,2). Orthogonal rotation preserves the discarded singular value squared.
        self.assertAlmostEqual(float((self.project / "rotation.out").read_text()), 2 / 4)
        self.assertEqual(float((self.project / "higher-score.out").read_text()), 0)
        def review(protocol, artifact, *, mechanism, outcome):
            checks = {axis: {"passed": axis != "mechanism" or mechanism, "witness": artifact,
                             "observation": "Independent check of the rank-constrained output"} for axis in AXES}
            return {"protocol": protocol, "checks": checks, "outcome": outcome,
                    "note": "Independent singular-value check", **({} if mechanism else {"failure": "mechanism"})}

        (self.project / "proof.json").write_text(json.dumps(review(first["protocol"], "rotation.out", mechanism=True, outcome="gap")), encoding="utf-8")
        (self.project / "bad.json").write_text(json.dumps(review(bad["protocol"], "higher-score.out", mechanism=False, outcome="no-gap")), encoding="utf-8")
        with Store(self.project) as store:
            with self.assertRaisesRegex(TaskError, "scientific checks rejected"):
                attest(store, "higher-score", "acceptance", "bad.json")
            attest(store, "higher-score", "evidence", "bad.json")
            attest(store, "rotation", "acceptance", "proof.json")
        state = self.op(0, "discovery", question="capacity", remaining=budget)
        self.assertEqual(state["frontier"]["remaining_hypotheses"], ["rank"])
        self.assertEqual(state["experiments"][1]["result"]["failure"], "mechanism")
        self.assertEqual(next(edge for edge in state["relations"] if edge["hypothesis"] == "negative")["relation"], "contradicts")
        contrary = self.project / "contrary.json"
        contrary.write_text(json.dumps(review(first["protocol"], "rotation.out", mechanism=False, outcome="gap")), encoding="utf-8")
        with Store(self.project) as store:
            attest(store, "rotation", "evidence", contrary.name)
        conflict = self.op(0, "discovery", question="capacity", remaining=budget)
        self.assertEqual(conflict["experiments"][0]["result"]["state"], "conflicting_reviews")
        self.assertEqual(conflict["frontier"]["remaining_hypotheses"], ["negative", "rank"])
        with Store(self.project) as store:
            attest(store, "rotation", "evidence", None)
        with Store(self.project) as store, store.tx():
            Project(store).evidence.withdraw("weights", 1, "acquisition invalidated")
        state = self.op(0, "discovery", question="capacity", remaining=budget)
        self.assertEqual(state["frontier"]["frontier"], ["blocked"])
        self.assertEqual(state["ledger_frontier"], ["next"])
        self.assertEqual(state["experiments"][-1]["ledger_blocker"], "execution: existing is queued")
        self.assertEqual(state["frontier"]["remaining_hypotheses"], ["negative", "rank"])
        self.assertEqual(state["relations"], [])

    def test_accepted_paired_null_is_not_a_positive_shared_finding(self):
        with patch.dict(os.environ, {KNOWLEDGE_ENV: str(self.root / "knowledge.sqlite")}):
            with Store(self.project) as store:
                Knowledge(store).enroll("source", initialize=True)
            self.op(0, "define", tasks=[{"id": "pair", "work": "compare fresh paired controls"}])
            self.op(0, "science_question", id="paired", question="Does the change improve results?", scope="two deterministic pairs",
                    hypotheses=[{"id": "gain", "mechanism": "larger score", "conditions": "matched rows", "falsifier": "no gain"},
                                {"id": "equal", "mechanism": "identical score", "conditions": "matched rows", "falsifier": "gain"}])
            budget = {"seconds": 3, "quota": 0, "gpu_seconds": 0}
            protocol = self.op(0, "science_experiment", id="null", question="paired", task="pair", intervention="compare scores",
                controls={"positive": "known gain", "negative": "exact tie"}, stop="after both pairs", outcomes=["gain", "tie"],
                predictions={"gain": ["gain"], "equal": ["tie"]}, upper=budget,
                pairedSign={"alphaPpm": 50000, "conditions": "no positive conditional sign bias", "unit": "score", "units": ["a", "b"]})
            self.op(1, "finish", **self.op(1, "claim", task="pair"), result="Both exact differences were zero.")
            proof = self.project / "review.json"
            proof.write_text(json_text({"protocol": protocol["protocol"], "outcome": "tie", "note": "Two exact ties",
                "checks": {axis: {"passed": True, "witness": "deliverable", "observation": "Verified two exact ties"} for axis in AXES},
                "pairs": [{"unit": name, "difference": "0"} for name in ("a", "b")]}), encoding="ascii")
            with Store(self.project) as store:
                attest(store, "pair", "acceptance", proof.name)
                card = {"id": "paired-null", "expected": 0, "title": "Paired comparison", "conditions": "two frozen units",
                        "falsifier": "recalculate both differences", "task": "pair", "audience": ["source"]}
                bank = Knowledge(store)
                for kind in ("finding", "transfer"):
                    with self.assertRaisesRegex(TaskError, "crossed preregistered paired test"):
                        bank.publish({**card, "kind": kind, "statement": "The candidate improves the score."})
                card = bank.publish({**card, "kind": "evidence", "statement": "The two paired differences were both zero."})
                self.assertEqual(bank.open({"id": card["id"], "version": 1})["kind"], "evidence")
            [experiment] = self.op(0, "discovery", question="paired", remaining=budget)["experiments"]
            self.assertEqual(experiment["result"]["statistics"]["e_value"], "1")
            self.assertIsNone(experiment["result"]["statistics"]["first_crossing"])

    def test_paired_sign_retains_ties_and_first_crossing_and_refuses_reuse(self):
        rows = [{"unit": f"independent-{i}", "difference": "0.25"} for i in range(8)]
        rows += [{"unit": "tie", "difference": "0"}, {"unit": "opposite", "difference": "-1"}]
        result = paired_evidence(rows, 50000)
        self.assertEqual(result["mean_difference"], "1/10")
        self.assertEqual(result["first_crossing"], 8)
        self.assertEqual(result["e_value"], "6561/512")
        self.assertEqual(result["ties"], 1)
        with self.assertRaisesRegex(TaskError, "reused"):
            paired_evidence(rows + [rows[0]], 50000)

    @unittest.skipUnless(shutil.which("ssh-keygen"), "OpenSSH is required for the signed-custody exercise")
    def test_independent_seal_binds_case_inventory_and_exact_verdict(self):
        executable = shutil.which("ssh-keygen")
        private = self.root / "evaluator"
        subprocess.run([executable, "-q", "-t", "ed25519", "-N", "", "-f", str(private)],
                       capture_output=True, check=True, timeout=5)
        public_key = " ".join(private.with_suffix(".pub").read_text(encoding="ascii").split()[:2])
        budget = {"seconds": 5, "quota": 0, "gpu_seconds": 0}
        hypotheses = [{"id": "shape", "mechanism": "integer sum", "conditions": "frozen inputs", "falsifier": "wrong sum"},
                      {"id": "alias", "mechanism": "different input", "conditions": "frozen inputs", "falsifier": "verified sum"}]
        self.op(0, "science_question", id="audit", question="Result agrees with the independent oracle?",
                scope="isolated numerical task", hypotheses=hypotheses)
        source = self.project / "numbers.txt"
        source.write_text("1 3 7 12", encoding="ascii")
        alias = self.project / "alias.txt"
        shutil.copyfile(source, alias)
        case_digest = sha256(source)
        control = self.project / "public-control.txt"
        public_text = "Independent public control.\n"
        control.write_bytes(public_text.encode("ascii"))
        sealed_ref, public_ref, derived_ref = ["aliased-cases", 1], ["public-control", 1], ["dependent-control", 1]
        with Store(self.project) as store, store.tx():
            evidence = Project(store).evidence
            observation = {"expected": 0, "unit": "integer", "category": "observation", "lines": [1, 1]}
            evidence.publish({**observation, "id": sealed_ref[0], "subject": "synthetic integers",
                "acquisition": "fixture", "path": alias.name, "sha256": case_digest})
            public = {**observation, "subject": "public control", "acquisition": "control", "path": control.name, "sha256": sha256(control)}
            evidence.publish({**public, "id": public_ref[0]})
            evidence.publish({**public, "id": derived_ref[0], "requires": [sealed_ref]})
        spec = {"id": "seal", "question": "audit", "task": "measure", "intervention": "run exact workload",
                "controls": {"positive": "four integers", "negative": "reject stale verdicts"},
                "stop": "complete once", "outcomes": ["correct", "wrong"],
                "predictions": {"shape": ["correct"], "alias": ["wrong"]}, "upper": budget, "evidence": [sealed_ref],
                "custodian": {"publicKey": public_key, "evaluatorSha256": fingerprint("independent sum"),
                              "casesSha256": case_digest}}
        public_ids = [f"index-{i:02}" for i in range(63)]
        with Store(self.project) as store:
            store.submit(self.plan(
                self.command("measure", "total", "measure.out", source.name, "0", inputs={source.name: sha256(source)}),
                self.command("reused", "env", "reused.out", inputs={alias.name: case_digest}),
                *({"id": name} for name in public_ids),
                {"id": "sealed-child", "title": "Protected child", "parent": "measure"},
                {"id": "visible-check", "title": "Available control", "parent": public_ids[0]},
            ))
            store.approve(["measure", "reused"])
        with self.assertRaisesRegex(TaskError, "operator CLI"):
            self.op(0, "science_experiment", **spec)
        with Store(self.project) as store, store.tx():
            discovery = Discovery(store)
            protocol = discovery.experiment(spec, allow_custodian=True)["protocol"]
            with self.assertRaisesRegex(TaskError, "outside the Harness development lane"):
                Trials(store).admit({"id": "bad-trial", "family": "audit", "cue": "controls", "context": "sealed evaluation",
                                     "reference": "measure", "component": "native"})
            with self.assertRaisesRegex(TaskError, "already been enrolled"):
                discovery.experiment({**spec, "id": "reused", "task": "reused"}, allow_custodian=True)
            ordinary = {key: value for key, value in spec.items() if key != "custodian"}
            discovery.experiment({**ordinary, "id": "reused", "task": "reused"})
        with Store(self.project, read_only=True) as store:
            before = tuple(store.db.iterdump())
        for parent in ("measure", "reused"):
            with self.assertRaisesRegex(TaskError, "protected research"):
                self.op(0, "todo_create", request=f"append-{parent}", plan=parent,
                        phases=[{"name": "Sealed", "items": ["Inspect the protected evaluation"]}])
        with Store(self.project, read_only=True) as store:
            self.assertEqual(tuple(store.db.iterdump()), before)

        denied = "sealed evaluation materials are unavailable in evidence packets"

        def collaborate(action, **data):
            return subprocess.run([sys.executable, "-B", str(TOOLS / "tasks.py"), "--project", str(self.project), "collaborate"],
                input=json_text({"origin": self.origins[1], "action": action, "data": data}),
                capture_output=True, encoding="utf-8", timeout=8)

        self.op(0, "define", tasks=[{"id": "restore-control", "work": "compare the control", "evidence": [derived_ref]}])
        protected = {"measure", "reused", "restore-control", "sealed-child"}
        plan = collaborate("todo_board")
        self.assertEqual(plan.returncode, 0, plan.stderr)
        ids = {item["id"] for item in json.loads(plan.stdout)["tasks"]}
        self.assertTrue(protected.isdisjoint(ids), ids)
        self.assertNotIn(sealed_ref[0], plan.stdout)
        self.assertTrue(protected <= {item["id"] for item in self.todo()["tasks"]})

        first = collaborate("board", scope="ids")
        self.assertEqual(first.returncode, 0, first.stderr)
        page = json.loads(first.stdout)
        self.assertEqual(page, {"tasks": [{"id": name, "title": name, "parent": None}
                                           for name in ["existing", *public_ids]], "next_after": public_ids[-1]})
        second = collaborate("board", scope="ids", after=page["next_after"])
        self.assertEqual(second.returncode, 0, second.stderr)
        self.assertEqual(json.loads(second.stdout), {"tasks": [{"id": "visible-check", "title": "Available control",
                                                               "parent": public_ids[0]}], "next_after": None})

        def assert_public():
            reply = collaborate("packet", evidence=[public_ref], bytes=4096)
            self.assertEqual(reply.returncode, 0, reply.stderr)
            self.assertEqual(json.loads(reply.stdout)["records"][0]["text"], public_text)

        def assert_sealed(refs):
            reply = collaborate("packet", evidence=refs, bytes=4096)
            self.assertEqual((reply.returncode, reply.stdout, reply.stderr.strip()), (2, "", f"Research Ultra: {denied}"))

        assert_public()
        for refs in ([sealed_ref], [public_ref, derived_ref]):
            assert_sealed(refs)
        claimed_reply = collaborate("claim_with_evidence", task="restore-control", bytes=4096)
        self.assertEqual(claimed_reply.returncode, 0, claimed_reply.stderr)
        claimed = json.loads(claimed_reply.stdout)
        refusal = {"status": "unavailable", "reason": denied}
        self.assertEqual(claimed["carry"], refusal)
        self.op(1, "checkpoint", task=claimed["task"], fence=claimed["fence"], expected=0,
                action="refetch", focus="public control", next="request the current closure", obligations=["verify control"])
        restored_reply = collaborate("restore_with_evidence", task=claimed["task"], bytes=4096)
        self.assertEqual(restored_reply.returncode, 0, restored_reply.stderr)
        restored = json.loads(restored_reply.stdout)
        self.assertEqual(restored["carry"], refusal)
        self.assertEqual(restored["obligations"], ["verify control"])
        self.op(1, "release", task=claimed["task"], fence=claimed["fence"])
        with Store(self.project) as store, store.tx():
            with self.assertRaisesRegex(TaskError, f"^{denied}$"):
                blind.enroll(store, {"id": "restricted-pair", "question": "Check the frozen case", "evidence": [sealed_ref], "outputTokens": 2048})
        choice = self.run_tasks(advance={"kind": "science", "data": {"question": "audit", "remaining": budget}})
        self.assertEqual(choice["research_step"]["state"], "no_executable_step")
        self.assertFalse((self.project / "reused.out").exists())
        self.assertEqual(self.run_tasks("measure")["targets"], {"measure": "succeeded"})
        self.assertEqual(int((self.project / "measure.out").read_text()), 1 + 9 + 49 + 144)
        request_data = {"question": "audit", "remaining": budget}
        self.assertEqual(self.op(0, "discovery", **request_data)["experiments"], [])
        with Store(self.project) as store:
            experiment = next(item for item in Discovery(store).status(request_data)["experiments"] if item["id"] == "seal")
        checks = {axis: {"passed": True, "witness": "measure.out", "observation": "Independent numerical check passed"} for axis in AXES}
        report = {"review": {"protocol": protocol, "checks": checks, "outcome": "correct", "note": "Independent exact oracle", "evidence": [sealed_ref]},
                  "evaluatorSha256": spec["custodian"]["evaluatorSha256"], "casesSha256": spec["custodian"]["casesSha256"],
                  "completion": experiment["review_target"]["completion"]}
        def sign(report, filename):
            request = self.root / filename
            request.write_bytes(json_text(report).encode("ascii"))
            subprocess.run([executable, "-Y", "sign", "-f", str(private), "-n", REVIEW_NAMESPACE, str(request)],
                           capture_output=True, check=True, timeout=5)
            return request.with_suffix(".json.sig").read_text(encoding="ascii")

        signature = sign(report, "verdict.json")
        decision = self.project / "review.json"
        with Store(self.project) as store:
            altered = {**report, "review": {**report["review"], "outcome": "wrong"}}
            decision.write_text(json_text({"signed": altered, "signature": signature}), encoding="ascii")
            with self.assertRaisesRegex(TaskError, "signature does not match"):
                attest(store, "measure", "acceptance", decision.name)
            pending = Discovery(store).status(request_data)
            self.assertEqual(pending["experiments"][0]["result"]["state"], "awaiting_scientific_review")
            self.assertEqual(pending["relations"], [])
            decision.write_text(json_text({"signed": report, "signature": signature}), encoding="ascii")
            attest(store, "measure", "acceptance", decision.name)
        with Store(self.project) as store:
            accepted = Discovery(store).status(request_data)
        self.assertEqual(accepted["frontier"]["remaining_hypotheses"], ["shape"])
        self.assertEqual(accepted["experiments"][0]["result"]["authority"], "signed_custodian")

        old_copy = self.project / "old-copy.json"
        shutil.copyfile(decision, old_copy)
        # Simulate an rc.6 ledger: current gate and append-only events, no review history table.
        with Store(self.project) as store, store.tx():
            store.db.execute("DROP TABLE ru_sealed_reviews")
        second = {**report, "review": {**report["review"], "note": "Independent oracle repeated and verdict renewed"}}
        renewed = self.project / "renewed.json"
        renewed.write_text(json_text({"signed": second, "signature": sign(second, "second-verdict.json")}), encoding="ascii")
        with Store(self.project) as store:
            attest(store, "measure", "acceptance", renewed.name)
            self.assertEqual(Discovery(store).status(request_data)["experiments"][0]["result"]["note"], second["review"]["note"])

        def review_refs(path, alias, prefix):
            # Check the retired path with different bytes and the old bytes at a different path.
            path.write_text("New bytes at a protected path\n", encoding="ascii")
            refs = []
            with Store(self.project) as store, store.tx():
                for suffix, file in (("path", path), ("copy", alias)):
                    name = f"{prefix}-{suffix}"
                    Project(store).evidence.publish({**observation, "id": name, "subject": "review storage",
                        "acquisition": "custody check", "path": file.name, "sha256": sha256(file)})
                    refs.append([[name, 1]])
            return refs

        old_refs = review_refs(decision, old_copy, "old-review")
        for refs in old_refs:
            assert_sealed(refs)
        assert_public()
        renewed_copy = self.project / "renewed-copy.json"
        shutil.copyfile(renewed, renewed_copy)
        with Store(self.project) as store:
            attest(store, "measure", "acceptance", None)
            pending = Discovery(store).status(request_data)
        self.assertEqual(pending["experiments"][0]["result"]["state"], "awaiting_scientific_review")
        self.assertEqual(pending["relations"], [])
        for refs in [*old_refs, *review_refs(renewed, renewed_copy, "renewed-review")]:
            assert_sealed(refs)
        assert_public()
        with patch.dict(os.environ, {KNOWLEDGE_ENV: str(self.root / "sealed-bank.sqlite")}), Store(self.project) as source_store:
            bank = Knowledge(source_store)
            bank.enroll("sealed-fixture", initialize=True)
            with self.assertRaisesRegex(TaskError, "sealed evaluation materials"):
                bank.publish({"id": "alias", "expected": 0, "kind": "evidence", "title": "Duplicated fixture",
                    "statement": "Exact integers", "conditions": "Frozen input", "falsifier": "Read fixture", "audience": ["sealed-fixture"],
                    "evidence": [sealed_ref]})


if __name__ == "__main__":
    unittest.main()
