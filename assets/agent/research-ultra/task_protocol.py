"""Immutable task declarations, typed evidence gates, and the project ledger."""

import hashlib
import json
import os
import re
import shutil
import sqlite3
import sys
import tempfile
import time
from contextlib import contextmanager, nullcontext, suppress
from graphlib import CycleError, TopologicalSorter
from pathlib import Path, PurePosixPath

from gpu_telemetry import GPU_ID
from run import RUNTIME_ENV, RUN_ID, RunError, local_file, sha256, verify_receipt

SCHEMA = 1
STATE_DIR = ".ru-tasks"
EVENT_SIGNAL = "events.signal"
KEY = re.compile(r"[A-Za-z][A-Za-z0-9_.-]{0,39}\Z")
DIGEST = re.compile(r"[a-f0-9]{64}\Z")
ATTESTATIONS = ("acceptance", "decision", "evidence", "authorization")
DEP_KINDS = ("execution", "artifact", "receipt", *ATTESTATIONS)
COLLAB_KIND = "research-agent"
COLLAB_SCOPE = "collaboration_v1"
COLLAB_PATH = "collaboration_path_v1"
KNOWLEDGE_ENV = "OMP_RU_KNOWLEDGE_DB"
NETWORK_ENV = "OMP_RU_NETWORK_DB"
SECRET = re.compile(r"(^|_)(TOKEN|SECRET|PASSWORD|API_KEY|CREDENTIAL)(_|$)", re.I)


class TaskError(ValueError):
    pass


def sqlite_busy(error):
    return isinstance(error, sqlite3.OperationalError) and (getattr(error, "sqlite_errorcode", 0) & 0xff) in (
        sqlite3.SQLITE_BUSY, sqlite3.SQLITE_LOCKED)


def retry_sqlite_busy(phase, operation, /, *args, can_retry=None, **kwargs):
    """Wait for a lock only at a repeatable database operation."""
    warned = False
    while True:
        try:
            return operation(*args, **kwargs)
        except sqlite3.OperationalError as error:
            if not sqlite_busy(error) or (can_retry is not None and not can_retry()):
                raise
            if not warned:
                print(f"Research Ultra: waiting for {phase} ({error.sqlite_errorname}).", file=sys.stderr, flush=True)
                warned = True
            time.sleep(.2)


def wall():
    return time.time()


def json_text(value):
    return json.dumps(value, sort_keys=True, ensure_ascii=True, separators=(",", ":"), allow_nan=False)


def fingerprint(value):
    return hashlib.sha256(json_text(value).encode("ascii")).hexdigest()


def checkout_digest(path):
    return fingerprint(os.path.normcase(str(path)))


def require(condition, message):
    if not condition:
        raise TaskError(message)


def ident(value):
    require(isinstance(value, str) and RUN_ID.fullmatch(value), "expected a task ID (1–72 ASCII letters, digits, _ or -)")
    return value.lower()


def clean_label(value, limit=80):
    if not isinstance(value, str):
        return ""
    return "".join(c for c in value[:limit] if c.isprintable()).strip()


def bounded_int(value, low, high, name):
    require(type(value) is int and low <= value <= high, f"{name} must be an integer in {low}..{high}")
    return value


def keys(obj, allowed, name):
    require(isinstance(obj, dict) and not obj.keys() - set(allowed.split()), f"unknown field or invalid object: {name}")


def relative(value, *, root=False):
    if root and value == ".":
        return value
    require(isinstance(value, str) and len(value) <= 240 and not any(c in value for c in '\\:*?"<>|'),
            "use a portable project-relative path")
    rel = PurePosixPath(value)
    require(rel.parts and not rel.is_absolute() and rel.as_posix() == value and all(
        p.casefold() not in {"..", ".git", STATE_DIR} and p[-1] not in " ." and clean_label(p, 240) == p
        and p.split(".")[0].casefold() not in {"con", "prn", "aux", "nul", *(f"com{i}" for i in range(1, 10)),
                                                          *(f"lpt{i}" for i in range(1, 10))}
        for p in rel.parts), "use a canonical project path outside .git and task state")
    return value


def project_file(project, name):
    if name == ".":
        return project
    return local_file(project, relative(name))[1]


def resources(obj, name):
    require(isinstance(obj, dict) and len(obj) <= 32, f"{name} must map up to 32 resource names to integer quantities")
    for key, value in obj.items():
        require(KEY.fullmatch(key), f"invalid resource name in {name}")
        bounded_int(value, 1, 2**31 - 1, name)
    return dict(obj)


def manifest(raw):
    keys(raw, "schema limits gpus tasks", "plan")
    require(type(raw.get("schema")) is int and raw["schema"] == SCHEMA, "expected plan schema 1")
    limits = resources(raw.get("limits"), "limits")
    require("cpu" in limits and "ram_mib" in limits, "declare cpu and ram_mib capacity")
    gpus = raw.get("gpus", {})
    require(isinstance(gpus, dict) and len(gpus) <= 32, "invalid GPU pool")
    normalized = {}
    for uuid, gpu in gpus.items():
        require(GPU_ID.fullmatch(uuid), "GPU pool requires physical NVIDIA GPU UUIDs")
        keys(gpu, "vram_mib slots", "GPU capacity")
        normalized[uuid.lower()] = {
            "vram_mib": bounded_int(gpu.get("vram_mib"), 1, 2**31 - 1, "GPU VRAM cap"),
            "slots": bounded_int(gpu.get("slots", 1), 1, 64, "GPU compute slots"),
        }
    require(len(normalized) == len(gpus), "duplicate GPU UUID")
    spec = raw.get("tasks")
    require(isinstance(spec, list) and spec, "expected a non-empty tasks list")
    return {"limits": limits, "gpus": normalized}, spec


def normalize(raw, caps):
    keys(raw, "id title kind argv cwd timeout resources gpu deps parent inputs artifacts receipt checkpoint profile expected priority telemetry", "task")
    task_id = ident(raw.get("id"))
    title = raw.get("title", task_id)
    kind = raw.get("kind", "command" if "argv" in raw else "external")
    require(clean_label(title) == title and bool(title) and isinstance(kind, str) and KEY.fullmatch(kind),
            "invalid task title or kind")
    argv = raw.get("argv")
    if "argv" in raw:
        require(isinstance(argv, list) and 0 < len(argv) <= 128 and all(isinstance(s, str) and "\0" not in s for s in argv)
                and sum(map(len, argv)) <= 24_000, "argv must contain a trusted executable and bounded string arguments")
        secrets = [v for k, v in os.environ.items() if SECRET.search(k) and len(v) >= 6]
        require(not any(value in text for text in [*argv, title] for value in secrets), "task contains an installed credential")
        exe = shutil.which(argv[0])
        require(exe and (os.name != "nt" or Path(exe).suffix.lower() == ".exe"),
                "trusted executable not found (on Windows call an .exe or a script interpreter explicitly)")
        exe = Path(exe).resolve(strict=True)
        argv = [str(exe), *argv[1:]]
    else:
        exe = None
    r = resources(raw.get("resources", {}), "task resources")
    require(exe is None or {"cpu", "ram_mib"} <= r.keys(), "executable tasks require cpu and ram_mib reservations")
    require(all(k in caps["limits"] for k in r), "task requests a resource absent from limits")
    gpu = raw.get("gpu")
    require(kind != COLLAB_KIND or (argv is None and "gpu" not in raw and not r),
            "research-agent tasks use the collaboration tool, without process resources")
    if "gpu" in raw:
        keys(gpu, "count vram_mib slots devices shared strict", "GPU request")
        devices = gpu.get("devices", list(caps["gpus"]))
        require(isinstance(devices, list) and devices and all(isinstance(d, str) and d.lower() in caps["gpus"] for d in devices),
                "GPU request must name allowed device UUIDs")
        shared = gpu.get("shared", False)
        require(type(shared) is bool, "GPU sharing must be explicitly true or false")
        strict = gpu.get("strict", False)
        require(type(strict) is bool and not (strict and shared), "strict GPU benchmarks cannot use shared admission")
        gpu = {"count": bounded_int(gpu.get("count", 1), 1, 32, "GPU count"),
               "vram_mib": bounded_int(gpu.get("vram_mib"), 1, 2**31 - 1, "VRAM per device"),
               "slots": bounded_int(gpu.get("slots", 1), 1, 64, "compute slots per device"), "shared": shared,
               "devices": sorted({d.lower() for d in devices}), **({"strict": True} if strict else {})}
    deps = raw.get("deps", [])
    require(isinstance(deps, list) and len(deps) <= 64, "invalid dependency list")
    normalized = []
    for dep in deps:
        keys(dep, "task require path", "dependency")
        need = dep.get("require")
        require(need in DEP_KINDS and (need == "artifact") == ("path" in dep), "dependency requires a typed gate")
        normalized.append({"task": ident(dep.get("task")), "require": need,
                           **({"path": relative(dep["path"])} if need == "artifact" else {})})
    require(len({json_text(d) for d in normalized}) == len(normalized), "duplicate dependency")
    inputs = raw.get("inputs", {})
    require(isinstance(inputs, dict) and len(inputs) <= 256, "inputs must map relative paths to SHA-256")
    for name, digest in inputs.items():
        relative(name)
        require(isinstance(digest, str) and DIGEST.fullmatch(digest), "invalid input SHA-256")
    artifacts = raw.get("artifacts", [])
    require(isinstance(artifacts, list) and len(artifacts) <= 64, "invalid artifact inventory")
    artifacts = [relative(name) for name in artifacts]
    receipt = relative(raw["receipt"]) if "receipt" in raw else None
    checkpoint = relative(raw["checkpoint"]) if "checkpoint" in raw else None
    require(checkpoint is None or checkpoint in artifacts, "checkpoint must name a declared artifact")
    outputs = artifacts + ([receipt] if receipt else [])
    paths = [p.casefold() for p in [*inputs, *outputs]]
    require(len(set(paths)) == len(paths), "input and output paths must be distinct")
    profile = raw.get("profile")
    require(profile is None or isinstance(profile, str) and KEY.fullmatch(profile), "invalid measured workload profile")
    telemetry = raw.get("telemetry", "stdout")
    require(telemetry in ("stdout", "events", "training", "none"), "unknown telemetry source")
    require(telemetry != "training" or argv is not None, "training telemetry requires a managed executable task")
    return {"id": task_id, "title": title, "kind": kind, "argv": argv, "exe_sha256": sha256(exe) if exe else None,
            "cwd": relative(raw.get("cwd", "."), root=True), "timeout": bounded_int(raw.get("timeout", 3600), 1, 604800, "timeout"),
            "resources": r, "gpu": gpu, "deps": normalized, "parent": ident(raw["parent"]) if "parent" in raw else None,
            "inputs": inputs, "artifacts": artifacts, "receipt": receipt, "checkpoint": checkpoint, "profile": profile,
            "expected": bounded_int(raw["expected"], 1, 604800, "expected duration") if "expected" in raw else None,
            "priority": bounded_int(raw.get("priority", 0), -100, 100, "priority"), "telemetry": telemetry}


def local_process(spec):
    return spec["argv"] is not None and not spec["gpu"] and spec["resources"].keys() <= {"cpu", "ram_mib"}


def topology(specs, *, groups=()):
    """Validate both complete graphs; the parent hierarchy does not order execution."""
    outputs, output_parents = set(), set()
    for name, spec in specs.items():
        for path in [*spec["artifacts"], *([spec["receipt"]] if spec["receipt"] else [])]:
            # Sibling tasks sharing an output can neither run concurrently nor reuse it safely.
            stem = PurePosixPath(path.casefold())
            require(stem not in outputs and stem not in output_parents and outputs.isdisjoint(stem.parents),
                    f"{name} has an output path shared with another declaration; use a new path per task version")
            outputs.add(stem)
            output_parents.update(stem.parents)
        for dep in spec["deps"]:
            target = specs.get(dep["task"])
            require(target is not None, f"{name} has an undeclared dependency")
            require(dep["task"] not in groups, "work dependencies cannot target presentation groups")
            if dep["require"] == "artifact":
                require(dep["path"] in target["artifacts"], f"{name} depends on an undeclared artifact")
            if dep["require"] == "receipt":
                require(target["receipt"] is not None, f"{name} depends on an undeclared receipt")
        require(spec["parent"] is None or spec["parent"] in specs, f"{name} has an undeclared parent")
    try:
        tuple(TopologicalSorter({k: [v["parent"]] if v["parent"] else [] for k, v in specs.items()}).static_order())
        return tuple(TopologicalSorter({k: [d["task"] for d in v["deps"]] for k, v in specs.items()}).static_order())
    except CycleError as exc:
        raise TaskError("dependency or parent cycle; no declarations committed") from exc


def safe_env():
    return {k: v for k, v in os.environ.items() if k.upper() in RUNTIME_ENV}


class Store:
    def __init__(self, project, *, create=False, read_only=False, move_from=None):
        self.project = Path(project).resolve(strict=True)
        self.read_only = read_only
        base = self.project / STATE_DIR
        require(base.resolve() == base and not base.is_junction(), "task directory is redirected")
        self.base = base
        path = base / "state.sqlite"
        require(path.resolve() == path, "task database is redirected")
        if create:
            base.mkdir(exist_ok=True)
        else:
            require(path.is_file(), "no tasks registered in this project")
        selection = os.environ.get(KNOWLEDGE_ENV)
        self.knowledge_path = Path(selection) if selection else None
        selection = os.environ.get(NETWORK_ENV)
        self.network_path = Path(selection) if selection else None
        self._network_change = False
        self.knowledge_handle = None
        self.knowledge_sources = None
        self._first_event = None
        self.event_signal_failed = False
        mode = "ro" if read_only else "rw" if move_from is not None else None
        self.db = sqlite3.connect(f"{path.as_uri()}?mode={mode}" if mode else path, uri=mode is not None,
                                  timeout=4, isolation_level=None)
        try:
            self.db.row_factory = sqlite3.Row
            self.db.execute("PRAGMA foreign_keys=ON")
            if create and self.db.execute("PRAGMA user_version").fetchone()[0] == 0:
                self.db.executescript("""
                    PRAGMA journal_mode=WAL;
                    BEGIN IMMEDIATE;
                    CREATE TABLE IF NOT EXISTS settings(key TEXT PRIMARY KEY, data TEXT NOT NULL);
                    CREATE TABLE IF NOT EXISTS tasks(
                        id TEXT PRIMARY KEY, spec TEXT NOT NULL, digest TEXT NOT NULL, state TEXT NOT NULL,
                        approved INTEGER NOT NULL DEFAULT 0, created REAL NOT NULL, ready REAL, started REAL, stopped REAL,
                        reason TEXT, allocation TEXT, result TEXT, ref TEXT UNIQUE);
                    CREATE TABLE IF NOT EXISTS gates(
                        task TEXT NOT NULL, kind TEXT NOT NULL, data TEXT NOT NULL, PRIMARY KEY(task,kind));
                    CREATE TABLE IF NOT EXISTS events(
                        seq INTEGER PRIMARY KEY, at REAL NOT NULL, task TEXT, name TEXT NOT NULL, data TEXT NOT NULL);
                    PRAGMA user_version=1;
                    COMMIT;
                """)
            require(self.db.execute("PRAGMA user_version").fetchone()[0] == SCHEMA, "unsupported task ledger version")
            self.collaboration = self.checkout_binding(move_from=move_from)[0] is not None
            self.shared_tasks = self.db.execute("SELECT 1 FROM sqlite_schema WHERE type='table' AND name='ru_skb_tasks'").fetchone() is not None
            self.network_tasks = self.db.execute("SELECT 1 FROM sqlite_schema WHERE type='table' AND name='ru_network_tasks'").fetchone() is not None
        except BaseException:
            self.db.close()
            raise

    def __enter__(self):
        return self

    def __exit__(self, *_error):
        self.db.close()

    def checkout_binding(self, *, move_from=None):
        identity = self.setting(COLLAB_SCOPE)
        path = self.setting(COLLAB_PATH)
        if identity is None:
            require(path is None, "checkout binding has no collaboration identity")
            return None, None
        require(isinstance(identity, str) and DIGEST.fullmatch(identity), "invalid collaboration identity")
        current = path if path is not None else identity
        require(current == checkout_digest(self.project) or move_from is not None and current == checkout_digest(move_from),
                "collaboration ledger belongs to a different checkout")
        return identity, current

    @contextmanager
    def tx(self):
        require(not self.db.in_transaction, "nested task ledger transaction")
        if self.knowledge_path is not None and not self.collaboration:
            self.collaboration = self.checkout_binding()[0] is not None
        if self.knowledge_path is not None and self.collaboration:
            from research_knowledge import locked_bank
            authority = locked_bank(self)
        else:
            authority = nullcontext()
        with authority as bank:
            self.knowledge_handle = bank
            try:
                self.db.execute("BEGIN IMMEDIATE")
                try:
                    require(self.project.is_dir(), "task checkout is no longer at its open path")
                    self.checkout_binding()
                    if bank is not None and not self.shared_tasks:
                        self.shared_tasks = self.db.execute("SELECT 1 FROM sqlite_schema WHERE name='ru_skb_tasks' AND type='table'").fetchone() is not None
                    if self.network_path is not None and not self.network_tasks:
                        self.network_tasks = self.db.execute("SELECT 1 FROM sqlite_schema WHERE type='table' AND name='ru_network_tasks'").fetchone() is not None
                    yield
                    require(self.db.in_transaction, "task ledger transaction ended before commit")
                    if self.shared_tasks and bank is not None:
                        self.db.execute("DELETE FROM ru_skb_permits")
                    if self.network_tasks:
                        self.db.execute("DELETE FROM ru_network_permits")
                    # The ledger is append-only. Check the first candidate against SQLite
                    # because rolling back a savepoint can remove every insertion.
                    notify = self._first_event is not None and self.db.execute(
                        "SELECT 1 FROM events WHERE seq>=? LIMIT 1", (self._first_event,)).fetchone() is not None
                    self.db.commit()
                except BaseException:
                    self.db.rollback()
                    if self.shared_tasks:
                        self.shared_tasks = self.db.execute("SELECT 1 FROM sqlite_schema WHERE type='table' AND name='ru_skb_tasks'").fetchone() is not None
                    raise
            finally:
                network_change, self._network_change = self._network_change, False
                self._first_event = None
                self.knowledge_handle = None
        if notify:
            self._signal_events()
            if network_change:
                self.signal_network()

    def signal_network(self):
        if self.network_path is None or not self.network_path.is_file():
            return
        try:
            from research_network import reconcile_network
            reconcile_network(self.network_path, self.knowledge_path, self.project)
        except (OSError, ValueError, sqlite3.Error):
            # The authoritative write has already committed. Reads and claims recheck the source.
            with suppress(OSError, ValueError):
                if sys.stderr is not None:
                    print("Research Ultra: network notification unavailable after commit.", file=sys.stderr)

    def _signal_events(self):
        # The empty file carries no cursor. Only directory notification matters.
        try:
            fd, name = tempfile.mkstemp(prefix=".event-signal-", dir=self.base)
            try:
                os.close(fd)
                os.replace(name, self.base / EVENT_SIGNAL)
            except OSError:
                with suppress(OSError):
                    Path(name).unlink()
                raise
        except OSError:
            self.event_signal_failed = True
            with suppress(OSError, ValueError):
                if sys.stderr is not None:
                    print("Research Ultra: event notification unavailable after commit. The SQLite ledger has the result.", file=sys.stderr)

    def setting(self, key):
        row = self.db.execute("SELECT data FROM settings WHERE key=?", (key,)).fetchone()
        return json.loads(row[0]) if row else None

    def set(self, key, value):
        self.db.execute("INSERT INTO settings VALUES(?,?) ON CONFLICT(key) DO UPDATE SET data=excluded.data", (key, json_text(value)))

    def event(self, task, name, data=None):
        require(self.db.in_transaction, "task audit events require the write transaction")
        seq = self.db.execute("INSERT INTO events(at,task,name,data) VALUES(?,?,?,?)", (wall(), task, name, json_text(data))).lastrowid
        if self.network_path is not None and name in (
                "research_task_finish", "research_task_revised", "research_task_reopened", "research_task_cancel",
                "gate_attested", "gate_revoked", "evidence_retired", "evidence_published", "succeeded", "failed"):
            self._network_change = True
        if self._first_event is None:
            self._first_event = seq
        return seq

    def tasks(self):
        out = {}
        for row in self.db.execute("SELECT * FROM tasks ORDER BY rowid"):
            item = dict(row)
            for key in ("spec", "allocation", "result"):
                if item[key] is not None:
                    item[key] = json.loads(item[key])
            out[item["id"]] = item
        return out

    def agent_slots_in_use(self):
        return self.db.execute("SELECT coalesce(sum(json_extract(allocation,'$.resources.agent')),0) FROM tasks "
                               "WHERE state IN ('claimed','running','external','uncertain')").fetchone()[0]

    def gates(self):
        return {(r["task"], r["kind"]): json.loads(r["data"]) for r in self.db.execute("SELECT * FROM gates")}

    def submit(self, raw):
        caps, defs = manifest(raw)
        pending = [normalize(spec, caps) for spec in defs]
        require(len({x["id"] for x in pending}) == len(pending), "duplicate task ID in plan")
        require(all(spec["kind"] != COLLAB_KIND for spec in pending), "use the project tool to define research-agent tasks")
        with self.tx():
            return self.register(caps, pending)

    def register(self, caps, pending):
        """Validate and insert a batch inside the caller's write transaction."""
        current = self.tasks()
        hold = self.setting("capacity")
        if caps is None:
            require(all(spec["kind"] == COLLAB_KIND for spec in pending), "executable work requires declared project capacity")
        else:
            require(hold is None or caps == hold, "capacity differs from the registered project allocation")
        specs = {name: row["spec"] for name, row in current.items()}
        for spec in pending:
            name = spec["id"]
            require(name not in specs or spec == specs[name], f"{name} already identifies different work; choose a new ID")
            specs[name] = spec
        topology(specs, groups={name for name, row in current.items() if row["state"] == "group"})
        if hold is None and caps is not None:
            slots = caps["limits"].get("agent")
            require(slots is None or self.agent_slots_in_use() <= slots, "declared Agent capacity is below the active reservations")
            self.set("capacity", caps)
        added = []
        for spec in pending:
            name = spec["id"]
            if name in current:
                continue
            self.db.execute("INSERT INTO tasks(id,spec,digest,state,created) VALUES(?,?,?,'queued',?)",
                            (name, json_text(spec), fingerprint(spec), wall()))
            self.event(name, "registered")
            added.append(name)
        return added

    def approve(self, ids, *, approved=True):
        with self.tx():
            current = self.tasks()
            for name in dict.fromkeys(ids):
                row = current.get(name)
                require(row is not None and row["spec"]["kind"] != COLLAB_KIND,
                        f"{name} is not a process or native/external task")
                require(row and (row["state"] == "queued" or not approved and row["state"] == "running" and row["started"] is None),
                        f"{name} is not waiting for dispatch")
                if bool(row["approved"]) != approved:
                    self.db.execute("UPDATE tasks SET approved=? WHERE id=?", (int(approved), name))
                    self.event(name, "approved" if approved else "approval_withdrawn", {"spec": row["digest"]})


def input_error(project, spec):
    try:
        if not project_file(project, spec["cwd"]).is_dir():
            return "working directory missing or redirected"
        if spec["argv"] and sha256(Path(spec["argv"][0])) != spec["exe_sha256"]:
            return "registered executable changed"
        for name, expected in spec["inputs"].items():
            if sha256(project_file(project, name)) != expected:
                return "frozen input changed"
    except (OSError, RunError):
        return "frozen input or executable unavailable"
    return None


def artifact_inventory(project, spec, *, partial=False):
    out = {}
    targets = [spec["checkpoint"]] if partial and spec["checkpoint"] else [] if partial else spec["artifacts"]
    for name in targets:
        target = project_file(project, name)
        require(target.is_file(), "declared artifact missing")
        out[name] = sha256(target)
    return out


def receipt_seal(project, spec):
    if spec["receipt"] is None:
        return None
    folder = project_file(project, spec["receipt"])
    verdict = verify_receipt(folder)
    require(verdict["integrity_verified"] is True, "research receipt did not verify")
    return fingerprint([sha256(folder / "spec.json"), sha256(folder / "result.json")])


def gate_reason(project, row, dep, gates, *, verify=False):
    name, kind = dep["task"], dep["require"]
    state, result = row["state"], row["result"] or {}
    prefix = f"{kind}: {name}"
    if state != "succeeded":
        return f"{prefix} is {state}"
    if kind in ATTESTATIONS:
        mark = gates.get((name, kind))
        if mark is None or mark["completion"] != fingerprint(result):
            return f"{prefix} not signed or revoked"
        if kind in ("acceptance", "evidence") and mark.get("science_protocol"):
            other = gates.get((name, "evidence" if kind == "acceptance" else "acceptance"))
            if other and other.get("completion") == mark["completion"] and other.get("science_protocol") == mark["science_protocol"]:
                return f"{prefix} has conflicting scientific reviews"
    if not verify:
        return None
    try:
        if input_error(project, row["spec"]):
            return f"{prefix} was produced from changed or missing inputs"
        if kind == "artifact" and sha256(project_file(project, dep["path"])) != result["artifacts"].get(dep["path"]):
            return f"{prefix} artifact changed"
        if kind in ("receipt", *ATTESTATIONS):
            if receipt_seal(project, row["spec"]) != result["receipt"]:
                return f"{prefix} receipt changed"
        if kind in ATTESTATIONS:
            if artifact_inventory(project, row["spec"]) != result["artifacts"] or sha256(project_file(project, mark["path"])) != mark["sha256"]:
                return f"{prefix} evidence changed"
    except (OSError, ValueError, KeyError, TypeError):
        return f"{prefix} evidence missing or invalid"
    return None

def bindings(store, row, rows, gates, *, verify=False, check_evidence=True, authorize=True):
    """Bind explicit edges and their ancestry. A reattestation doesn't revive descendants of old evidence."""
    visited, checks = {}, {}
    from research_evidence import Evidence
    evidence = Evidence(store) if check_evidence and store.collaboration else None

    def check(item):
        name = item["id"]
        visited[name] = None
        if evidence and (error := evidence.task_error(name, verify=verify)):
            return None, error, False
        local = (store.db.execute("SELECT revision,request FROM ru_network_tasks WHERE task=?", (name,)).fetchone()
                 if store.network_tasks else None)
        if local is not None:
            frontier = [dep["task"] for dep in item["spec"]["deps"]]
            seen = set()
            while frontier:
                ancestor = frontier.pop()
                if ancestor in seen:
                    continue
                seen.add(ancestor)
                if store.db.execute("SELECT 1 FROM ru_network_tasks WHERE task=?", (ancestor,)).fetchone():
                    return None, "declare cross-session prerequisites on the collaboration request", True
                frontier.extend(dep["task"] for dep in rows[ancestor]["spec"]["deps"])
        value, inherited = {}, False
        for dep in item["spec"]["deps"]:
            target = rows[dep["task"]]
            key = (dep["task"], dep["require"], dep.get("path"))
            if key not in checks:
                checks[key] = gate_reason(store.project, target, dep, gates, verify=verify)
            if checks[key]:
                return None, checks[key], False
            target_name = target["id"]
            if target_name not in visited:
                yield target
            prior_binding = visited[target_name]
            if prior_binding is None:
                return None, "dependency cycle in project ledger", False
            prior, upstream = prior_binding
            if prior != target["result"]["bindings"]:
                return None, f"dependency lineage changed: {target_name}", False
            inherited |= upstream
            mark = gates.get(key[:2])
            value[json_text(key)] = fingerprint([target["digest"], target["result"], mark])
        if local is not None:
            if store.network_path is None:
                return None, "cross-session dependency requires the configured collaboration network", True
            from network_task_binding import current_revision
            from research_network import task_gate
            revision = current_revision(store.db, name)
            if local["revision"] != revision:
                return None, "cross-session task revision changed", True
            stamp, error = task_gate(store.network_path, store.knowledge_path, store.project, name, revision, local["request"])
            if error or stamp is None:
                return None, error or "cross-session dependency is unavailable", True
            value["network"] = stamp
        upstream = local is not None or inherited
        visited[name] = value, upstream
        return value, None, upstream

    # Drive the depth-first check without tying a valid DAG's depth to Python's call stack.
    stack = [check(row)]
    while stack:
        try:
            target = next(stack[-1])
        except StopIteration as completed:
            result, error, upstream = completed.value
            if error:
                break
            stack.pop()
        else:
            stack.append(check(target))
    if authorize and not error and upstream and not store.read_only and store.db.in_transaction and "network" in result:
        store.db.execute("INSERT OR IGNORE INTO ru_network_permits SELECT task FROM ru_network_tasks WHERE task=?", (row["id"],))
    if authorize and not error and check_evidence and store.shared_tasks and store.knowledge_handle is not None:
        store.db.execute("INSERT OR IGNORE INTO ru_skb_permits SELECT task FROM ru_skb_tasks WHERE task=?", (row["id"],))
    return result, error


def attest(store, name, kind, path):
    from scientific_discovery import Discovery
    from research_mail import record_notice
    discovery = Discovery(store)
    if path is None:
        with store.tx():
            previous_gates = store.gates()
            prior = previous_gates.get((name, kind))
            require(prior is not None, "nothing to revoke")
            discovery._preserve_reviews(name, kind, prior)
            store.db.execute("DELETE FROM gates WHERE task=? AND kind=?", (name, kind))
            event = store.event(name, "gate_revoked", {"kind": kind, "sha256": prior["sha256"],
                                                       "completion": prior.get("completion")})
            record_notice(store, event, prior_gates=previous_gates)
        return
    rows, gates = store.tasks(), store.gates()
    row = rows.get(name)
    require(row and row["state"] == "succeeded", f"{name} has no successful execution to attest")
    result = row["result"]
    current, error = bindings(store, row, rows, gates, verify=True)
    require(not error and current == result["bindings"] and not input_error(store.project, row["spec"])
            and artifact_inventory(store.project, row["spec"]) == result["artifacts"]
            and receipt_seal(store.project, row["spec"]) == result["receipt"], "execution evidence changed before attestation")
    data = {"path": relative(path), "sha256": sha256(project_file(store.project, path)), "completion": fingerprint(result), "at": wall()}
    with store.tx():
        latest_gates = store.gates()
        latest, changed = bindings(store, row, store.tasks(), latest_gates)
        require(not changed and latest == current, "upstream gate changed before attestation")
        latest_row = store.db.execute("SELECT state,result FROM tasks WHERE id=?", (name,)).fetchone()
        require(latest_row["state"] == "succeeded" and json.loads(latest_row["result"]) == result,
                "source execution changed before attestation")
        if kind in ("acceptance", "evidence"):
            protocol = discovery.check_attestation(name, kind, data, result)
            if protocol is not None:
                data["science_protocol"] = protocol
        data["revision"] = store.event(name, "gate_attested", {"kind": kind, "sha256": data["sha256"]})
        discovery._preserve_reviews(name, kind, latest_gates.get((name, kind)), data)
        store.db.execute("INSERT INTO gates VALUES(?,?,?) ON CONFLICT(task,kind) DO UPDATE SET data=excluded.data",
                         (name, kind, json_text(data)))
        record_notice(store, data["revision"], prior_gates=latest_gates)
