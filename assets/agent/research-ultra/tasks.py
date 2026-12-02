"""Research Ultra workstation task orchestration. Run trusted plans, not arbitrary remote jobs."""

import argparse
import json
import os
import signal
import sqlite3
import sys
import subprocess
import tempfile
import threading
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from contextlib import ExitStack, closing, contextmanager
from pathlib import Path

from run import gpu_lease, sha256
from gpu_telemetry import MAX_AGE_S, REUSE_S, admission_devices, age as gpu_age, collect_gpu, public as gpu_public
from harness_operations import read_snapshot, settle_wave, status as harness_status
from harness_trials import Trials
import research_blind as blind
from research_evidence import Evidence
from research_mail import record_notice
from research_knowledge import Knowledge, public_pin
from research_project import DefineRejected, Project, todo_create_args, validate_origin
from scientific_discovery import Discovery
from task_events import Events
from task_process import Child, host_capacity
from task_protocol import (ATTESTATIONS, COLLAB_KIND, COLLAB_SCOPE, SCHEMA, Store, TaskError, artifact_inventory, attest, bindings,
                           clean_label, gate_reason, ident, input_error, json_text, keys, project_file, receipt_seal, require,
                           retry_sqlite_busy, safe_env, sqlite_busy, wall)
from task_schedule import Supply, measured_profiles, order, paths
from workstation_queue import Workstation, change_queue, change_task_queue, external_reservation, queue_recover, queue_status, transaction

RUN_TICK = .6
FINISHED = {"succeeded", "failed", "timeout", "interrupted", "uncertain", "invalid_evidence", "launch_failed"}


def atomic(path, value, *, durable=False):
    fd, name = tempfile.mkstemp(prefix=".publish-", dir=path.parent)
    try:
        with os.fdopen(fd, "w", encoding="ascii", newline="\n") as f:
            f.write(json_text(value) + "\n")
            if durable:
                f.flush()
                os.fsync(f.fileno())
        os.replace(name, path)
    finally:
        Path(name).unlink(missing_ok=True)


@contextmanager
def host_authority():
    # One admission authority per workstation user, even across independent projects/profiles.
    root = Path.home().resolve() / ".research-ultra-workstation"
    require(root.resolve() == root, "workstation authority path is redirected")
    root.mkdir(exist_ok=True)
    lock, marker = root / "admission.sqlite", root / "owner.json"
    require(lock.resolve() == lock and marker.resolve() == marker, "workstation authority is redirected")
    with closing(sqlite3.connect(lock, timeout=0, isolation_level=None)) as db:
        try:
            db.execute("BEGIN EXCLUSIVE")
        except sqlite3.OperationalError as exc:
            raise TaskError("another Research Ultra scheduler owns workstation admission; no job started") from exc
        yield marker


def recover(store, marker=None):
    if marker is not None:
        require(marker.is_file(), "there is no outstanding workstation owner")
        owner = json.loads(marker.read_bytes())
        if owner == {"queue": 1}:
            return queue_recover(store, marker, recover)
        require(Path(owner["project"]) == store.project, "recover from the project recorded as workstation owner")
    with store.tx():
        current = store.tasks()
        now = wall()
        names = [row["id"] for row in current.values() if row["state"] in ("running", "uncertain")]
        for name in names:
            store.db.execute("UPDATE tasks SET state='interrupted',stopped=?,reason=? WHERE id=?",
                             (now, "operator confirmed stopped; not replayed", name))
            event = store.event(name, "recovered_without_replay")
            record_notice(store, event)
        store.set("supervisor", {"state": "recovered", "at": now})
    if marker is not None:
        marker.unlink()
    return names


def terminal(store, name, state, reason, result):
    store.db.execute("UPDATE tasks SET state=?,stopped=?,reason=?,result=? WHERE id=?",
                     (state, wall(), reason, json_text(result), name))
    event = store.event(name, state, {"reason": reason, "exit_code": result["exit_code"], "elapsed_s": result.get("elapsed_s")})
    record_notice(store, event)


def materialize(project, spec, result, *, partial=False):
    try:
        result["artifacts"] = artifact_inventory(project, spec, partial=partial)
        if not partial:
            result["receipt"] = receipt_seal(project, spec)
    except (OSError, ValueError, KeyError, TypeError):
        return "declared artifact or sealed run receipt unavailable or invalid"
    return None


def select_step(store, request, *, reserved=None):
    keys(request, "kind data", "adaptive research step")
    kind, data = request.get("kind"), request.get("data")
    if kind == "harness":
        return Trials(store).next_work(data, reserved=reserved)
    require(kind == "science", "select a Harness or scientific step")
    owner = os.environ.get("OMP_RU_WAVE_OWNER")
    if owner and Project(store).has_table("ru_goal_focus"):
        focus = store.db.execute("""SELECT f.goal AS id,f.revision FROM ru_goal_focus f
            JOIN ru_participants p ON p.id=f.actor
            WHERE p.session=? AND p.root=p.session AND p.role='main'""", (owner,)).fetchone()
        if focus is not None:
            require(isinstance(data, dict), "expected a scientific step request")
            goal = dict(focus)
            if "goal" in data and data["goal"] != goal:
                return {"state": "goal_scope_mismatch", "goal": goal}
            data = {**data, "goal": goal}
    return Discovery(store).status(data, reserved=reserved, choose=True)


class Attempt:
    def __init__(self, store, row, allocation, overlap, stopping, gpu_gate=None, *, advance=None):
        self.project, self.base = store.project, store.base
        self.row, self.spec, self.allocation = row, row["spec"], allocation
        self.name, self.overlap, self.stopping = row["id"], overlap, stopping
        self.gpu_gate = gpu_gate
        self.advance = advance
        self.lock = threading.Lock()
        self.child = None
        self.live = {}
        self.started = None
        self.spawn_mono = None

    def snapshot(self):
        with self.lock:
            return self.live

    def own_pid(self, pid, created):
        with self.lock:
            return self.child is not None and self.child.own_pid(pid, created)

    def work(self):
        spec = self.spec
        result = {"exit_code": None, "artifacts": {}, "receipt": None, "bindings": {}, "overlap": self.overlap}
        child, events, source, drained = None, None, None, True
        code, state, reason = None, "launch_failed", None
        entered, cpu_previous = time.monotonic(), None
        folder = self.base / "runs" / self.name
        operation = "opening the task ledger"
        launch_entered = False
        try:
            # Hash outside the DB write lock. Recheck gate identity and shutdown under the same lock as dispatch.
            with Store(self.project) as store:
                rows, gates = store.tasks(), store.gates()
                recorded, error = bindings(store, self.row, rows, gates, verify=True)
                error = error or input_error(self.project, spec)
                if error:
                    return "invalid_evidence", error, result
                operation = "preparing attempt files"
                for path in [*spec["artifacts"], *([spec["receipt"]] if spec["receipt"] else [])]:
                    if project_file(self.project, path).exists():
                        return "invalid_evidence", "declared output already exists; no process launched", result
                require(folder.resolve() == folder, "attempt log path is redirected")
                source = spec["telemetry"]
                events = Events(folder / ("stdout.log" if source == "stdout" else "events.jsonl") if source != "none" else None,
                                source == "stdout", training=source == "training")
                env = safe_env()
                gpu = self.allocation["gpus"]
                attempt_id = f'{self.allocation.get("workstation_job", "local")}:{self.name}'
                env.update(CUDA_VISIBLE_DEVICES=",".join("GPU-" + g[4:] for g in gpu), RU_TASK_ID=self.name,
                           RU_TASK_ATTEMPT=attempt_id, RU_TASK_EVENTS=str(folder / "events.jsonl"), PYTHONIOENCODING="utf-8")
                if source == "training":
                    env["PYTHONPATH"] = str(Path(__file__).resolve().parent)
                frame = None
                if self.gpu_gate is not None:
                    frame, allowed = self.gpu_gate()
                    if not allowed:
                        return "gpu_deferred", "GPU admission evidence changed before launch", {"gpu_frame": frame}
                operation = "claiming final authorization"
                with store.tx():
                    current = store.tasks()
                    reservation = current.get(self.name)
                    if (not reservation or reservation["digest"] != self.row["digest"] or reservation["state"] != "running"
                            or reservation["allocation"] != self.allocation):
                        return "invalid_evidence", "task identity or reservation changed before dispatch", result
                    fresh, changed = bindings(store, self.row, current, store.gates())
                    if not reservation["approved"]:
                        return "interrupted", "approval withdrawn before dispatch", result
                    if changed or fresh != recorded:
                        return "invalid_evidence", changed or "dependency version changed during admission", result
                    from research_goals import GOAL_HELD, Goals

                    if blocker := Goals(store).task_hold(self.name):
                        state = "research_step_deferred" if self.advance is not None else "ledger_deferred"
                        return state, blocker, result
                    if self.allocation.get("science_protocol"):
                        _, blocker = Discovery(store).admission(reservation, verify_governance=True)
                        if blocker:
                            if blocker == GOAL_HELD:
                                state = "research_step_deferred" if self.advance is not None else "ledger_deferred"
                                return state, blocker, result
                            return "invalid_evidence", blocker, result
                    if self.stopping.is_set():
                        return "interrupted", "stopped before launch", result
                    if frame is not None and gpu_age(frame) >= MAX_AGE_S:
                        return "gpu_deferred", "GPU observation expired before launch", {"gpu_frame": frame}
                    if self.advance is not None:
                        try:
                            selected = select_step(store, self.advance, reserved=self.name)
                        except TaskError:
                            selected = None
                        if selected != self.allocation["research_step"]:
                            return "research_step_deferred", "accepted evidence or research selection changed before launch", result
                    launch_entered = True
                    folder.mkdir(exist_ok=False)
                    result["bindings"] = recorded
                    operation = "starting the owned process"
                    with (folder / "stdout.log").open("xb") as out, (folder / "stderr.log").open("xb") as err:
                        child = Child(spec["argv"], project_file(self.project, spec["cwd"]), env, out, err)
                    self.started = wall()
                    self.spawn_mono = time.monotonic()
                    store.db.execute("UPDATE tasks SET started=? WHERE id=?", (self.started, self.name))
                    store.event(self.name, "spawned", {**self.allocation, "attempt": attempt_id,
                                                           **({"gpu_sample": frame["id"]} if frame is not None else {})})
            with self.lock:
                self.child = child
            operation = "supervising the owned process"
            start = time.monotonic()
            while True:
                now = time.monotonic()
                if self.stopping.is_set() or now - start >= spec["timeout"]:
                    state = "interrupted" if self.stopping.is_set() else "timeout"
                    drained = child.stop()
                    break
                elapsed = min(.3, max(.01, spec["timeout"] - (now - start)))
                try:
                    code = child.proc.wait(timeout=elapsed)
                except subprocess.TimeoutExpired:
                    pass
                if child.drained():
                    state = "succeeded" if code == 0 else "failed"
                    reason = None if code == 0 else "process exited non-zero"
                    break
                if code not in (None, 0):
                    drained = child.stop()
                    state, reason = "failed", "process exited non-zero"
                    break
                events.read()
                usage = child.sample()
                stamp = time.monotonic()
                if "cpu_s" in usage:
                    if cpu_previous and stamp > cpu_previous[0]:
                        usage["cpu_pct_one_core"] = round(100 * max(0, usage["cpu_s"] - cpu_previous[1]) / (stamp - cpu_previous[0]), 1)
                    cpu_previous = stamp, usage["cpu_s"]
                with self.lock:
                    self.live = {"usage": usage, **({"telemetry": events.snapshot()} if source != "none" else {})}
                if code is not None and not child.drained():
                    self.stopping.wait(min(.1, elapsed))  # A root exiting is not the end of its process tree.
            result["elapsed_s"] = round(time.monotonic() - start, 4)
            result["exit_code"] = child.proc.poll()
            result["usage"] = child.sample()
            events.read(final=True)
            if source != "none":
                result["telemetry"] = events.snapshot(final=True)
            if state in ("timeout", "interrupted"):
                reason = "owned tree stopped" if drained else "process tree shutdown unconfirmed"
        except (OSError, ValueError, sqlite3.Error) as exc:
            detail = getattr(exc, "sqlite_errorname", None) or getattr(exc, "winerror", None) or getattr(exc, "errno", None)
            reason = f"{operation}: {type(exc).__name__}" + (f" ({detail})" if detail is not None else "")
            if sqlite_busy(exc) and not launch_entered:
                return "ledger_deferred", reason, result
            if child is not None:
                try:
                    drained = child.stop()
                except OSError:
                    drained = False
                result["exit_code"] = child.proc.poll()
                state = "failed"
        finally:
            with self.lock:
                self.child = None
                if child is not None:
                    child.close()
        result["worker_s"] = round(time.monotonic() - entered, 4)
        if not drained:
            return "uncertain", "resource release unconfirmed; workstation admission fenced", result
        if state == "succeeded":
            reason = input_error(self.project, spec) or materialize(self.project, spec, result)
            if reason:
                state = "invalid_evidence"
        elif spec["checkpoint"] and self.started is not None and not input_error(self.project, spec):
            materialize(self.project, spec, result, partial=True)
        return state, reason, result


def view(store, *, host=None, gpu_frame=None, attempts=None, chain=None, now=None, include_harness=False, complete_members=False):
    from task_schedule import task_admission

    admissions = store.setting("task_admissions") or {}
    rows, gates = store.tasks(), store.gates()
    project = Project(store) if store.setting(COLLAB_SCOPE) is not None else None
    metadata, protocols = (project.task_metadata(), project.protocols()) if project else ({}, {})
    collaboration = project.snapshot(include_mail=True, complete_members=complete_members) if project else None
    roots = {member["id"]: member["root"] for member in collaboration["members"]} if complete_members and collaboration else {}
    limit = project.agent_limit() if project else None
    all_claims_reserved = limit is not None and limit <= store.agent_slots_in_use()
    job_rows = []
    for name, row in rows.items():
        spec, result = row["spec"], row["result"] or {}
        attempt = attempts.get(name) if attempts else None
        live = attempt.snapshot() if attempt and row["started"] is not None and attempt.started == row["started"] else {}
        logs = store.base / "runs" / name
        extra = project.project_task(row, rows, gates, metadata.get(name, {}), protocols.get(name)) if project else {}
        if roots:
            for role in ("creator", "owner", "assignee"):
                if (root := roots.get(extra.get(role))) is not None:
                    extra[f"{role}_root"] = root
        blocked = extra.get("blocked")
        if row["state"] == "queued" and not blocked:
            if not project:
                _, blocked = bindings(store, row, rows, gates, authorize=False)
            elif spec["kind"] != COLLAB_KIND and row["approved"]:
                blocked = row["reason"]
            elif spec["kind"] == COLLAB_KIND and all_claims_reserved:
                blocked = "all project Agent claims are reserved"
            if blocked:
                extra["blocked"] = blocked
        awaiting = "available for a project Agent claim" if spec["kind"] == COLLAB_KIND else "awaiting task approval" if not row["approved"] else None
        reason = (blocked or awaiting or row["reason"] or
                  ("awaiting native/external handoff" if not spec["argv"] else "ready; start the scheduler")) if row["state"] == "queued" else row["reason"]
        if spec["argv"] is not None:
            extra["admission"] = task_admission({**row, "reason": reason}, admissions.get(name))
            extra["digest"] = row["digest"]
        job_rows.append({"id": name, "title": spec["title"], "kind": spec["kind"], "parent": spec["parent"], "state": row["state"],
                         "approved": bool(row["approved"]), "deps": spec["deps"], "reason": reason,
                         "created": row["created"], "ready": row["ready"], "started": row["started"], "stopped": row["stopped"],
                         "allocation": row["allocation"], "demand": spec["resources"], "gpu_request": spec["gpu"],
                         "reference": row["ref"], "exit_code": result.get("exit_code"),
                         "artifacts": [{"path": p, "sha256": h} for p, h in result.get("artifacts", {}).items()],
                         "logs": [kind for kind in ("stdout", "stderr") if (logs / (kind + ".log")).is_file()],
                         "receipt": "verified at completion" if result.get("receipt") else "not verified" if spec["receipt"] else None,
                         "attestations": [kind for kind in ATTESTATIONS if extra.get("review") != "invalid_evidence"
                                          and (name, kind) in gates and not gate_reason(
                                              store.project, row, {"task": name, "require": kind}, gates)],
                         "checkpoint": spec["checkpoint"] if spec["checkpoint"] in result.get("artifacts", {}) else None,
                         "usage": live.get("usage") if row["state"] == "running" else result.get("usage"),
                         "telemetry": live.get("telemetry") if row["state"] == "running" else result.get("telemetry"),
                         "telemetry_source": spec["telemetry"],
                         **extra})
    observation = store.setting("observation") or {}
    if host is not None:
        def owns(uuid, pid, created):
            return any(uuid in attempt.allocation["gpus"] and attempt.own_pid(pid, created) for attempt in (attempts or {}).values())
        observation = {"at": now, "host": host, **gpu_public(gpu_frame, owns=owns), "critical_path": chain}
    job_rows.sort(key=lambda row: (0 if row["state"] in ("running", "external", "claimed") else 1 if row["state"] == "queued" else 2,
                                   -(row["stopped"] or 0), row["created"]))
    snapshot = {"schema": SCHEMA, "at": wall(), "scheduler": store.setting("supervisor"), "observation": observation,
                "capacity": store.setting("capacity"), "counts": dict(Counter(x["state"] for x in job_rows)), "tasks": job_rows}
    if project:
        snapshot["collaboration"] = collaboration
        snapshot["trials"] = Trials(store).view(rows, gates)
        snapshot["blind_pairs"] = blind.snapshot(store)
        snapshot["discovery"] = Discovery(store).snapshot()
        shared = Knowledge(store).snapshot()
        if shared is not None:
            snapshot["knowledge"] = shared
    if include_harness:
        snapshot["harness"] = harness_status(store, rows, gates)
    return snapshot


def publish(store, *, live=False, **opts):
    # Live telemetry is a cache. It must not hold the project or knowledge-bank writer lock.
    with read_snapshot(store) if live else store.tx():
        snapshot = view(store, **opts)
        path = store.base / "view.json"
        for retry in range(3):
            try:
                atomic(path, snapshot)
                break
            except PermissionError:
                if retry == 2:
                    raise
                time.sleep(.01)
    return snapshot


class Scheduler:
    def __init__(self, store, marker, policy, wait, targets, *, advance=None, strict_gpu=False):
        self.store, self.marker, self.policy, self.wait, self.targets = store, marker, policy, wait, targets
        self.advance = advance
        self.strict_gpu = strict_gpu
        self.selection = None
        self.caps = store.setting("capacity")
        require(self.caps is not None, "register a plan before running it")
        self.host = host_capacity()
        self.gpu_frame, self.gpu_at, self.gpu_release_at = None, 0., 0.
        self.foreign_gpus, self.gpu_refresh = set(), set()
        self.active, self.leases = {}, {}
        self.stop = threading.Event()
        self.wake = threading.Event()
        self.armed = False
        self.advance_deferred = False
        self.harness_wave = None
        self.audit = {"passes": 0, "admission_s": 0., "view_s": 0., "admitted": 0}
        self.settled = {}
        self.reasons = {}
        self.station = None
        self.pending = {}
        self.station_fenced = False
        self.native = clean_label(os.environ.get("OMP_RU_NATIVE_JOB")) or None

    def owner_pid(self, uuid, pid, created):
        return any(uuid in a.allocation["gpus"] and a.own_pid(pid, created) for a, _ in self.active.values())

    def observe_gpu(self, frame):
        stamp = frame["started_mono"]
        if stamp >= self.gpu_release_at and stamp >= self.gpu_at:
            self.gpu_frame, self.gpu_at = frame, stamp
            self.gpu_refresh.clear()

    def refresh_gpu(self, devices):
        self.gpu_refresh.update(devices)
        self.gpu_release_at = time.monotonic()
        self.gpu_frame, self.gpu_at = None, 0.
        self.wake.set()

    def gpu_gate(self, spec, allocated, prior):
        # Freeze the other reservations; a worker only reads the corresponding owned process handles.
        attempts = tuple(a for a, _ in self.active.values() if a.allocation["gpus"].keys() & allocated.keys())
        reservations = tuple(prior)

        def owns(uuid, pid, created):
            return any(uuid in a.allocation["gpus"] and a.own_pid(pid, created) for a in attempts)

        def check():
            frame = collect_gpu(fresh=True)
            devices = admission_devices(frame)
            measured = {uuid for uuid in allocated if all(a.spawn_mono is not None and a.spawn_mono < frame["started_mono"]
                        for a in attempts if uuid in a.allocation["gpus"])}
            eligible = dict(Supply(self.caps, self.host, devices, reservations, owns, measured).options(spec))
            return frame, all(eligible.get(uuid) == amount for uuid, amount in allocated.items())

        return check

    def claim(self, row, spec, allocation, pool, prior):
        leases = {}
        with ExitStack() as acquired:
            try:
                for uuid, device in allocation["gpus"].items():
                    index = device["index"]
                    if uuid in self.leases:
                        if self.leases[uuid][0] != index:
                            return "GPU device index changed while leased"
                        continue
                    lease = gpu_lease(uuid, index)
                    acquired.enter_context(lease)
                    leases[uuid] = index, lease
            except (OSError, ValueError, sqlite3.Error):
                return "GPU is leased by another trusted runner or its lock is unavailable"
            return self.claim_leased(row, spec, allocation, pool, prior, leases, acquired)

    def claim_leased(self, row, spec, allocation, pool, prior, leases, acquired):
        store, name = self.store, row["id"]
        if not self.armed and self.station is None:
            atomic(self.marker, {"project": str(store.project), "pid": os.getpid(), "at": wall()}, durable=True)
            self.armed = True
        with store.tx():
            from research_goals import Goals

            if blocker := Goals(store).task_hold(name):
                return blocker
            agent_slots = allocation["resources"].get("agent", 0)
            if agent_slots and store.agent_slots_in_use() + agent_slots > self.caps["limits"]["agent"]:
                return "project Agent slots were reserved before dispatch"
            if store.shared_tasks and store.db.execute("SELECT 1 FROM ru_skb_tasks WHERE task=?", (name,)).fetchone():
                _, stale = bindings(store, row, store.tasks(), store.gates(), verify=True)
                if stale:
                    return stale
            discovery = Discovery(store)
            if discovery.ready():
                science, reason = discovery.admission(row, allocation=allocation)
                if reason:
                    return reason
                if science:
                    allocation["science_protocol"] = science
            if self.selection is not None:
                allocation["research_step"] = self.selection
            if self.station:
                allocation["workstation_job"] = self.station.ticket
            if spec["gpu"] and spec["gpu"].get("strict"):
                allocation["gpu_mode"] = "strict"
            changed = store.db.execute("UPDATE tasks SET state='running',ready=?,reason=NULL,allocation=? WHERE id=? AND digest=? AND state='queued' AND approved=1",
                                       (row["ready"], json_text(allocation), name, row["digest"])).rowcount
            if changed != 1:
                return "approval or queue state changed"
            store.event(name, "admitted", {"policy": self.policy, "allocation": allocation,
                                           "wait_s": round(wall() - row["ready"], 4),
                                           "native_job": self.native, **({"workstation_job": self.station.ticket} if self.station else {})})
            if self.selection is not None:
                kind = self.advance["kind"]
                store.event(name, f"{kind}_step_selected", self.selection)
        self.leases.update(leases)
        acquired.pop_all()  # The scheduler now owns these leases.
        for ongoing, _ in self.active.values():
            ongoing.overlap = True
        gate = self.gpu_gate(spec, allocation["gpus"], prior) if allocation["gpus"] else None
        attempt = Attempt(store, row, allocation, any(item["gpus"] or "cpu" in item["resources"] for item in prior),
                          self.stop, gate, advance=self.advance)
        if self.station:
            self.pending[name] = attempt
        else:
            self.start_attempt(name, attempt, pool)
        self.audit["admitted"] += 1
        return None

    def start_attempt(self, name, attempt, pool):
        future = pool.submit(attempt.work)
        self.active[name] = attempt, future
        future.add_done_callback(lambda _: self.wake.set())


    def collect(self):
        store = self.store
        for name, (attempt, future) in list(self.active.items()):
            if not future.done():
                continue
            try:
                state, reason, result = future.result()
                result["overlap"] = attempt.overlap
            except Exception:
                state, reason, result = "uncertain", "worker returned no containment proof", {"exit_code": None}
            if state in ("gpu_deferred", "research_step_deferred", "ledger_deferred"):
                with store.tx():
                    store.db.execute("UPDATE tasks SET state='queued',allocation=NULL,reason=? WHERE id=?", (reason, name))
                    data = {"reason": reason}
                    if state == "gpu_deferred":
                        data["gpu_sample"] = result["gpu_frame"]["id"]
                    store.event(name, state, data)
                self.active.pop(name)
                if state == "research_step_deferred":
                    self.reasons[name] = reason
                    # End this wave without selecting a replacement or retrying the reserved task.
                    self.advance_deferred = True
                elif state == "gpu_deferred":
                    self.observe_gpu(result["gpu_frame"])
                continue
            with store.tx():
                if state == "succeeded":
                    rebound, invalid = bindings(store, attempt.row, store.tasks(), store.gates(), verify=True)
                    if invalid or rebound != result["bindings"]:
                        state, reason = "invalid_evidence", invalid or "dependency version changed before publication"
                terminal(store, name, state, reason, result)
            self.settled[name] = state
            if reason:
                self.reasons[name] = reason
            else:
                self.reasons.pop(name, None)
            self.active.pop(name)
            if state == "uncertain":
                self.stop.set()
            elif attempt.started is not None and attempt.allocation["gpus"]:
                self.refresh_gpu(attempt.allocation["gpus"])
        if "uncertain" in self.settled.values():
            return  # Publish the workstation fence before closing the last lease.
        in_use = {uuid for a, _ in self.active.values() for uuid in a.allocation["gpus"]}
        for uuid in self.leases.keys() - in_use:
            self.leases.pop(uuid)[1].__exit__(None, None, None)

    def priority_scope(self, rows):
        if self.station is not None:
            return set(self.station.data["scope"])
        if self.advance is not None:
            return set(self.targets)
        if not self.targets:
            return rows.keys()
        selected, todo = set(), list(self.targets)
        while todo:
            name = todo.pop()
            if name not in selected:
                require(name in rows, f"unknown wake target: {name}")
                selected.add(name)
                todo.extend(d["task"] for d in rows[name]["spec"]["deps"])
        return selected

    def _eligibility(self, row, rows, gates, goals, discovery):
        from task_schedule import Blocker

        name, spec = row["id"], row["spec"]
        if spec["argv"] is not None and (hold := goals.task_hold(name)):
            return Blocker("goal", hold)
        if not row["approved"]:
            return Blocker("approval", "awaiting task approval")
        _, dependency = bindings(self.store, row, rows, gates, authorize=False)
        if dependency:
            for edge in spec["deps"]:
                if dependency == gate_reason(self.store.project, rows[edge["task"]], edge, gates):
                    return Blocker("dependency", dependency, task=edge["task"], require=edge["require"])
            return Blocker("dependency", dependency)
        if discovery is not None and (blocker := discovery.admission(row)[1]):
            return Blocker("science", blocker)
        if spec["argv"] is None:
            return Blocker("handoff", "awaiting native/external handoff")
        return None

    def _workstation_priority(self, spec, allocation, ahead, capacity, used, supply, protect):
        from task_schedule import Blocker, priority_conflicts

        avoid = set()
        for project, ticket, offers in ahead:
            if offers is None:  # Older writers supplied no demand before their first admission pass.
                return None, Blocker("priority", "higher-ranked workstation job is planning its reservation", wave=ticket)
            local = supply if project == self.station.project else None
            for offer in offers:
                conflicts = tuple(priority_conflicts(spec["resources"], offer["resources"], capacity, used, local))
                if not conflicts:
                    devices = allocation["gpus"].keys() & set(offer["gpus"])
                    if not devices:
                        continue
                    avoid.update(offer["gpus"])
                    replacement, _ = supply.evaluate(spec, protect=protect, avoid=avoid)
                    if replacement is not None:
                        allocation = replacement
                        continue
                    conflicts = tuple(sorted(devices))
                task = offer["task"]
                return None, Blocker("priority", f"workstation resources reserved for higher-ranked task {task}", conflicts, task=task, wave=ticket)
        return allocation, None


    def admit(self, rows, pool):
        from research_goals import Goals
        from task_schedule import Blocker, shared_io, wait_decision, workstation_wait
        from workstation_queue import io_capacity

        tick = time.monotonic()
        now = wall()
        store = self.store
        foreign, ahead, fenced, present = self.station.competition() if self.station else ([], [], False, True)
        self.station_fenced = fenced
        if not present:
            self.stop.set()
            return None, {}
        priorities = self.station.data["task_priorities"] if self.station else {}
        selected, gates = self.priority_scope(rows), store.gates()
        scores, chains, known = paths(rows, measured_profiles(rows))
        goals = Goals(store)
        discovery = Discovery(store)
        if not discovery.ready():
            discovery = None
        ready, reasons, decisions = [], {}, {}
        self.admission_decisions = decisions
        previous = self.admission_before = store.setting("task_admissions") or {}
        observation = {"at": now}

        def defer(row, blocker, *, eligible=False, observed=observation):
            name = row["id"]
            ready_at = row["ready"] if eligible else None
            reasons[name] = (ready_at, blocker.message)
            decision = wait_decision(row, blocker, observed, previous=previous.get(name))
            decision["ready"] = ready_at
            decisions[name] = decision

        for name, row in rows.items():
            if row["state"] != "queued" or (self.station and name not in selected) or row["spec"]["kind"] == COLLAB_KIND:
                continue
            blocker = self._eligibility(row, rows, gates, goals, discovery)
            if blocker is None and name not in selected:
                blocker = Blocker("scope", "outside selected native wake wave")
            if blocker:
                defer(row, blocker)
            else:
                ready.append({**row, "ready": row["ready"] or now})
        ready.sort(key=lambda row: order(row, now, scores, chains, policy=self.policy, priority=priorities.get(row["id"])))
        active = [r["allocation"] for r in rows.values() if r["state"] in ("running", "external", "claimed") and r["allocation"]]
        foreign_gpus = {uuid for allocation in foreign for uuid in allocation["gpus"]}
        released = self.foreign_gpus - foreign_gpus
        self.foreign_gpus = foreign_gpus
        if released and any(row["spec"]["gpu"] and released.intersection(row["spec"]["gpu"]["devices"]) for row in ready):
            self.refresh_gpu(released)
        frame = self.gpu_frame
        gpu_observation = {"at": now, "gpu_sample": frame["id"] if frame else None,
                           "gpu_state": "stale" if frame and gpu_age(frame, now=now, monotonic=tick) >= MAX_AGE_S else "unknown"}
        gpus = admission_devices(frame, now=now, monotonic=tick)
        measured = {uuid for uuid, device in gpus.items() if all(a.spawn_mono is not None and a.spawn_mono < device["sample_started"]
                    for a, _ in self.active.values() if uuid in a.allocation["gpus"])}
        supply = Supply(self.caps, self.host, gpus, active, self.owner_pid, measured, foreign_gpus)
        machine_used = Counter()
        machine_caps = {"cpu": self.host["cpu"], "ram_mib": self.host["ram_available_mib"]} if self.station else {}
        io_unavailable = False
        if self.station and any(shared_io(key) for row in ready for key in row["spec"]["resources"]):
            try:
                machine_caps.update(io_capacity(self.station.root))
            except (OSError, ValueError):
                io_unavailable = True
        if self.station:
            for reservation in active + foreign:
                machine_used.update(reservation["resources"])
        attempts = {name: attempt for name, (attempt, _) in self.active.items()}
        protect, offer = None, None
        admitted = {}
        ledger_busy = False
        for row in ready:
            spec, name = row["spec"], row["id"]
            if self.strict_gpu and spec["gpu"]:
                spec = {**spec, "gpu": {**spec["gpu"], "strict": True, "shared": False}}
            if self.stop.is_set():
                defer(row, Blocker("stopping", "supervisor stopping"), eligible=True)
                continue
            if fenced:
                defer(row, Blocker("reconcile", "workstation process ownership needs reconciliation"), eligible=True)
                continue
            if ledger_busy:
                defer(row, Blocker("ledger_busy", "project ledger busy before admission"), eligible=True)
                continue
            if io_unavailable and (pools := tuple(key for key in spec["resources"] if shared_io(key))):
                defer(row, Blocker("pool_configuration", "workstation I/O pool configuration is unreadable or invalid", pools), eligible=True)
                continue
            allocation, blocker = supply.evaluate(spec, protect=protect)
            if allocation is not None:
                blocker = workstation_wait(spec["resources"], machine_caps, machine_used)
                if blocker:
                    allocation = None
            serial = self.policy == "serial" and (attempts or admitted)
            if allocation is not None and serial:
                defer(row, Blocker("serial", "serial policy"), eligible=True)
                continue
            candidate = None
            if self.station and offer is None and not serial and (allocation is not None or blocker.internal):
                if allocation is not None:
                    candidate = {"task": name, "resources": spec["resources"], "gpus": sorted(allocation["gpus"])}
                else:
                    # Preserve rank on the pools that are busy now. Reconsider the full vector once they drain.
                    candidate = {"task": name, "resources": {key: units for key, units in spec["resources"].items() if key in blocker.pools},
                                 "gpus": [uuid for uuid in (spec["gpu"]["devices"] if spec["gpu"] else ()) if uuid in blocker.pools]}
            if allocation is not None and ahead:
                allocation, blocker = self._workstation_priority(spec, allocation, ahead, machine_caps, machine_used, supply, protect)
            if allocation is not None:
                try:
                    reason = self.claim(row, spec, allocation, pool, active)
                except sqlite3.OperationalError as error:
                    if not sqlite_busy(error):
                        raise
                    self._note_busy("project admission", error)
                    # Keep any earlier committed reservations, and do not attempt more from this ledger this pass.
                    ledger_busy = True
                    defer(row, Blocker("ledger_busy", "project ledger busy before admission"), eligible=True)
                    continue
                if reason is None:
                    supply.add(allocation)
                    active.append(allocation)
                    admitted[name] = allocation
                    if self.station:
                        machine_used.update(allocation["resources"])
                    continue
                candidate = None
                blocker = Blocker("reservation_changed", reason)
            if candidate is not None:
                offer = candidate
            observed = observation
            if spec["gpu"] and blocker.code != "capacity" and any(uuid in blocker.pools for uuid in spec["gpu"]["devices"]):
                observed = gpu_observation if blocker.code == "gpu_telemetry" else {**gpu_observation, "gpu_state": "verified"}
            defer(row, blocker, eligible=True, observed=observed)
            if self.policy == "critical" and blocker.internal and protect is None:
                protect = (*supply.protected(spec), name)
        if self.station:
            next_task = offer["task"] if offer else next((row["id"] for row in ready if row["id"] in reasons), next(iter(reasons), None))
            self.station.reserve([offer] if offer else [], [a.allocation for a in attempts.values()] + list(admitted.values()), next_task,
                                 rows=rows, attempts=attempts, decisions=decisions, admitted=admitted)
        candidates = [name for name in scores if name in selected]
        longest = max(candidates, key=lambda n: (scores[n], len(chains[n]), n), default=None)
        chain = {"tasks": chains[longest], "estimated_s": scores[longest] if known[longest] else None,
                 "protected": protect[2] if protect else None} if longest else None
        self.audit["passes"] += 1
        self.audit["admission_s"] += time.monotonic() - tick
        return chain, reasons

    def _record_reasons(self, rows, reasons):
        if not reasons:
            return
        store = self.store
        decisions = self.admission_decisions
        previous = self.admission_before
        changes = []
        for name, (ready_at, reason) in reasons.items():
            if reason and name in self.targets:
                self.reasons[name] = reason
            row = rows[name]
            if row["reason"] != reason or row["ready"] != ready_at or previous.get(name) != decisions[name]:
                changes.append((name, ready_at, reason))
        if not changes:
            return
        with store.tx():
            current = store.setting("task_admissions") or {}
            dirty = False
            for name, ready_at, reason in changes:
                if current.get(name) != previous.get(name):
                    continue  # A newer decision can already belong to a different wave for this task.
                row = rows[name]
                changed = store.db.execute("UPDATE tasks SET ready=?,reason=? WHERE id=? AND state='queued' AND digest=? "
                                           "AND approved=? AND ready IS ? AND reason IS ?",
                                           (ready_at, reason, name, row["digest"], row["approved"], row["ready"], row["reason"]))
                if changed.rowcount:
                    current[name] = decisions[name]
                    dirty = True
                    if row["reason"] != reason:
                        store.event(name, "blocked", {"reason": reason, "admission": decisions[name]})
            if dirty:
                store.set("task_admissions", current)

    def _note_busy(self, phase, error):
        counts = self.audit.setdefault("sqlite_contention", {})
        if phase not in counts:
            print(f"Research Ultra: deferring {phase} ({error.sqlite_errorname}).", file=sys.stderr, flush=True)
        counts[phase] = counts.get(phase, 0) + 1

    def _finish_ledger(self, status, ownership, chain):
        store = self.store
        with store.tx():
            previous = store.setting("supervisor")
            if not self.station or (previous or {}).get("workstation_job") == self.station.ticket:
                store.set("supervisor", {"state": status, "at": wall(), "policy": self.policy, **ownership})
            store.set("last_run", self.audit)
            store.set("observation", {"at": wall(), "host": self.host, **gpu_public(self.gpu_frame), "critical_path": chain})
            store.event(None, "supervisor_stopped", {"state": status, **ownership, **self.audit})
            return store.db.execute("SELECT max(seq) FROM events").fetchone()[0]

    def run(self):
        store = self.store
        initial = store.tasks()
        if self.advance is not None:
            if self.selection is None:
                with read_snapshot(store):
                    self.selection = select_step(store, self.advance)
            self.audit["research_step"] = self.selection
            if self.selection["state"] != "selected":
                return {"state": "quiescent", "counts": dict(Counter(row["state"] for row in initial.values())),
                        "targets": {}, "states": {}, **self.audit}
            self.targets = [self.selection["task"]]
        if self.station is None:
            require(not self.marker.exists(), "previous owner unconfirmed; verify its processes, then recover the recorded project")
            require(not any(r["state"] in ("running", "uncertain") for r in initial.values()), "project needs process reconciliation")
        runs = store.base / "runs"
        require(runs.resolve() == runs, "attempt directory is redirected")
        runs.mkdir(exist_ok=True)
        review_scope = self.priority_scope(initial) if self.targets or self.station else None
        begun = time.monotonic()
        native = self.native
        ownership = {"native_job": native, **({"workstation_job": self.station.ticket} if self.station else {})}
        with store.tx():
            store.set("supervisor", {"state": "running", "at": wall(), "policy": self.policy, **ownership})
            store.event(None, "supervisor_started", {"policy": self.policy, "targets": self.targets, **ownership})
            start_seq = store.db.execute("SELECT max(seq) FROM events").fetchone()[0]
        cpu = min(self.caps["limits"]["cpu"], self.host["cpu"], 512)
        quiet_since = time.monotonic()
        chain = None
        gpu_future = None
        failed_wave = False
        try:
            with ThreadPoolExecutor(max_workers=cpu + 1, thread_name_prefix="ru-owned") as pool:
                try:
                    while True:
                        self.wake.clear()
                        phase = "collecting completions"
                        try:
                            self.collect()
                            phase = "reading the task ledger"
                            rows = store.tasks()
                            selected = self.priority_scope(rows)
                            probe = any(r["spec"]["gpu"] and r["id"] in selected and (r["state"] == "running" or
                                        r["state"] == "queued" and r["approved"] and r["spec"]["argv"] is not None) for r in rows.values())
                            now = time.monotonic()
                            if gpu_future and gpu_future.done():
                                sampled = gpu_future.result()
                                self.observe_gpu(sampled)
                                gpu_future = None
                            refresh = self.gpu_at < self.gpu_release_at
                            initial_gpu = (probe or refresh) and self.gpu_at == 0
                            if (probe or refresh) and gpu_future is None and now - self.gpu_at >= REUSE_S and (refresh or not self.stop.is_set()):
                                gpu_future = pool.submit(collect_gpu, since=self.gpu_release_at)
                                gpu_future.add_done_callback(lambda _: self.wake.set())
                            self.host = host_capacity()
                            if not self.stop.is_set() and not self.advance_deferred:
                                phase = "workstation admission" if self.station else "admission"
                                if self.station:
                                    with transaction(self.station.db, reservation=True):
                                        rows = store.tasks()
                                        chain, reasons = self.admit(rows, pool)
                                    for name, attempt in self.pending.items():
                                        self.start_attempt(name, attempt, pool)
                                    self.pending.clear()
                                else:
                                    chain, reasons = self.admit(rows, pool)
                                phase = "recording queue reasons"
                                self._record_reasons(rows, reasons)
                            tick = time.monotonic()
                            attempts = {k: a for k, (a, _) in self.active.items()}
                            phase = "publishing the live project view"
                            publish(store, live=True, host=self.host, gpu_frame=self.gpu_frame, attempts=attempts, chain=chain, now=wall())
                            if self.station and "uncertain" not in self.settled.values():
                                phase = "publishing the live workstation view"
                                rows = store.tasks()
                                self.station.publish(rows, attempts)
                                selected = self.priority_scope(rows)
                            self.audit["view_s"] += time.monotonic() - tick
                            if self.active:
                                quiet_since = time.monotonic()
                            elif not self.gpu_refresh and (self.advance_deferred or self.stop.is_set() or self.station_fenced or not initial_gpu and (
                                  self.targets and all(rows[n]["state"] in FINISHED for n in self.targets) or
                                  self.wait is not None and time.monotonic() - quiet_since >= self.wait or
                                  self.wait is None and not any(rows[n]["state"] == "queued" for n in selected))):
                                break
                        except sqlite3.OperationalError as error:
                            # A half-committed cross-ledger reservation requires reconciliation.
                            if not sqlite_busy(error) or self.pending:
                                raise
                            self._note_busy(phase, error)
                        self.wake.wait(RUN_TICK)
                except sqlite3.Error as error:
                    failed_wave = True
                    # Leave owned children supervised through exit or their original timeout.
                    self.audit["sqlite_failure"] = {"phase": phase, "code": getattr(error, "sqlite_errorname", None)}
                    raise
                except BaseException:
                    failed_wave = True
                    self.stop.set()
                    raise
        finally:
            retry_sqlite_busy("recording task completions", self.collect)
            uncertain = "uncertain" in self.settled.values() or failed_wave and bool(self.pending)
            status = "fenced" if uncertain else "interrupted" if failed_wave or self.stop.is_set() or self.station_fenced else "quiescent"
            self.audit.update({"wall_s": time.monotonic() - begun, "states": self.settled, "reasons": self.reasons})
            stop_seq = retry_sqlite_busy("settling the task ledger", self._finish_ledger, status, ownership, chain)
            if self.armed and not uncertain:
                self.marker.unlink()
            snapshot = retry_sqlite_busy("publishing the final project view", publish, store)
            if self.station:
                rows = retry_sqlite_busy("reading the final task ledger", store.tasks)
                retry_sqlite_busy("publishing the final workstation view", self.station.publish, rows, {},
                                  settled=True, fenced=uncertain, outcome=status)
            for _, lease in self.leases.values():
                lease.__exit__(None, None, None)
        self.harness_wave = (snapshot, review_scope, start_seq, stop_seq) if status == "quiescent" else None
        return {"state": status, "counts": snapshot["counts"], "targets": {n: next(r["state"] for r in snapshot["tasks"] if r["id"] == n)
                                                                          for n in self.targets}, **self.audit}


def external(store, name, *, reference=None, devices=(), failed=False):
    rows = store.tasks()
    row = rows.get(name)
    require(row is not None and row["spec"]["argv"] is None and row["spec"]["kind"] != COLLAB_KIND and row["approved"],
            "not an approved native/external task")
    spec = row["spec"]
    gates = store.gates()
    bound, error = bindings(store, row, rows, gates, verify=True)
    if reference is None:
        require(row["state"] == "external", "record the native/external identity with adopt first")
        reason = "external operator reported failure" if failed else error or input_error(store.project, spec)
        result = {"exit_code": None, "artifacts": {}, "receipt": None, "bindings": bound, "external": row["ref"]}
        if not reason:
            reason = materialize(store.project, spec, result)
        state = "failed" if failed else "invalid_evidence" if reason else "succeeded"
        with store.tx():
            newest = store.tasks()
            require(newest[name]["state"] == "external", "external result already recorded")
            fresh, changed = bindings(store, row, newest, store.gates())
            if state == "succeeded" and (fresh != bound or changed or row["result"]["bindings"] != bound):
                state, reason = "invalid_evidence", changed or "dependency version changed since external handoff"
            terminal(store, name, state, reason, result)
        return state
    require(clean_label(reference) == reference and bool(reference), "native reference must be a short local ID")
    require(row["state"] == "queued" and not error and not input_error(store.project, spec), error or "external task is not eligible")
    caps, declared = store.setting("capacity"), spec["gpu"]
    require(len(set(devices)) == len(devices) == (declared["count"] if declared else 0), "provide each already-used GPU UUID once")
    gpu = {}
    for uuid in devices:
        require(uuid in declared["devices"] and declared["vram_mib"] <= caps["gpus"][uuid]["vram_mib"], "undeclared external GPU assignment")
        gpu[uuid] = {"slots": caps["gpus"][uuid]["slots"], "vram_mib": declared["vram_mib"]}
    allocation = {"resources": spec["resources"], "gpus": gpu}
    with store.tx():
        newest = store.tasks()
        fresh, changed = bindings(store, row, newest, store.gates())
        require(newest[name]["state"] == "queued" and newest[name]["approved"] and fresh == bound and not changed,
                "external approval, queue state or gate changed")
        require(not any(r["ref"] == reference for r in newest.values()), "native reference is already registered")
        slots = allocation["resources"].get("agent", 0)
        require(not slots or store.agent_slots_in_use() + slots <= caps["limits"]["agent"], "project Agent slots already reserved")
        discovery = Discovery(store)
        if discovery.ready():
            science, reason = discovery.admission(row, allocation=allocation)
            require(not reason, reason)
            if science:
                allocation["science_protocol"] = science
        store.db.execute("UPDATE tasks SET state='external',ref=?,started=?,allocation=?,result=?,reason=? WHERE id=?",
                         (reference, wall(), json_text(allocation), json_text({"bindings": bound}), "observed only; never launched here", name))
        store.event(name, "external_adopted", {"reference": reference, "allocation": allocation})
        # The legacy-exclusive admission lock is held by the caller. Preserve an observed reservation
        # on the machine before committing project adoption so a crash can only overcount it.
        external_reservation(store, name, allocation)
    return "external"


def read_plan(path):
    with path.open("rb") as f:
        data = f.read(2 * 1024**2 + 1)
    require(len(data) <= 2 * 1024**2, "plan exceeds 2 MiB")
    return json.loads(data)


def cli():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--project", type=Path, default=Path.cwd(), help="trusted project root for registration and observation")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("submit").add_argument("plan", type=Path)
    for cmd in ("approve", "unapprove"):
        sub.add_parser(cmd).add_argument("ids", nargs="+", type=ident)
    run = sub.add_parser("run")
    run.add_argument("--policy", choices=("critical", "fifo", "serial"), default="critical")
    run.add_argument("--strict-gpu", action="store_true", help="require strict benchmark admission for this wave's GPU tasks")
    run.add_argument("--wait", type=float, default=0., help="maximum idle seconds awaiting resource/gate changes")
    run.add_argument("--queued", action="store_true", help="remain queued for approval, dependencies or resources")
    run.add_argument("--priority", type=int, help="workstation queue priority from -100 to 100")
    run.add_argument("--until", type=ident, action="append", default=[], help="only run this task and ancestors; native completion is the wake signal")
    run.add_argument("--advance", help="JSON request selecting one approved local Harness or scientific experiment")
    sub.add_parser("status")
    queue = sub.add_parser("queue", help="inspect and reorder this user's workstation queue")
    queue_commands = queue.add_subparsers(dest="queue_cmd")
    move = queue_commands.add_parser("move")
    move.add_argument("job")
    move.add_argument("position", choices=("top", "up", "down", "bottom", "withdraw"))
    move.add_argument("--expected-rank", type=int)
    priority = queue_commands.add_parser("priority")
    priority.add_argument("job")
    priority.add_argument("value", type=int)
    priority.add_argument("--expected-rank", type=int)
    withdraw = queue_commands.add_parser("withdraw")
    withdraw.add_argument("job")
    withdraw.add_argument("--expected-rank", type=int)
    for control in (priority, withdraw):
        control.add_argument("--task", type=ident, help="change only this pending task in the job")
        control.add_argument("--expected-digest", help="require this task definition digest for task controls")
    sub.add_parser("todo", help="read the current project ledger and full participant roster")
    sub.add_parser("collaborate", help="invoke the normal project tool bridge over stdin")
    goal = sub.add_parser("goal", help="view or update the project's shared research goals")
    goal.add_argument("operation", choices=("view", "create", "patch", "link", "complete", "candidate", "note", "score", "reveal"))
    goal.add_argument("specification", nargs="?", type=Path, help="JSON request (defaults to stdin)")
    behavior = sub.add_parser("behavior", help="inspect or manage the project's research behavior policy")
    behavior.add_argument("operation", choices=("view", "observe", "auto", "override", "pause", "accept", "reject", "dismiss"))
    behavior.add_argument("specification", nargs="?", type=Path, help="JSON request (defaults to stdin)")
    knowledge_enroll = sub.add_parser("knowledge-enroll")
    knowledge_enroll.add_argument("id", type=ident)
    knowledge_enroll.add_argument("--initialize", action="store_true", help="explicitly create a new knowledge catalog")
    for name in ("knowledge-publish", "knowledge-search", "knowledge-open", "knowledge-link", "knowledge-bind"):
        sub.add_parser(name).add_argument("specification", type=Path)
    knowledge_withdraw = sub.add_parser("knowledge-withdraw")
    knowledge_withdraw.add_argument("id", type=ident)
    knowledge_withdraw.add_argument("version", type=int)
    knowledge_withdraw.add_argument("reason")
    sub.add_parser("evidence-publish", help="publish reviewed project evidence").add_argument("publication", type=Path)
    withdraw = sub.add_parser("evidence-withdraw", help="withdraw an exact project evidence version")
    withdraw.add_argument("id", type=ident)
    withdraw.add_argument("version", type=int)
    withdraw.add_argument("reason")
    for name in ("harness-enroll", "harness-stage", "harness-transfer"):
        sub.add_parser(name).add_argument("specification", type=Path)
    sub.add_parser("harness-inspect").add_argument("episode", type=ident)
    sub.add_parser("blind-enroll").add_argument("specification", type=Path)
    blind_run = sub.add_parser("blind-run", help="execute a frozen independent pair with explicit disclosure and execution authorization")
    blind_run.add_argument("pair", type=ident)
    route = blind_run.add_mutually_exclusive_group(required=True)
    route.add_argument("--authorize-pixel", action="store_true", help="authorize disclosure and the two frozen Pixel MAX attempts")
    route.add_argument("--loopback", help="use a non-forwarding local verification route")
    for name in ("blind-status", "blind-reveal"):
        sub.add_parser(name).add_argument("pair", type=ident)
    for name in ("science-question", "science-experiment", "science-status"):
        sub.add_parser(name).add_argument("specification", type=Path)
    sub.add_parser("inspect").add_argument("id", type=ident)
    audit = sub.add_parser("audit")
    audit.add_argument("--last", type=int, default=100)
    recover_ = sub.add_parser("recover")
    recover_.add_argument("--confirm-stopped", required=True, action="store_true", help="attest that the previous owner and its process trees are stopped")
    for cmd in ("attest", "revoke"):
        gate = sub.add_parser(cmd)
        gate.add_argument("id", type=ident)
        gate.add_argument("kind", choices=ATTESTATIONS)
        if cmd == "attest":
            gate.add_argument("evidence", help="project-relative independent acceptance/decision/evidence file")
    adopt = sub.add_parser("adopt")
    adopt.add_argument("id", type=ident)
    adopt.add_argument("reference", help="unique native job or Agent reference; no command is dispatched")
    adopt.add_argument("--gpu", action="append", default=[], type=str.lower)
    finish = sub.add_parser("finish-external")
    finish.add_argument("id", type=ident)
    finish.add_argument("--failed", action="store_true")
    log = sub.add_parser("log")
    log.add_argument("id", type=ident)
    log.add_argument("stream", choices=("stdout", "stderr"), default="stdout", nargs="?")
    sub.add_parser("hash").add_argument("path")
    sub.add_parser("resources").add_argument("--gpu-diagnostics", action="store_true", help="show raw local vendor output; bypass the shared GPU cache")
    return p


def main(argv=None):
    args = cli().parse_args(argv)
    try:
        if args.cmd == "resources":
            trace = [] if args.gpu_diagnostics else None
            result = {"host": host_capacity(), **gpu_public(collect_gpu(trace=trace))}
            if trace is not None:
                result["commands"] = trace
            print(json_text(result))
            return 0
        if args.cmd == "queue":
            if args.queue_cmd in ("priority", "withdraw") and (args.task is not None or args.expected_digest is not None):
                require(args.task is not None and args.expected_digest is not None and args.expected_rank is None,
                        "task controls require --task and --expected-digest without --expected-rank")
                output = change_task_queue(args.job, args.task, args.expected_digest,
                                           priority=args.value if args.queue_cmd == "priority" else None)
            elif args.queue_cmd == "move":
                output = change_queue(args.job, move=args.position, expected=args.expected_rank)
            elif args.queue_cmd == "priority":
                require(-100 <= args.value <= 100, "priority must be -100..100")
                output = change_queue(args.job, priority=args.value, expected=args.expected_rank)
            elif args.queue_cmd == "withdraw":
                output = change_queue(args.job, move="withdraw", expected=args.expected_rank)
            else:
                output = queue_status()
            print(json_text(output))
            return 0
        if args.cmd == "hash":
            print(sha256(project_file(args.project.resolve(strict=True), args.path)))
            return 0
        create = args.cmd in ("submit", "evidence-publish")
        operator_read = args.cmd in ("goal", "behavior") and args.operation == "view"
        if args.cmd in ("goal", "behavior"):
            create = args.cmd == "goal" and args.operation == "create" or args.cmd == "behavior" and args.operation in ("auto", "override", "pause")
            if args.specification is not None:
                operator_data = read_plan(args.specification)
            else:
                raw_operator = sys.stdin.buffer.read(65537) if not sys.stdin.isatty() else b""
                require(len(raw_operator) <= 65536, "project request exceeds 64 KiB")
                operator_data = json.loads(raw_operator or b"{}")
            if operator_read and not (args.project / ".ru-tasks" / "state.sqlite").is_file():
                if args.cmd == "goal":
                    keys(operator_data, "id after revision detail share", "goal view")
                    require(type(operator_data.get("share", False)) is bool, "goal share must be Boolean")
                    require(not operator_data.get("share"), "share requires the current goal revision")
                    empty = {"goals": []}
                else:
                    keys(operator_data, "session question focus brief context", "behavior view")
                    empty = {"scope": {}, "state": {"revision": 0, "setting": "auto"},
                             "effective": {"source": "uninitialized"}, "interventions": [], "detectors": []}
                print(json_text(empty))
                return 0
        collaboration_read = False
        if args.cmd == "collaborate":
            raw = sys.stdin.buffer.read(65537)
            require(len(raw) <= 65536, "project tool command exceeds 64 KiB")
            request = json.loads(raw)
            keys(request, "origin action data", "project tool command")
            action = request["action"]
            data = request.get("data", {})
            collaboration_read = action in ("board", "todo_board", "inbox", "inbox_tip", "mail_wait", "restore", "restore_with_evidence",
                                            "knowledge", "knowledge_search", "knowledge_open", "deliverable", "discovery",
                                            "packet", "offload_ready", "harness_inspect", "goal", "behavior", "behavior_startup")
            if action in ("join", "todo_create"):
                _, _, _, _, _, lead, _ = validate_origin(request["origin"])
                if action == "join":
                    keys(data, "", "join")
                    create = lead
                else:
                    native_request, native_plan, initial, phases, source, expected = todo_create_args(data)
                    create = lead and native_plan is None
        with Store(args.project, create=create, read_only=args.cmd == "todo" or collaboration_read or operator_read) as store:
            if args.cmd in ("goal", "behavior"):
                with (read_snapshot(store) if operator_read else store.tx()):
                    if args.cmd == "goal":
                        from research_goals import Goals

                        goals = Goals(store)
                        output = goals.view(operator_data) if operator_read else goals.change("operator", True, f"goal_{args.operation}", operator_data)
                    else:
                        from research_behavior import Behavior

                        if create:
                            Project(store, setup=True)
                        behavior = Behavior(store)
                        if operator_read:
                            output = behavior.view(operator_data)
                        elif args.operation == "observe":
                            output = behavior.observe(operator_data)
                        else:
                            output = behavior.change("operator", True, args.operation, operator_data)
                print(json_text(output))
                return 0
            if args.cmd == "todo":
                with read_snapshot(store):
                    snapshot = view(store, complete_members=True)
                print(json_text(snapshot))
                return 0
            if args.cmd == "run":
                require(0 <= args.wait <= 86400, "wait must be 0..86400 seconds")
                require(args.advance is None or (len(args.advance) <= 8192 and not args.until and not args.queued and args.wait == 0),
                        "select one bounded step without --until or a resource wait")
                advance = json.loads(args.advance) if args.advance is not None else None
                require(args.advance is None or isinstance(advance, dict), "expected an adaptive step request object")
                require(not args.queued or bool(args.until) and args.wait == 0,
                        "--queued requires explicit target IDs and cannot be combined with --wait")
                rows = store.tasks()
                priority = args.priority if args.priority is not None else max((rows[n]["spec"]["priority"] for n in args.until if n in rows), default=0)
                require(-100 <= priority <= 100, "priority must be -100..100")
                scheduler = Scheduler(store, None, args.policy, None if args.queued else args.wait, args.until,
                                      advance=advance, strict_gpu=args.strict_gpu)
                if advance is not None:
                    with read_snapshot(store):
                        scheduler.selection = select_step(store, advance)
                    if scheduler.selection["state"] != "selected":
                        print(json_text(scheduler.run()))
                        return 0
                    scheduler.targets = [scheduler.selection["task"]]
                scope = {name for name in scheduler.priority_scope(rows) if rows[name]["spec"]["argv"] is not None and rows[name]["state"] not in FINISHED}
                owner = clean_label(os.environ.get("OMP_RU_WAVE_OWNER")) or None
                with Workstation.join(store, scheduler.targets, scope, priority, scheduler.native, owner, atomic) as station, ExitStack() as handlers:
                    scheduler.station = station
                    def stop(_number, _frame):
                        scheduler.stop.set()
                        scheduler.wake.set()
                    for name in ("SIGINT", "SIGTERM", "SIGBREAK"):
                        if hasattr(signal, name):
                            sig = getattr(signal, name)
                            handlers.callback(signal.signal, sig, signal.signal(sig, stop))
                    output = scheduler.run()
                    if scheduler.harness_wave is not None:
                        settle_wave(store, *scheduler.harness_wave)
                    output["workstation_job"] = station.ticket
                print(json_text(output))
                return int(output["state"] != "quiescent" or any(s != "succeeded" for s in output["states"].values())
                           or any(s in FINISHED and s != "succeeded" for s in output["targets"].values()))
            if args.cmd.startswith("knowledge-"):
                knowledge = Knowledge(store)
                if args.cmd == "knowledge-enroll":
                    with store.tx():
                        Project(store, setup=True)
                    output = knowledge.enroll(args.id, initialize=args.initialize)
                elif args.cmd == "knowledge-withdraw":
                    output = knowledge.withdraw(args.id, args.version, args.reason)
                    store.signal_network()
                else:
                    declaration = read_plan(args.specification)
                    if args.cmd in ("knowledge-link", "knowledge-bind"):
                        with store.tx():
                            require(Project(store).ready, "enroll this project before binding shared evidence")
                            output = (knowledge.link if args.cmd == "knowledge-link" else knowledge.bind_task)(declaration)
                        publish(store)
                    else:
                        operation = {"knowledge-publish": knowledge.publish, "knowledge-search": knowledge.search,
                                     "knowledge-open": knowledge.open}[args.cmd]
                        output = operation(declaration)
                        if args.cmd == "knowledge-publish":
                            store.signal_network()
                print(json_text(output))
                return 0
            if args.cmd == "collaborate":
                if action == "goal":
                    from research_goals import read_goal

                    print(json_text(read_goal(store, request["origin"], data)))
                    return 0
                if action == "behavior_startup":
                    from research_behavior import Behavior

                    print(json_text(Behavior(store).startup(data, request["origin"])))
                    return 0
                if action in ("knowledge_search", "knowledge_open"):
                    validate_origin(request["origin"])
                    knowledge = Knowledge(store)
                    operation = knowledge.search if action == "knowledge_search" else knowledge.open
                    print(json_text(operation(data)))
                    return 0
                with (read_snapshot(store) if collaboration_read else store.tx()):
                    project = Project(store, setup=action == "join" or action == "todo_create" and lead)
                    require(project.ready, "join the project first")
                    actor, main_agent = project.participant(request["origin"], join=action in ("join", "todo_create"))
                    if action == "todo_create":
                        result = project.todo_create(actor, native_request, native_plan, initial, phases, source, expected)
                    elif action == "todo_board":
                        keys(data, "", "todo board")
                        result = project.todo_board(actor, view(store, complete_members=True))
                    elif action in ("goal_create", "goal_patch", "goal_focus", "goal_link", "goal_complete",
                                    "goal_candidate", "goal_note", "goal_score"):
                        from research_goals import Goals

                        result = Goals(store).change(actor, False, action, data)
                    elif action in ("behavior", "behavior_observe", "behavior_respond"):
                        from research_behavior import Behavior

                        origin = request["origin"]
                        behavior = Behavior(store)
                        if action == "behavior":
                            result = behavior.view(data, origin=origin)
                        elif action == "behavior_observe":
                            result = behavior.observe(data, origin=origin)
                        else:
                            require(isinstance(data, dict) and data.get("action") in ("reject", "dismiss"),
                                    "respond with reject or dismiss; policy changes require the operator")
                            result = behavior.change(actor, False, data["action"], {k: v for k, v in data.items() if k != "action"}, origin=origin)
                    else:
                        result = project.execute(actor, main_agent, action, data, origin=request["origin"])
                if not collaboration_read and (not action.startswith(("goal_", "behavior_")) or
                                               action == "goal_link" and "assignment" in result):
                    degraded = store.event_signal_failed
                    try:
                        publish(store)
                    except OSError:
                        degraded = True  # The committed mutation survives an unavailable dashboard projection.
                    if degraded:
                        result = {**result, "notification": "degraded"}
                print(json_text(result))
                return 0
            if args.cmd == "harness-inspect":
                with read_snapshot(store):
                    require(Project(store).ready, "no development episodes are registered")
                    result = Trials(store).inspect(args.episode)
                print(json_text(result))
                return 0
            if args.cmd == "blind-run":
                result = blind.execute(store, args.pair, authorization=args.authorize_pixel, loopback=args.loopback)
                publish(store)
                print(json_text(result))
                return int(result["state"] != "sealed")
            if args.cmd == "blind-status":
                with read_snapshot(store):
                    result = blind.inspect(store, args.pair)
                print(json_text(result))
                return 0
            if args.cmd == "science-status":
                with read_snapshot(store):
                    require(Project(store).ready, "project discovery has not been initialized")
                    result = Discovery(store).status(read_plan(args.specification))
                print(json_text(result))
                return 0
            if args.cmd == "log":
                path = store.base / "runs" / args.id / (args.stream + ".log")
                require(path.is_file() and path.resolve() == path, "requested local log is unavailable")
                with path.open("rb") as handle:
                    size = handle.seek(0, 2)
                    handle.seek(max(0, size - 16 * 1024))
                    raw = handle.read(16 * 1024).decode("utf-8", errors="replace")
                print("".join(c if c.isprintable() or c in "\r\n\t" else "?" for c in raw), end="")
                return 0
            if args.cmd in ("status", "inspect"):
                with read_snapshot(store):
                    snapshot = view(store, include_harness=args.cmd == "status")
                if (snapshot["scheduler"] or {}).get("state") == "running":
                    try:
                        with (store.base / "view.json").open("rb") as f:
                            cached = json.loads(f.read(4 * 1024**2 + 1))
                        if cached["schema"] == SCHEMA and wall() - cached["at"] < 4:
                            live = {r["id"]: r for r in cached["tasks"] if r["state"] == "running"}
                            for row in snapshot["tasks"]:
                                sample = live.get(row["id"])
                                if row["state"] == "running" and sample and sample["started"] == row["started"]:
                                    row.update(usage=sample["usage"], telemetry=sample["telemetry"])
                            snapshot["observation"] = cached["observation"]
                    except (OSError, ValueError, KeyError, TypeError):
                        pass  # The ledger is still authoritative; live telemetry is optional.
                if any(r["state"] == "running" for r in snapshot["tasks"]):
                    try:
                        live = {r["id"]: r for wave in queue_status(str(store.project))["waves"]
                                if wave["state"] == "running" and abs(wall() - wave["at"]) < 4
                                for r in wave["data"]["tasks"] if r["state"] == "running"}
                        for row in snapshot["tasks"]:
                            if row["state"] == "running" and (sample := live.get(row["id"])) and sample["started"] == row["started"]:
                                row.update(usage=sample["usage"], telemetry=sample["telemetry"])
                    except (OSError, ValueError, sqlite3.Error):
                        pass  # Queue telemetry is supplemental to the project ledger.
                output = snapshot if args.cmd == "status" else next((r for r in snapshot["tasks"] if r["id"] == args.id), None)
                require(output is not None, "unknown task ID")
            elif args.cmd == "audit":
                require(1 <= args.last <= 5000, "audit length must be 1..5000")
                with read_snapshot(store):
                    events = []
                    for row in store.db.execute("SELECT * FROM events ORDER BY seq DESC LIMIT ?", (args.last,)):
                        data = json.loads(row["data"])
                        if row["name"] == "harness_transfer_staged" and "knowledge" in data:
                            data["knowledge"] = public_pin(data["knowledge"])
                        events.append({**dict(row), "data": data})
                    rows = store.tasks()
                    output = {"schema": SCHEMA, "events": list(reversed(events)),
                              "profiles": measured_profiles(rows), "last_run": store.setting("last_run"),
                              "harness": harness_status(store, rows, store.gates())}
            else:
                if args.cmd == "submit":
                    output = {"registered": store.submit(read_plan(args.plan))}
                elif args.cmd in ("approve", "unapprove"):
                    store.approve(args.ids, approved=args.cmd == "approve")
                    output = {args.cmd: args.ids}
                elif args.cmd in ("evidence-publish", "evidence-withdraw"):
                    with store.tx():
                        evidence = Project(store, setup=True).evidence
                        if args.cmd == "evidence-publish":
                            output = evidence.publish(read_plan(args.publication))
                        else:
                            output = evidence.withdraw(args.id, args.version, args.reason)
                elif args.cmd in ("harness-enroll", "harness-stage", "harness-transfer"):
                    declaration = read_plan(args.specification)
                    with store.tx():
                        project = Project(store, setup=args.cmd == "harness-enroll")
                        require(project.ready, "no development episode is registered")
                        trials = Trials(store)
                        operation = {"harness-enroll": trials.admit, "harness-stage": trials.stage, "harness-transfer": trials.transfer}
                        output = operation[args.cmd](declaration)
                elif args.cmd == "blind-enroll":
                    with store.tx():
                        Project(store, setup=True)
                        output = blind.enroll(store, read_plan(args.specification))
                elif args.cmd == "blind-reveal":
                    with store.tx():
                        output = blind.inspect(store, args.pair, reveal=True)
                elif args.cmd in ("science-question", "science-experiment"):
                    with store.tx():
                        project = Project(store, setup=args.cmd == "science-question")
                        require(project.ready, "register the question first")
                        discovery = Discovery(store)
                        specification = read_plan(args.specification)
                        if args.cmd == "science-question":
                            output = discovery.question(specification)
                        else:
                            output = discovery.experiment(specification, allow_custodian=True)
                elif args.cmd in ("attest", "revoke"):
                    attest(store, args.id, args.kind, getattr(args, "evidence", None))
                    output = {"id": args.id, "gate": args.kind, "event": args.cmd}
                elif args.cmd == "recover":
                    with host_authority() as marker:
                        output = {"interrupted_without_replay": recover(store, marker)}
                elif args.cmd == "adopt":
                    with host_authority() as marker:
                        require(not marker.exists(), "reconcile the outstanding workstation owner first")
                        phase = external(store, args.id, reference=args.reference, devices=args.gpu)
                    output = {"id": args.id, "state": phase}
                else:
                    phase = external(store, args.id, failed=args.failed)
                    external_reservation(store, args.id)
                    output = {"id": args.id, "state": phase}
                publish(store)
            print(json_text(output))
        return 0
    except DefineRejected as error:
        # Store.tx() has rolled back before a declaration rejection reaches the bridge.
        print(f"Research Ultra: define rejected: {error}", file=sys.stderr)
    except TaskError as error:
        print(f"Research Ultra: {error}", file=sys.stderr)
    except (OSError, ValueError, KeyError, TypeError, sqlite3.Error, RecursionError) as error:
        detail = getattr(error, "sqlite_errorname", None)
        failure = f"{type(error).__name__} ({detail})" if detail else type(error).__name__
        print(f"Research Ultra: {failure}; local operation failed (no automatic replay)", file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
