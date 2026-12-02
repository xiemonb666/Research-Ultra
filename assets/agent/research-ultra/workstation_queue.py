"""Cross-process admission and queue order for the current workstation user."""

import json
import sqlite3
from contextlib import ExitStack, closing, contextmanager
from pathlib import Path
from uuid import uuid4

from task_protocol import DIGEST, KEY, Store, TaskError, clean_label, gate_reason, json_text, require, retry_sqlite_busy, sqlite_busy, wall
from task_schedule import Blocker, shared_io, task_admission, wait_decision

DB_NAME = "queue-v1.sqlite"
IO_POOLS = "io-pools.json"
LIVE = "state IN ('waiting','running')"
ORDER = "position, id"
STAGE_ORDER = {phase: index for index, phase in enumerate(("running", "dispatching", "ready", "blocked", "reconcile", "terminal"))}


def root_path():
    root = Path.home().resolve() / ".research-ultra-workstation"
    require(root.resolve() == root and not root.is_junction(), "workstation state is redirected")
    return root


def io_capacity(root):
    """The workstation operator maps io.<physical-pool> keys to shared limits."""
    path = regular(root, IO_POOLS)
    try:
        with path.open("rb") as file:
            data = file.read(4097)
    except FileNotFoundError:
        return {}
    require(len(data) <= 4096, "workstation I/O pool configuration exceeds 4 KiB")
    pools = json.loads(data)
    require(isinstance(pools, dict) and all(KEY.fullmatch(key) and shared_io(key) and type(limit) is int and 0 < limit < 2**31
                                          for key, limit in pools.items()), "invalid workstation I/O pool configuration")
    return pools


def regular(root, name):
    path = root / name
    require(path.resolve() == path, "workstation state is redirected")
    return path


@contextmanager
def transaction(db, *, reservation=False):
    db.execute("BEGIN IMMEDIATE")
    try:
        yield
        if reservation:
            # The project reservations already committed. Wait on COMMIT without rerunning admission.
            retry_sqlite_busy("workstation reservation commit", db.commit, can_retry=lambda: db.in_transaction)
        else:
            db.commit()
    except BaseException:
        db.rollback()
        raise


@contextmanager
def database(root, *, write=False):
    path = regular(root, DB_NAME)
    marker = regular(root, "owner.json")
    if not path.is_file():
        require(not marker.exists(), "workstation queue is missing with an outstanding owner; verify the queue and existing processes")
        if not write:
            yield None
            return
    if write:
        root.mkdir(exist_ok=True)
    mode = "ro" if not write else "rw" if marker.exists() else "rwc"
    uri = path.as_uri() + f"?mode={mode}"
    with closing(sqlite3.connect(uri, uri=True, timeout=4, isolation_level=None)) as db:
        db.row_factory = sqlite3.Row
        version = db.execute("PRAGMA user_version").fetchone()[0]
        if version == 0:
            require(not marker.exists(), "workstation queue is uninitialized with an outstanding owner")
            if not write:
                yield None
                return
            try:
                db.execute("PRAGMA journal_mode=WAL").fetchone()
            except sqlite3.OperationalError as error:
                if not sqlite_busy(error):
                    raise
            db.executescript("""
                BEGIN IMMEDIATE;
                CREATE TABLE IF NOT EXISTS waves(
                    id TEXT PRIMARY KEY, project TEXT NOT NULL, label TEXT NOT NULL, owner TEXT,
                    native_job TEXT, state TEXT NOT NULL, priority INTEGER NOT NULL, position INTEGER NOT NULL,
                    created REAL NOT NULL, at REAL NOT NULL, data TEXT NOT NULL);
                CREATE INDEX IF NOT EXISTS waves_by_project ON waves(project,state);
                CREATE TABLE IF NOT EXISTS external(project TEXT, task TEXT, allocation TEXT NOT NULL,
                    PRIMARY KEY(project,task));
                CREATE TABLE IF NOT EXISTS queue_events(seq INTEGER PRIMARY KEY, wave TEXT NOT NULL,
                    at REAL NOT NULL, action TEXT NOT NULL, data TEXT NOT NULL);
                PRAGMA user_version=1;
                COMMIT;
            """)
        require(db.execute("PRAGMA user_version").fetchone()[0] == 1, "unsupported workstation queue version")
        yield db


def live_rows(db):
    return db.execute(f"SELECT * FROM waves WHERE {LIVE} ORDER BY {ORDER}").fetchall()


def next_dispatch(data):
    if "next_task" in data:
        return data["next_task"]
    # Supervisors launched with 0.3.5 keep publishing their original snapshots.
    if data.get("offer"):
        return data["offer"][0]["task"]
    return next((task["id"] for task in data["tasks"] if task["state"] == "queued"), None)


def rankable(row, data):
    return row["state"] == "waiting" or next_dispatch(data) is not None


def process_lock(root, ticket):
    return regular(root, f"worker-{ticket}.sqlite")


def has_owner(root, ticket):
    try:
        uri = process_lock(root, ticket).as_uri() + "?mode=ro"
        with closing(sqlite3.connect(uri, uri=True, timeout=0)) as db:
            db.execute("SELECT count(*) FROM sqlite_schema").fetchone()
    except sqlite3.OperationalError as exc:
        if sqlite_busy(exc):
            return True
        if exc.sqlite_errorcode != sqlite3.SQLITE_CANTOPEN:
            raise
    return False


def clear_idle_marker(db, marker):
    # A failed scheduler keeps its live row and marker for reconciliation.
    with transaction(db):
        if not db.execute(f"SELECT 1 FROM waves WHERE {LIVE} OR state='fenced' LIMIT 1").fetchone():
            marker.unlink(missing_ok=True)


def completed_external(project, task):
    # finish-external commits the handoff before removing its workstation reservation.
    try:
        with Store(Path(project), read_only=True) as store:
            row = store.db.execute("SELECT state,result,ref FROM tasks WHERE id=?", (task,)).fetchone()
            return (row is not None and row["state"] in ("succeeded", "failed", "invalid_evidence") and row["ref"]
                    and json.loads(row["result"]).get("external") == row["ref"])
    except (OSError, ValueError, TypeError, sqlite3.Error):
        return False


def unstarted_wave(row):
    data = json.loads(row["data"])
    if row["state"] != "waiting" or data["allocations"]:
        return False
    # A crash can occur between the project reservation and the workstation commit.
    try:
        with Store(Path(row["project"]), read_only=True) as store:
            tasks = store.tasks()
            return all(name in tasks and tasks[name]["state"] not in ("running", "uncertain") for name in data["scope"])
    except (OSError, ValueError, KeyError, sqlite3.Error):
        return False


def fence_lost_owners(db, root, rows, *, fresh=True):
    for row in rows:
        # A slow worker remains the owner while it holds the lock. Wall time is display only.
        if (fresh or abs(wall() - row["at"]) >= 5) and not has_owner(root, row["id"]):
            state = "withdrawn" if unstarted_wave(row) else "fenced"
            data = json.loads(row["data"])
            data["last_observed"] = row["at"]
            now = wall()
            db.execute("UPDATE waves SET state=?,at=?,data=? WHERE id=?", (state, now, json_text(data), row["id"]))
            db.execute("INSERT INTO queue_events(wave,at,action,data) VALUES(?,?,?,?)",
                       (row["id"], now, "owner_lost", json_text({"state": state})))
    return db.execute("SELECT 1 FROM waves WHERE state='fenced' LIMIT 1").fetchone() is not None


def _task_rows(rows, selected, attempts, decisions, *, priorities=None, admitted=None, reconcile=False):
    tasks = []
    for name in selected:
        row = rows[name]
        spec = row["spec"]
        if spec["argv"] is None:
            continue
        decision = decisions.get(name)
        if admitted is not None and name in admitted:
            row = {**row, "state": "running", "allocation": admitted[name], "reason": None, "started": None, "stopped": None}
        phase = task_admission(row, decision, reconcile=reconcile)
        started = row["started"]
        if row["state"] == "running":
            attempt = attempts.get(name)
            sample = attempt.snapshot() if started is not None and attempt is not None and attempt.started == started else {}
        else:
            sample = (row["result"] or {}) if started is not None else {}
        tasks.append({"id": name, "title": spec["title"], "kind": spec["kind"], "state": row["state"],
                      "digest": row["digest"], "reason": row["reason"], "ready": row["ready"], "started": started, "stopped": row["stopped"],
                      "exit_code": sample.get("exit_code"), "priority": priorities.get(name, spec["priority"]) if priorities else spec["priority"],
                      "admission": phase,
                      "demand": spec["resources"], "gpu_request": spec["gpu"], "allocation": row["allocation"],
                      "telemetry_source": spec["telemetry"], "telemetry": sample.get("telemetry"), "usage": sample.get("usage")})
    tasks.sort(key=lambda row: (STAGE_ORDER[row["admission"]["phase"]], -row["priority"], -(row["stopped"] or 0), row["id"]))
    return tasks


def _planning(store, rows, scope, now):
    """Before the initial pass, publish known demand instead of a workstation-wide rank barrier."""
    gates = store.gates()
    queued = {}
    planned, decisions = [], {}
    for name in scope:
        row = rows[name]
        if row["state"] != "queued":
            continue
        spec = row["spec"]
        blocker = None
        if not row["approved"]:
            blocker = Blocker("approval", "awaiting task approval")
        else:
            for edge in spec["deps"]:
                if reason := gate_reason(store.project, rows[edge["task"]], edge, gates):
                    blocker = Blocker("dependency", reason, task=edge["task"], require=edge["require"])
                    break
            if blocker is None:
                gpu = spec["gpu"]
                planned.append({"task": name, "resources": spec["resources"], "gpus": gpu["devices"] if gpu else []})
                blocker = Blocker("planning", "awaiting first admission check")
        queued[name] = {**row, "reason": blocker.message}
        decisions[name] = wait_decision(row, blocker, {"at": now})
    return planned, _task_rows(queued, queued, {}, decisions)


def _public_wave(row, data, rank, now):
    stale = row["state"] in ("waiting", "running") and (now - row["at"] >= 5 or row["at"] > now + 2)
    reconcile = stale or row["state"] == "fenced"
    if reconcile:
        data.setdefault("last_observed", row["at"])
    for task in data["tasks"]:
        stage = task.get("admission")
        if reconcile and task["state"] in ("queued", "running") and (not stage or stage["phase"] != "reconcile"):
            task["admission"] = task_admission(task, reconcile=True)
        elif stage is None:
            task["admission"] = task_admission(task)
    return {**dict(row), "data": data, "pending_rank": rank}


def queue_status(project=None):
    root = root_path()
    with database(root) as db:
        if db is None:
            return {"schema": 1, "waves": []}
        db.execute("BEGIN")
        waves, rank = [], 0
        now = wall()
        for row in live_rows(db):
            data = json.loads(row["data"])
            pending_rank = None
            if rankable(row, data):
                rank += 1
                pending_rank = rank
            if project is None or row["project"] == project:
                waves.append(_public_wave(row, data, pending_rank, now))
        history = db.execute(f"SELECT * FROM waves WHERE NOT ({LIVE}) AND (? IS NULL OR project=?) "
                             "ORDER BY CASE WHEN state='fenced' THEN 0 ELSE 1 END, at DESC, id LIMIT ?",
                             (project, project, 96 - len(waves)))
        waves.extend(_public_wave(row, json.loads(row["data"]), None, now) for row in history)
        return {"schema": 1, "waves": waves}


def change_queue(ticket, *, move=None, priority=None, expected=None):
    with database(root_path(), write=True) as db, transaction(db):
        rows = [row for row in live_rows(db) if rankable(row, json.loads(row["data"]))]
        index = next((index for index, row in enumerate(rows) if row["id"] == ticket), None)
        require(index is not None, "only a workstation job with pending work can change rank")
        require(expected is None or expected == index + 1, "queue rank changed; refresh before retrying")
        slots = [row["position"] for row in rows]
        row = rows.pop(index)
        if move == "withdraw":
            require(row["state"] == "waiting", "only a waiting workstation job can be withdrawn")
            # A worker observes withdrawal before the next reservation transaction.
            db.execute("UPDATE waves SET state='withdrawn',at=? WHERE id=?", (wall(), ticket))
            priority = row["priority"]
            target = None
        else:
            if priority is not None:
                target = next((i for i, peer in enumerate(rows) if peer["priority"] < priority), len(rows))
            else:
                target = {"top": 0, "up": max(0, index - 1), "down": min(len(rows), index + 1), "bottom": len(rows)}[move]
                priority = row["priority"]
            rows.insert(target, row)
            for position, peer in zip(slots, rows, strict=True):
                if peer["id"] == ticket:
                    db.execute("UPDATE waves SET priority=?,position=? WHERE id=?", (priority, position, ticket))
                elif position != peer["position"]:
                    db.execute("UPDATE waves SET position=? WHERE id=?", (position, peer["id"]))
        action = move or "priority"
        receipt = {"id": ticket, "action": action, "state": "withdrawn" if target is None else row["state"],
                   "previous_rank": index + 1, "rank": target + 1 if target is not None else None,
                   "previous_priority": row["priority"], "priority": priority}
        db.execute("INSERT INTO queue_events(wave,at,action,data) VALUES(?,?,?,?)", (ticket, wall(), action, json_text(receipt)))
        return receipt


def change_task_queue(ticket, task, digest, *, priority=None):
    """Change one pending member of a wave under the workstation reservation lock."""
    require(isinstance(digest, str) and DIGEST.fullmatch(digest), "a task control requires the observed task digest")
    require(priority is None or type(priority) is int and -100 <= priority <= 100, "priority must be -100..100")
    root = root_path()
    with database(root, write=True) as db, transaction(db):
        row = db.execute(f"SELECT * FROM waves WHERE id=? AND {LIVE}", (ticket,)).fetchone()
        require(row is not None and has_owner(root, ticket), "workstation job no longer has a live owner")
        data = json.loads(row["data"])
        require("task_priorities" in data, "this workstation job does not support task controls")
        selected = next((item for item in data["tasks"] if item["id"] == task), None)
        changed = "task is no longer pending in this workstation job or its digest changed; refresh before retrying"
        require(task in data["scope"] and selected is not None and selected["state"] == "queued"
                and selected["digest"] == digest, changed)
        with Store(Path(row["project"]), read_only=True) as store:
            require(str(store.project) == row["project"], "workstation project checkout is redirected")
            current = store.db.execute("SELECT state,digest,started,allocation FROM tasks WHERE id=?", (task,)).fetchone()
            require(current is not None and current["state"] == "queued" and current["digest"] == digest
                    and current["started"] is None and current["allocation"] is None, changed)
        previous = selected["priority"]
        action = "withdraw" if priority is None else "priority"
        state, at = row["state"], row["at"]
        now = wall()
        if priority is None:
            data["scope"].remove(task)
            data["task_priorities"].pop(task, None)
            selected.update(state="withdrawn", reason="withdrawn from this workstation job")
            selected["admission"] = task_admission(selected)
            for field in ("offer", "planning"):
                if data.get(field) is not None:
                    data[field] = [offer for offer in data[field] if offer["task"] != task]
            if data.get("next_task") == task:
                data["next_task"] = next((item["id"] for item in data["tasks"] if item["state"] == "queued"), None)
            if not data["scope"]:
                state, at = "withdrawn", now
        else:
            data["task_priorities"][task] = selected["priority"] = priority
        db.execute("UPDATE waves SET state=?,at=?,data=? WHERE id=?", (state, at, json_text(data), ticket))
        receipt = {"id": ticket, "task": task, "digest": digest, "action": action, "state": selected["state"],
                   "previous_priority": previous, "priority": selected["priority"]}
        db.execute("INSERT INTO queue_events(wave,at,action,data) VALUES(?,?,?,?)", (ticket, now, action, json_text(receipt)))
        return receipt


def external_reservation(store, task, allocation=None):
    with database(root_path(), write=True) as db, transaction(db):
        if allocation is None:
            db.execute("DELETE FROM external WHERE project=? AND task=?", (str(store.project), task))
        else:
            db.execute("INSERT OR REPLACE INTO external VALUES(?,?,?)", (str(store.project), task, json_text(allocation)))


class Workstation:
    def __init__(self, root, db, ticket, project, data):
        self.root, self.db, self.ticket, self.project = root, db, ticket, project
        self.data = data
        self.decisions = {}

    @classmethod
    @contextmanager
    def join(cls, store, targets, scope, priority, native, owner, publish_marker):
        root = root_path()
        root.mkdir(exist_ok=True)
        ticket = uuid4().hex[:12]
        worker = process_lock(root, ticket)
        marker = regular(root, "owner.json")
        with ExitStack() as cleanup, closing(sqlite3.connect(regular(root, "admission.sqlite"), timeout=0, isolation_level=None)) as legacy:
            try:
                legacy.execute("BEGIN")
                # In SQLite rollback journal mode the actual read pins a shared lock.
                legacy.execute("SELECT count(*) FROM sqlite_schema").fetchone()
            except sqlite3.OperationalError as exc:
                raise TaskError("another Research Ultra scheduler owns workstation admission; no job started") from exc
            cleanup.callback(worker.unlink, missing_ok=True)
            with closing(sqlite3.connect(worker, timeout=0, isolation_level=None)) as lock, database(root, write=True) as db:
                lock.execute("BEGIN EXCLUSIVE")
                project = str(store.project)
                data = {"targets": targets, "scope": [], "tasks": [], "allocations": [], "offer": None, "task_priorities": {}}
                with transaction(db):
                    fenced = fence_lost_owners(db, root, live_rows(db))
                require(not fenced, "workstation owner unconfirmed; reconcile stopped job trees before dispatch")
                with transaction(db):
                    if marker.exists():
                        require(json.loads(marker.read_bytes()) == {"queue": 1}, "previous owner unconfirmed; verify its processes, then recover the recorded project")
                    active = live_rows(db)
                    # Recheck while holding the same write lock used to grant reservations.
                    require(not fence_lost_owners(db, root, active), "workstation owner unconfirmed; reconcile stopped job trees before dispatch")
                    held = {name for row in active if row["project"] == project for name in json.loads(row["data"])["scope"]}
                    require(not held.intersection(targets) and (scope - held or not held),
                            "another Research Ultra scheduler wave already owns the requested tasks; inspect the workstation queue")
                    rows = store.tasks()
                    require(not any(row["state"] in ("running", "uncertain") and name not in held
                                    for name, row in rows.items()), "project needs process reconciliation")
                    data["scope"] = sorted(scope - held)
                    require(len(active) < 32, "workstation queue has 32 active waves")
                    now = wall()
                    data["planning"], data["tasks"] = _planning(store, rows, data["scope"], now)
                    if not marker.exists():
                        publish_marker(marker, {"queue": 1}, durable=True)
                    position = next((row["position"] for row in active if row["priority"] < priority
                                     and rankable(row, json.loads(row["data"]))), None)
                    if position is None:
                        position = active[-1]["position"] + 1 if active else 1
                    else:
                        db.execute(f"UPDATE waves SET position=position+1 WHERE {LIVE} AND position>=?", (position,))
                    db.execute("INSERT INTO waves VALUES(?,?,?,?,?,'waiting',?,?,?,?,?)",
                               (ticket, project, clean_label(store.project.name), owner, native, priority, position, now, now, json_text(data)))
                    db.execute("DELETE FROM waves WHERE state IN ('finished','withdrawn') AND id NOT IN "
                               "(SELECT id FROM waves WHERE state IN ('finished','withdrawn') ORDER BY at DESC LIMIT 64)")
                    db.execute("DELETE FROM queue_events WHERE seq <= coalesce((SELECT max(seq)-512 FROM queue_events),0)")
                station = cls(root, db, ticket, project, data)
                try:
                    yield station
                finally:
                    retry_sqlite_busy("workstation owner cleanup", clear_idle_marker, db, marker)

    def competition(self):
        """Read reservations and higher-ranked offers in the admission transaction."""
        rows = live_rows(self.db)
        fenced = fence_lost_owners(self.db, self.root, (row for row in rows if row["id"] != self.ticket), fresh=False)
        foreign, ahead = [], []
        for row in self.db.execute("SELECT project,task,allocation FROM external WHERE project<>?", (self.project,)).fetchall():
            allocation = json.loads(row["allocation"])
            if (allocation["gpus"] or any(map(shared_io, allocation["resources"]))) and completed_external(row["project"], row["task"]):
                self.db.execute("DELETE FROM external WHERE project=? AND task=?", (row["project"], row["task"]))
            else:
                foreign.append(allocation)
        higher = True
        present = False
        for row in live_rows(self.db):
            if row["id"] == self.ticket:
                self.data = json.loads(row["data"])
                higher, present = False, True
                continue
            data = json.loads(row["data"])
            if row["project"] != self.project:
                foreign.extend(data["allocations"])
            if higher and rankable(row, data):
                offers = data["offer"] if data["offer"] is not None else data.get("planning")
                ahead.append((row["project"], row["id"], offers))
        return foreign, ahead, fenced, present

    def _tasks(self, rows, attempts, *, admitted=None, reconcile=False):
        tasks = _task_rows(rows, self.data["scope"], attempts, self.decisions, priorities=self.data["task_priorities"],
                           admitted=admitted, reconcile=reconcile)
        # Withdrawals belong to this wave even if the unchanged task later runs in another wave.
        tasks.extend(task for task in self.data["tasks"] if task["state"] == "withdrawn")
        return tasks

    def reserve(self, offer, active, next_task, *, rows, attempts, decisions, admitted):
        self.decisions = decisions
        self.data.pop("planning", None)
        pending = {name: {**rows[name], "reason": entry["reason"]["message"], "ready": entry["ready"]}
                   for name, entry in decisions.items()}
        tasks = self._tasks(rows | pending, attempts, admitted=admitted)
        self.data.update(offer=offer, allocations=active, next_task=next_task, tasks=tasks, task_count=len(tasks))
        self.db.execute("UPDATE waves SET state=?,at=?,data=? WHERE id=? AND state IN ('waiting','running')",
                        ("running" if active else "waiting", wall(), json_text(self.data), self.ticket))

    def publish(self, rows, attempts, *, settled=False, fenced=False, outcome=None):
        with transaction(self.db):
            current = self.db.execute("SELECT state,data FROM waves WHERE id=?", (self.ticket,)).fetchone()
            # An operator may have changed a pending member since this scheduler's last admission pass.
            self.data = json.loads(current["data"])
            tasks = self._tasks(rows, attempts, reconcile=fenced)
            self.data["tasks"] = tasks[:32] if settled and not fenced else tasks
            self.data["task_count"] = len(tasks)
            if outcome is not None:
                self.data["outcome"] = "blocked" if outcome == "quiescent" and any(task["state"] == "queued" for task in tasks) else outcome
            self.data["allocations"] = [attempt.allocation for attempt in attempts.values()]
            state = "fenced" if fenced else "withdrawn" if current["state"] == "withdrawn" else "finished" if settled else (
                "running" if self.data["allocations"] else "waiting")
            self.db.execute("UPDATE waves SET state=?,at=?,data=? WHERE id=?", (state, wall(), json_text(self.data), self.ticket))
        return state


def queue_recover(store, marker, recover):
    root = marker.parent
    with database(root, write=True) as db, transaction(db):
        rows = live_rows(db)
        fence_lost_owners(db, root, rows)
        project = str(store.project)
        fenced = db.execute("SELECT id,project FROM waves WHERE state='fenced'").fetchall()
        matches = [row["id"] for row in fenced if row["project"] == project]
        require(matches or not rows and not fenced, "recover in the project of a fenced workstation job")
        names = recover(store) if matches else []
        for ticket in matches:
            db.execute("UPDATE waves SET state='finished',at=?,data=? WHERE id=?", (wall(), json_text({"targets": [], "tasks": [], "allocations": [], "recovered": names}), ticket))
        if not db.execute(f"SELECT 1 FROM waves WHERE {LIVE} OR state='fenced' LIMIT 1").fetchone():
            marker.unlink(missing_ok=True)
    for ticket in matches:
        process_lock(root, ticket).unlink(missing_ok=True)
    return names
