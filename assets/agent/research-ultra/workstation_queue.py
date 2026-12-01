"""Cross-process admission and queue order for the current workstation user."""

import json
import sqlite3
from contextlib import ExitStack, closing, contextmanager
from pathlib import Path
from uuid import uuid4

from task_protocol import Store, TaskError, clean_label, json_text, require, retry_sqlite_busy, sqlite_busy, wall

DB_NAME = "queue-v1.sqlite"
LIVE = "state IN ('waiting','running')"
ORDER = "position, id"


def root_path():
    root = Path.home().resolve() / ".research-ultra-workstation"
    require(root.resolve() == root and not root.is_junction(), "workstation state is redirected")
    return root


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
            db.execute("UPDATE waves SET state=?,at=? WHERE id=?", (state, wall(), row["id"]))
            db.execute("INSERT INTO queue_events(wave,at,action,data) VALUES(?,?,?,?)",
                       (row["id"], wall(), "owner_lost", json_text({"state": state})))
    return db.execute("SELECT 1 FROM waves WHERE state='fenced' LIMIT 1").fetchone() is not None


def queue_status(project=None):
    root = root_path()
    with database(root) as db:
        if db is None:
            return {"schema": 1, "waves": []}
        rows = db.execute(f"SELECT * FROM waves WHERE (? IS NULL OR project=?) ORDER BY CASE WHEN {LIVE} THEN 0 "
                          f"WHEN state='fenced' THEN 1 ELSE 2 END, CASE WHEN {LIVE} THEN position END, "
                          "at DESC, id LIMIT 96", (project, project))
        return {"schema": 1, "waves": [{**dict(row), "data": json.loads(row["data"])} for row in rows]}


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
        receipt = {"id": ticket, "previous_rank": index + 1, "rank": target + 1 if target is not None else None,
                   "previous_priority": row["priority"], "priority": priority}
        db.execute("INSERT INTO queue_events(wave,at,action,data) VALUES(?,?,?,?)", (ticket, wall(), move or "priority", json_text(receipt)))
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
                data = {"targets": targets, "scope": [], "tasks": [], "allocations": [], "offer": None}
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
                    require(not any(row["state"] in ("running", "uncertain") and name not in held
                                    for name, row in store.tasks().items()), "project needs process reconciliation")
                    data["scope"] = sorted(scope - held)
                    require(len(active) < 32, "workstation queue has 32 active waves")
                    if not marker.exists():
                        publish_marker(marker, {"queue": 1}, durable=True)
                    now = wall()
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
            if allocation["gpus"] and completed_external(row["project"], row["task"]):
                self.db.execute("DELETE FROM external WHERE project=? AND task=?", (row["project"], row["task"]))
            else:
                foreign.append(allocation)
        higher = True
        present = False
        for row in live_rows(self.db):
            if row["id"] == self.ticket:
                higher, present = False, True
                continue
            data = json.loads(row["data"])
            if row["project"] != self.project:
                foreign.extend(data["allocations"])
            if higher and rankable(row, data):
                ahead.append((row["project"], data["offer"]))
        return foreign, ahead, fenced, present

    def reserve(self, offer, active, next_task):
        self.data.update(offer=offer, allocations=active, next_task=next_task)
        self.db.execute("UPDATE waves SET state=?,at=?,data=? WHERE id=? AND state IN ('waiting','running')",
                        ("running" if active else "waiting", wall(), json_text(self.data), self.ticket))

    def publish(self, rows, selected, attempts, *, settled=False, fenced=False, outcome=None):
        tasks = []
        for name, row in rows.items():
            if name not in selected or row["spec"]["argv"] is None:
                continue
            spec = row["spec"]
            started = row["started"]
            if row["state"] == "running":
                attempt = attempts.get(name)
                sample = attempt.snapshot() if started is not None and attempt is not None and attempt.started == started else {}
            else:
                sample = (row["result"] or {}) if started is not None else {}
            tasks.append({"id": name, "title": spec["title"], "kind": spec["kind"], "state": row["state"],
                          "reason": row["reason"], "started": row["started"], "stopped": row["stopped"],
                          "demand": spec["resources"], "gpu_request": spec["gpu"], "allocation": row["allocation"],
                          "telemetry_source": spec["telemetry"], "telemetry": sample.get("telemetry"), "usage": sample.get("usage")})
        tasks.sort(key=lambda row: (0 if row["state"] == "running" else 1 if row["state"] == "queued" else 2,
                                    -(row["stopped"] or 0), row["id"]))
        self.data["tasks"] = tasks[:32]
        self.data["task_count"] = len(tasks)
        if outcome is not None:
            self.data["outcome"] = "blocked" if outcome == "quiescent" and any(task["state"] == "queued" for task in tasks) else outcome
        self.data["allocations"] = [attempt.allocation for attempt in attempts.values()]
        with transaction(self.db):
            current = self.db.execute("SELECT state FROM waves WHERE id=?", (self.ticket,)).fetchone()[0]
            state = "fenced" if fenced else "withdrawn" if current == "withdrawn" else "finished" if settled else (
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
