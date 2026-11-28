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
from gpu_telemetry import MAX_AGE_S, admission_devices, age as gpu_age, collect_gpu, public as gpu_public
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
                           safe_env, wall)
from task_schedule import Supply, measured_profiles, order, paths

RUN_TICK = .6
DEVICE_TTL = 2.0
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


def recover(store, marker):
    require(marker.is_file(), "there is no outstanding workstation owner")
    owner = json.loads(marker.read_bytes())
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

    def own_pid(self, pid):
        with self.lock:
            return self.child is not None and self.child.own_pid(pid)

    def work(self):
        spec = self.spec
        result = {"exit_code": None, "artifacts": {}, "receipt": None, "bindings": {}, "overlap": self.overlap}
        child, events, source, drained = None, None, None, True
        code, state, reason = None, "launch_failed", None
        entered, cpu_previous = time.monotonic(), None
        folder = self.base / "runs" / self.name
        operation = "opening the task ledger"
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
                                source == "stdout")
                env = safe_env()
                gpu = self.allocation["gpus"]
                env.update(CUDA_VISIBLE_DEVICES=",".join("GPU-" + g[4:] for g in gpu), RU_TASK_ID=self.name,
                           RU_TASK_EVENTS=str(folder / "events.jsonl"), PYTHONIOENCODING="utf-8")
                frame = None
                if self.gpu_gate is not None:
                    frame, allowed = self.gpu_gate()
                    if not allowed:
                        return "gpu_deferred", "GPU admission evidence changed before launch", {"gpu_frame": frame}
                operation = "claiming final authorization"
                with store.tx():
                    current = store.tasks()
                    fresh, changed = bindings(store, self.row, current, store.gates())
                    if not current[self.name]["approved"]:
                        return "interrupted", "approval withdrawn before dispatch", result
                    if changed or fresh != recorded:
                        return "invalid_evidence", changed or "dependency version changed during admission", result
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
                    folder.mkdir(exist_ok=False)
                    result["bindings"] = recorded
                    operation = "starting the owned process"
                    with (folder / "stdout.log").open("xb") as out, (folder / "stderr.log").open("xb") as err:
                        child = Child(spec["argv"], project_file(self.project, spec["cwd"]), env, out, err)
                    self.started = wall()
                    self.spawn_mono = time.monotonic()
                    store.db.execute("UPDATE tasks SET started=? WHERE id=?", (self.started, self.name))
                    store.event(self.name, "spawned", {**self.allocation, **({"gpu_sample": frame["id"]} if frame is not None else {})})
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
            if not reason:
                with Store(self.project) as store:
                    bound, error = bindings(store, self.row, store.tasks(), store.gates(), verify=True)
                reason = error or ("dependency version changed during execution" if bound != result["bindings"] else None)
            if reason:
                state = "invalid_evidence"
        elif spec["checkpoint"] and self.started is not None and not input_error(self.project, spec):
            materialize(self.project, spec, result, partial=True)
        return state, reason, result


def view(store, *, host=None, gpu_frame=None, attempts=None, chain=None, now=None, include_harness=False, complete_members=False):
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
        live = attempts[name].snapshot() if attempts and name in attempts else {}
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
                         "usage": live.get("usage") or result.get("usage"), "telemetry": live.get("telemetry") or result.get("telemetry"),
                         **extra})
    observation = store.setting("observation") or {}
    if host is not None:
        observation = {"at": now, "host": host, **gpu_public(gpu_frame), "critical_path": chain}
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


def publish(store, **opts):
    # Project-local cache; the ledger remains authoritative after an interrupted publication.
    with store.tx():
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
    def __init__(self, store, marker, policy, wait, targets, *, advance=None):
        self.store, self.marker, self.policy, self.wait, self.targets = store, marker, policy, wait, targets
        self.advance = advance
        self.selection = None
        self.caps = store.setting("capacity")
        require(self.caps is not None, "register a plan before running it")
        self.host = host_capacity()
        self.gpu_frame, self.gpu_at = None, 0.
        self.active, self.leases = {}, {}
        self.stop = threading.Event()
        self.wake = threading.Event()
        self.armed = False
        self.advance_deferred = False
        self.harness_wave = None
        self.audit = {"passes": 0, "admission_s": 0., "view_s": 0., "admitted": 0}
        self.settled = {}
        self.reasons = {}

    def owner_pid(self, uuid, pid):
        return any(uuid in a.allocation["gpus"] and a.own_pid(pid) for a, _ in self.active.values())

    def gpu_gate(self, spec, allocated, prior):
        # Freeze the other reservations; a worker only reads the corresponding owned process handles.
        attempts = tuple(a for a, _ in self.active.values() if a.allocation["gpus"].keys() & allocated.keys())
        reservations = tuple(prior)

        def owns(uuid, pid):
            return any(uuid in a.allocation["gpus"] and a.own_pid(pid) for a in attempts)

        def check():
            frame = collect_gpu(fresh=True)
            devices = admission_devices(frame)
            measured = {uuid for uuid in allocated if all(a.spawn_mono is not None and a.spawn_mono < frame["started_mono"]
                        for a in attempts if uuid in a.allocation["gpus"])}
            eligible = dict(Supply(self.caps, self.host, devices, reservations, owns, measured).options(spec))
            return frame, all(eligible.get(uuid) == amount for uuid, amount in allocated.items())

        return check

    def claim(self, row, allocation, pool, prior):
        store, name = self.store, row["id"]
        leases = {}
        try:
            for uuid, device in allocation["gpus"].items():
                if uuid in self.leases:
                    continue
                lease = gpu_lease(device["index"])
                lease.__enter__()
                leases[uuid] = lease
        except (OSError, ValueError, sqlite3.Error):
            for lease in leases.values():
                lease.__exit__(None, None, None)
            return "GPU is leased by another trusted runner"
        try:
            if not self.armed:
                atomic(self.marker, {"project": str(store.project), "pid": os.getpid(), "at": wall()}, durable=True)
                self.armed = True
            with store.tx():
                agent_slots = allocation["resources"].get("agent", 0)
                if agent_slots and store.agent_slots_in_use() + agent_slots > self.caps["limits"]["agent"]:
                    return "project Agent slots were reserved before dispatch"
                if store.shared_tasks and store.db.execute("SELECT 1 FROM ru_skb_tasks WHERE task=?", (name,)).fetchone():
                    _, stale = bindings(store, row, store.tasks(), store.gates(), verify=True)
                    if stale:
                        return stale
                discovery = Discovery(store)
                if discovery.ready():
                    science, reason = discovery.admission(row)
                    if reason:
                        return reason
                    if science:
                        allocation["science_protocol"] = science
                if self.selection is not None:
                    allocation["research_step"] = self.selection
                changed = store.db.execute("UPDATE tasks SET state='running',ready=?,reason=NULL,allocation=? WHERE id=? AND state='queued' AND approved=1",
                                           (row["ready"], json_text(allocation), name)).rowcount
                if changed != 1:
                    return "approval or queue state changed"
                store.event(name, "admitted", {"policy": self.policy, "allocation": allocation,
                                               "wait_s": round(wall() - row["ready"], 4),
                                               "native_job": clean_label(os.environ.get("OMP_RU_NATIVE_JOB")) or None})
                if self.selection is not None:
                    kind = self.advance["kind"]
                    store.event(name, f"{kind}_step_selected", self.selection)
            self.leases.update(leases)
            leases.clear()
            for ongoing, _ in self.active.values():
                ongoing.overlap = True
            gate = self.gpu_gate(row["spec"], allocation["gpus"], prior) if allocation["gpus"] else None
            attempt = Attempt(store, row, allocation, any(item["gpus"] or "cpu" in item["resources"] for item in prior),
                              self.stop, gate, advance=self.advance)
            future = pool.submit(attempt.work)
            future.add_done_callback(lambda _: self.wake.set())
            self.active[name] = attempt, future
            self.audit["admitted"] += 1
        finally:
            for lease in leases.values():
                lease.__exit__(None, None, None)
        return None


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
            if state in ("gpu_deferred", "research_step_deferred"):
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
                    continue
                frame = result["gpu_frame"]
                if self.gpu_frame is None or frame["started_mono"] >= self.gpu_frame["started_mono"]:
                    self.gpu_frame = frame
                self.gpu_at = time.monotonic()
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
            self.active.pop(name)
            if state == "uncertain":
                self.stop.set()
        in_use = {uuid for a, _ in self.active.values() for uuid in a.allocation["gpus"]}
        for uuid in self.leases.keys() - in_use:
            self.leases.pop(uuid).__exit__(None, None, None)

    def priority_scope(self, rows):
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

    def admit(self, rows, pool):
        tick = time.monotonic()
        store = self.store
        selected, gates = self.priority_scope(rows), store.gates()
        profiles = measured_profiles(rows)
        scores, chains, known = paths(rows, profiles)
        now = wall()
        discovery = Discovery(store)
        has_science = discovery.ready()
        ready, reasons = [], {}
        for name, row in rows.items():
            if row["state"] != "queued":
                continue
            spec = row["spec"]
            if spec["kind"] == COLLAB_KIND:
                continue
            _, dependency = bindings(store, row, rows, gates)
            science_blocker = discovery.admission(row)[1] if has_science else None
            reason = ("awaiting task approval" if not row["approved"] else dependency or science_blocker or
                      ("awaiting native/external handoff" if spec["argv"] is None else None) or
                      ("outside selected native wake wave" if name not in selected else None))
            if reason:
                reasons[name] = (None, reason)
                continue
            ready.append({**row, "ready": row["ready"] or now})
        ready.sort(key=lambda row: order(row, now, scores, chains, policy=self.policy))
        active = [r["allocation"] for r in rows.values() if r["state"] in ("running", "external", "claimed") and r["allocation"]]
        gpus = admission_devices(self.gpu_frame, monotonic=tick)
        measured = {uuid for uuid, device in gpus.items() if all(a.spawn_mono is not None and a.spawn_mono < device["sample_started"]
                    for a, _ in self.active.values() if uuid in a.allocation["gpus"])}
        supply = Supply(self.caps, self.host, gpus, active, self.owner_pid, measured)
        protect = None
        started = 0
        for row in ready:
            spec, name = row["spec"], row["id"]
            if self.stop.is_set() or (self.policy == "serial" and (self.active or started)):
                reasons[name] = (row["ready"], "serial policy" if not self.stop.is_set() else "supervisor stopping")
                continue
            allocation, reason, internal = supply.choose(spec, protect=protect)
            if allocation:
                reason = self.claim(row, allocation, pool, active)
                if reason is None:
                    supply.add(allocation)
                    active.append(allocation)
                    started += 1
                    continue
            reasons[name] = (row["ready"], reason)
            # The same transaction preserves queue age for work that did not start.
            if self.policy == "critical" and internal and protect is None:
                resource, gpus = supply.protected(spec)
                protect = (resource, gpus, name)
        with store.tx():
            for name, (ready_at, reason) in reasons.items():
                if rows[name]["reason"] != reason or rows[name]["ready"] != ready_at:
                    store.db.execute("UPDATE tasks SET ready=?,reason=? WHERE id=? AND state='queued'", (ready_at, reason, name))
                    if rows[name]["reason"] != reason:
                        store.event(name, "blocked", {"reason": reason})
        candidates = [name for name in scores if name in selected]
        longest = max(candidates, key=lambda n: (scores[n], len(chains[n]), n), default=None)
        chain = {"tasks": chains[longest], "estimated_s": scores[longest] if known[longest] else None,
                 "protected": protect[2] if protect else None} if longest else None
        self.audit["passes"] += 1
        self.audit["admission_s"] += time.monotonic() - tick
        return chain

    def run(self):
        store = self.store
        require(not self.marker.exists(), "previous owner unconfirmed; verify its processes, then recover the recorded project")
        initial = store.tasks()
        require(not any(r["state"] in ("running", "uncertain") for r in initial.values()), "project needs process reconciliation")
        if self.advance is not None:
            with read_snapshot(store):
                self.selection = select_step(store, self.advance)
            self.audit["research_step"] = self.selection
            if self.selection["state"] != "selected":
                return {"state": "quiescent", "counts": dict(Counter(row["state"] for row in initial.values())),
                        "targets": {}, "states": {}, **self.audit}
            self.targets = [self.selection["task"]]
        runs = store.base / "runs"
        require(runs.resolve() == runs, "attempt directory is redirected")
        runs.mkdir(exist_ok=True)
        review_scope = self.priority_scope(initial) if self.targets else None
        begun = time.monotonic()
        native = clean_label(os.environ.get("OMP_RU_NATIVE_JOB")) or None
        with store.tx():
            store.set("supervisor", {"state": "running", "at": wall(), "policy": self.policy, "native_job": native})
            store.event(None, "supervisor_started", {"policy": self.policy, "targets": self.targets, "native_job": native})
            start_seq = store.db.execute("SELECT max(seq) FROM events").fetchone()[0]
        cpu = min(self.caps["limits"]["cpu"], self.host["cpu"], 512)
        quiet_since = time.monotonic()
        chain = None
        gpu_future = None
        try:
            with ThreadPoolExecutor(max_workers=cpu + 1, thread_name_prefix="ru-owned") as pool:
                try:
                    while True:
                        self.wake.clear()
                        self.collect()
                        rows = store.tasks()
                        selected = self.priority_scope(rows)
                        probe = any(r["spec"]["gpu"] and (r["state"] == "running" or r["state"] == "queued" and r["approved"]
                                    and r["id"] in selected and r["spec"]["argv"] is not None) for r in rows.values())
                        now = time.monotonic()
                        if gpu_future and gpu_future.done():
                            sampled = gpu_future.result()
                            if self.gpu_frame is None or sampled["started_mono"] >= self.gpu_frame["started_mono"]:
                                self.gpu_frame = sampled
                            self.gpu_at, gpu_future = now, None
                        initial_gpu = probe and self.gpu_at == 0
                        if probe and gpu_future is None and now - self.gpu_at >= DEVICE_TTL and not self.stop.is_set():
                            gpu_future = pool.submit(collect_gpu)
                            gpu_future.add_done_callback(lambda _: self.wake.set())
                        self.host = host_capacity()
                        if not self.stop.is_set() and not self.advance_deferred:
                            chain = self.admit(rows, pool)
                        tick = time.monotonic()
                        publish(store, host=self.host, gpu_frame=self.gpu_frame, attempts={k: a for k, (a, _) in self.active.items()}, chain=chain, now=wall())
                        self.audit["view_s"] += time.monotonic() - tick
                        if self.active:
                            quiet_since = time.monotonic()
                        elif (self.advance_deferred or self.stop.is_set() or not initial_gpu and
                              (self.targets and all(rows[n]["state"] in FINISHED for n in self.targets) or time.monotonic() - quiet_since >= self.wait)):
                            break
                        self.wake.wait(RUN_TICK)
                except BaseException:
                    self.stop.set()
                    raise
        finally:
            self.collect()
            uncertain = "uncertain" in self.settled.values()
            status = "fenced" if uncertain else "interrupted" if self.stop.is_set() else "quiescent"
            self.audit.update({"wall_s": time.monotonic() - begun, "states": self.settled, "reasons": self.reasons})
            with store.tx():
                store.set("supervisor", {"state": status, "at": wall(), "policy": self.policy, "native_job": native})
                store.set("last_run", self.audit)
                store.set("observation", {"at": wall(), "host": self.host, **gpu_public(self.gpu_frame), "critical_path": chain})
                store.event(None, "supervisor_stopped", {"state": status, "native_job": native, **self.audit})
                stop_seq = store.db.execute("SELECT max(seq) FROM events").fetchone()[0]
            if self.armed and not uncertain:
                self.marker.unlink()
            for lease in self.leases.values():
                lease.__exit__(None, None, None)
            snapshot = publish(store)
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
            science, reason = discovery.admission(row)
            require(not reason, reason)
            if science:
                allocation["science_protocol"] = science
        store.db.execute("UPDATE tasks SET state='external',ref=?,started=?,allocation=?,result=?,reason=? WHERE id=?",
                         (reference, wall(), json_text(allocation), json_text({"bindings": bound}), "observed only; never launched here", name))
        store.event(name, "external_adopted", {"reference": reference, "allocation": allocation})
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
    run.add_argument("--wait", type=float, default=0., help="maximum idle seconds awaiting resource/gate changes")
    run.add_argument("--until", type=ident, action="append", default=[], help="only run this task and ancestors; native completion is the wake signal")
    run.add_argument("--advance", help="JSON request selecting one approved local Harness or scientific experiment")
    sub.add_parser("status")
    sub.add_parser("todo", help="read the current project ledger and full participant roster")
    sub.add_parser("collaborate", help="invoke the normal project tool bridge over stdin")
    sub.add_parser("knowledge-enroll").add_argument("id", type=ident)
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
        if args.cmd == "hash":
            print(sha256(project_file(args.project.resolve(strict=True), args.path)))
            return 0
        create = args.cmd in ("submit", "evidence-publish")
        collaboration_read = False
        if args.cmd == "collaborate":
            raw = sys.stdin.buffer.read(65537)
            require(len(raw) <= 65536, "project tool command exceeds 64 KiB")
            request = json.loads(raw)
            keys(request, "origin action data", "project tool command")
            action = request["action"]
            data = request.get("data", {})
            collaboration_read = action in ("board", "inbox", "inbox_tip", "mail_wait", "restore", "restore_with_evidence",
                                            "knowledge", "knowledge_search", "knowledge_open", "deliverable", "discovery",
                                            "packet", "offload_ready", "harness_inspect")
            if action in ("join", "todo_create"):
                _, _, _, _, _, lead, _ = validate_origin(request["origin"])
                if action == "join":
                    keys(data, "", "join")
                    create = lead
                else:
                    native_request, native_plan, initial, phases = todo_create_args(data)
                    create = lead and native_plan is None
        with Store(args.project, create=create, read_only=args.cmd == "todo" or collaboration_read) as store:
            if args.cmd == "todo":
                with read_snapshot(store):
                    snapshot = view(store, complete_members=True)
                print(json_text(snapshot))
                return 0
            if args.cmd == "run":
                require(0 <= args.wait <= 86400, "wait must be 0..86400 seconds")
                require(args.advance is None or (len(args.advance) <= 8192 and not args.until and args.wait == 0),
                        "select one bounded step without --until or a resource wait")
                advance = json.loads(args.advance) if args.advance is not None else None
                require(args.advance is None or isinstance(advance, dict), "expected an adaptive step request object")
                with host_authority() as marker:
                    scheduler = Scheduler(store, marker, args.policy, args.wait, args.until, advance=advance)
                    with ExitStack() as handlers:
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
                print(json_text(output))
                return int(output["state"] != "quiescent" or any(s != "succeeded" for s in output["states"].values())
                           or any(s in FINISHED and s != "succeeded" for s in output["targets"].values()))
            if args.cmd.startswith("knowledge-"):
                knowledge = Knowledge(store)
                if args.cmd == "knowledge-enroll":
                    with store.tx():
                        Project(store, setup=True)
                    output = knowledge.enroll(args.id)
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
                        result = project.todo_create(actor, native_request, native_plan, initial, phases)
                    else:
                        result = project.execute(actor, main_agent, action, data)
                if not collaboration_read:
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
        print(f"Research Ultra: {type(error).__name__}; local operation failed (no automatic replay)", file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
