"""Read-only NVIDIA telemetry shared by the release CLI, scheduler and Control Center."""

import argparse
import csv
import hashlib
import io
import json
import math
import ntpath
import os
import re
import socket
import sqlite3
import subprocess
import sys
import time
import xml.etree.ElementTree as ET
from contextlib import closing
from pathlib import Path

if __name__ == "__main__" and sys.flags.isolated:
    # Control Center runs this installed script with -I. Allow imports from its verified release directory only.
    sys.path.insert(0, str(Path(__file__).resolve().parent))

from task_process import process_identity, system_windows_directory

SCHEMA = 1
REUSE_S = 2.0
MAX_AGE_S = 4.0
QUERY_TIMEOUT = 1.5
MAX_OUTPUT = 512 * 1024
MAX_XML = 4 * 1024**2
IDLE_PCT = 5
GPU_ID = re.compile(r"GPU-[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}\Z", re.I | re.ASCII)
DECIMAL = re.compile(r"[0-9]+(?:\.[0-9]+)?\Z", re.ASCII)
INTEGER = re.compile(r"[0-9]+\Z", re.ASCII)
INVALID_FIELD = re.compile(r'Field "([^"\r\n]+)" is not a valid field to query', re.I)
GPU_FIELDS = {
    "uuid": "uuid", "index": "index", "name": "name", "pci.bus_id": "pci_bus", "driver_version": "driver_version",
    "driver_model.current": "driver_model", "pstate": "pstate", "utilization.gpu": "busy_pct", "memory.used": "used_mib",
    "memory.free": "free_mib", "memory.total": "total_mib", "temperature.gpu": "temperature_c", "power.draw": "watts",
    "power.limit": "power_limit_w",
    "utilization.memory": "memory_busy_pct",
}
APP_FIELDS = ("gpu_uuid", "pid", "used_gpu_memory")
HOST_ENV = frozenset({"PATH", "PATHEXT", "SYSTEMROOT", "WINDIR", "SYSTEMDRIVE", "PROGRAMFILES", "PROGRAMFILES(X86)",
                      "PROGRAMW6432", "PROGRAMDATA", "TEMP", "TMP", "TMPDIR"})
# Match the full Windows image path or a known signed desktop package, never an executable name alone.
DESKTOP_IMAGES = (
    r"SystemApps\ShellExperienceHost_cw5n1h2txyewy\ShellExperienceHost.exe",
    r"SystemApps\Microsoft.Windows.StartMenuExperienceHost_cw5n1h2txyewy\StartMenuExperienceHost.exe",
    r"System32\dwm.exe",
    r"SystemApps\MicrosoftWindows.Client.CBS_cw5n1h2txyewy\TextInputHost.exe",
    r"SystemApps\MicrosoftWindows.Client.CBS_cw5n1h2txyewy\SearchHost.exe",
    r"System32\Taskmgr.exe",
    "explorer.exe",
)
DESKTOP_PACKAGES = {
    "microsoft.windowsterminal_8wekyb3d8bbwe": "windowsterminal.exe",
    "microsoft.windowsterminalpreview_8wekyb3d8bbwe": "windowsterminal.exe",
}


def windows_program_files():
    # Windows may know its Program Files folder even when a service drops the environment key.
    import ctypes as ct
    buf = ct.create_unicode_buffer(260)
    return buf.value if ct.WinDLL("shell32").SHGetFolderPathW(None, 0x26, None, 0, buf) == 0 else None


def nvidia_env():
    env = {key: value for key, value in os.environ.items() if key.upper() in HOST_ENV}
    if os.name == "nt":
        if not env.get("PROGRAMFILES") and (folder := windows_program_files()):
            env["PROGRAMFILES"] = folder
    else:
        env["LC_ALL"] = "C"
    return env


def nvidia_smi(env):
    if os.name == "nt":
        windows = {k.upper(): v for k, v in env.items()}
        for key, suffix in (("SYSTEMROOT", ("System32", "nvidia-smi.exe")),
                            ("PROGRAMFILES", ("NVIDIA Corporation", "NVSMI", "nvidia-smi.exe"))):
            if (value := windows.get(key)) and (path := Path(value).joinpath(*suffix)).is_absolute() and path.is_file():
                return str(path.resolve())
    # Avoid implicit current-directory or relative PATH lookups for a host collector.
    directories = [d for d in os.get_exec_path(env) if Path(d).is_absolute()]
    name = "nvidia-smi.exe" if os.name == "nt" else "nvidia-smi"
    for folder in directories:
        path = Path(folder) / name
        if path.is_file() and os.access(path, os.X_OK):
            return str(path.resolve())
    return None


def decode(data):
    try:
        return data.decode("utf-8-sig")
    except UnicodeDecodeError:
        return data.decode("mbcs" if os.name == "nt" else "utf-8", errors="replace")


class Smi:
    def __init__(self, exe, env, trace=None):
        self.exe = exe
        self.env = env
        self.trace = trace

    def query(self, kind, fields, deadline):
        argv = [self.exe, f"--query-{kind}={','.join(fields)}", "--format=csv,noheader,nounits"]
        return self.capture(argv, fields, deadline, MAX_OUTPUT)

    def process_types(self, deadline):
        return self.capture([self.exe, "-q", "-x"], (), deadline, MAX_XML)

    def capture(self, argv, fields, deadline, limit):
        start = time.monotonic()
        started_at = time.time()
        stdout, stderr, exit_code, error = b"", b"", None, None
        remaining = deadline - start
        if remaining <= 0:
            error = "timeout"
        else:
            try:
                run = subprocess.run(argv, env=self.env, stdin=subprocess.DEVNULL, capture_output=True,
                                     timeout=min(QUERY_TIMEOUT, remaining), creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
                stdout, stderr, exit_code = run.stdout, run.stderr, run.returncode
            except subprocess.TimeoutExpired as exc:
                stdout, stderr, error = exc.output or b"", exc.stderr or b"", "timeout"
            except OSError:
                error = "launch_failed"
        too_long = len(stdout) > limit or len(stderr) > limit
        text, err = decode(stdout[:limit]), decode(stderr[:limit])
        if too_long:
            error = "output_limit"
        elif error is None and exit_code != 0:
            error = "nvml_init_failed" if "failed to initialize nvml" in (text + err).casefold() else "exit_error"
        diagnostic = {"state": "ok" if error is None else error, "exit_code": exit_code, "started_at": started_at,
                      "elapsed_ms": round((time.monotonic() - start) * 1000, 2), "fields": list(fields)}
        if self.trace is not None:
            self.trace.append({"argv": argv, **diagnostic, "stdout": text, "stderr": err})
        return text, err, diagnostic

    def supported(self, kind, fields, required, deadline):
        chosen, unsupported = list(fields), []
        for _ in range(4):
            out, err, record = self.query(kind, chosen, deadline)
            match = INVALID_FIELD.search(out + "\n" + err) if record["state"] == "exit_error" else None
            field = match[1] if match else None
            if field not in chosen or field in required:
                if unsupported:
                    record["unsupported"] = unsupported
                return out, err, record
            chosen.remove(field)
            unsupported.append(field)
        record["unsupported"] = unsupported
        return out, err, record


def rows(text):
    """Keep already decoded rows for display, but never turn damaged transport into an empty roster."""
    complete = not text.strip() or text.endswith(("\n", "\r"))
    data = []
    try:
        for row in csv.reader(io.StringIO(text, newline=""), skipinitialspace=True, strict=True):
            if row:
                data.append([s.strip() for s in row])
    except csv.Error:
        complete = False
    return data, complete


def value(token, style="text"):
    if token.casefold().strip("[]") in {"not supported", "unsupported"}:
        return None, "unsupported"
    if token.casefold().strip("[]") in {"", "n/a", "not available", "unknown"}:
        return None, "unavailable"
    if style == "text":
        if len(token) <= 96 and all(c.isprintable() and c != "\ufffd" for c in token):
            return token, "ok"
    elif len(token) <= 32 and (INTEGER if style in ("index", "pid") else DECIMAL).fullmatch(token):
        if style in ("index", "pid"):
            number = int(token)
            if (0 if style == "index" else 1) <= number < 2**32:
                return number, "ok"
        else:
            number = float(token)
            if 0 <= number <= (100 if style == "busy_pct" else 2**40):
                return number, "ok"
    return None, "invalid"


def parse_devices(text, fields):
    raw, complete = rows(text)
    built, conflicted = {}, set()
    types = {"index": "index", "busy_pct": "busy_pct", "memory_busy_pct": "busy_pct", **{n: "number" for n in
             ("used_mib", "free_mib", "total_mib", "temperature_c", "watts", "power_limit_w")}}
    for row in raw:
        if len(row) != len(fields):
            complete = False
            continue
        pairs = dict(zip(fields, row))
        uuid = pairs["uuid"].lower()
        if not GPU_ID.fullmatch(uuid):
            complete = False
            continue
        if uuid in built:
            conflicted.add(uuid)
            complete = False
            continue
        device, states = {}, {}
        for field, name in GPU_FIELDS.items():
            if name != "uuid":
                device[name], states[name] = value(pairs[field], types.get(name, "text")) if field in pairs else (None, "unsupported")
        device["field_state"] = states
        device["processes"] = []
        built[uuid] = device
    indices = {}
    for uuid, device in built.items():
        if (index := device["index"]) is not None:
            if index in indices:
                conflicted.update((uuid, indices[index]))
                complete = False
            indices[index] = uuid
    for uuid in conflicted:
        # UUID-scoped metrics can still be displayed; duplicate indices cannot identify a reservation.
        built[uuid]["index"] = None
        built[uuid]["field_state"]["index"] = "invalid"
    return built, complete


def parse_processes(text, fields, devices):
    raw, complete = rows(text)
    seen = set()
    for row in raw:
        if len(row) != len(fields):
            complete = False
            if len(row) != 2 or len(fields) != 3:
                continue
        uuid, pid_text = row[:2]
        uuid = uuid.lower()
        pid, pid_state = value(pid_text, "pid")
        if pid_state != "ok" or not GPU_ID.fullmatch(uuid):
            complete = False
            continue
        if uuid not in devices:
            # Preserve independently observed PIDs without claiming a complete physical mapping.
            complete = False
            names = [n for n in GPU_FIELDS.values() if n != "uuid"]
            devices[uuid] = {**dict.fromkeys(names), "field_state": dict.fromkeys(names, "unavailable"), "processes": []}
        key = uuid, pid
        if key in seen:
            complete = False  # E.g. MIG/MPS contexts; do not assume a whole-device roster.
            continue
        seen.add(key)
        mib, state = value(row[2], "number") if len(row) == 3 else (None, "unsupported" if len(fields) == 2 else "unavailable")
        devices[uuid]["processes"].append({"pid": pid, "used_mib": mib, "memory_state": state})
    return complete


def typed_rosters(text):
    if "<!ENTITY" in text:
        raise ValueError("unexpected XML entity declaration")
    root = ET.fromstring(text)
    gpus = root.findall("gpu")
    if root.tag != "nvidia_smi_log" or int(root.findtext("attached_gpus", "-1")) != len(gpus):
        raise ValueError("incomplete physical GPU inventory")
    found = {}
    for gpu in gpus:
        uuid = gpu.findtext("uuid", "").strip().lower()
        processes = gpu.find("processes")
        if not GPU_ID.fullmatch(uuid) or uuid in found or processes is None or (processes.text or "").strip() not in ("", "None"):
            raise ValueError("incomplete process roster")
        entries = found[uuid] = {}
        for row in processes:
            pid, state = value(row.findtext("pid", "").strip(), "pid")
            if (row.tag != "process_info" or state != "ok" or pid in entries or
                    any(row.findtext(field, "N/A").strip() not in ("N/A", "[N/A]")
                        for field in ("gpu_instance_id", "compute_instance_id"))):
                raise ValueError("ambiguous process mapping")
            memory, memory_state = value(row.findtext("used_memory", "").strip().removesuffix(" MiB"), "number")
            entries[pid] = (row.findtext("type", "").strip(), row.findtext("process_name", ""), memory, memory_state)
    return found


def correlate_processes(frame, typed, *, windows):
    devices = frame["gpus"]
    desktop = {ntpath.normcase(ntpath.join(windows, name)) for name in DESKTOP_IMAGES} if windows else set()
    started = int(frame["started_at"] * 10_000_000)
    identities = {}
    for uuid, device in devices.items():
        compute = {p["pid"]: p for p in device["processes"]}
        records = typed.get(uuid, {})
        # Disagreement on one card cannot establish absence there or invalidate a separately matched card.
        matched = compute.keys() == {pid for pid, row in records.items() if row[0] in ("C", "C+G")}
        device["process_state"] = "ok" if uuid in typed and matched else "partial"
        for pid in compute.keys() | records.keys():
            kind, reported, memory, memory_state = records.get(pid, ("", "", None, "unavailable"))
            process = compute.get(pid) or {"pid": pid, "used_mib": memory, "memory_state": memory_state}
            if pid not in identities:
                identities[pid] = process_identity(pid, image=bool(desktop))
            alive, created, image, family = identities[pid]
            path = ntpath.normcase(image) if image else ""
            packaged = bool(family and DESKTOP_PACKAGES.get(family.casefold()) == ntpath.basename(path))
            if alive == "gone":
                state = "stale"
            elif alive != "live" or created is None or (windows and created > started):
                state = "unknown"
            elif kind == "G":
                state = "desktop"
            elif (kind == "C+G" and (device["driver_model"] or "").upper() == "WDDM"
                  and (path in desktop or packaged) and ntpath.normcase(reported) == path
                  and device["memory_busy_pct"] is not None):
                idle = all(device[key] is not None and device[key] <= IDLE_PCT for key in ("busy_pct", "memory_busy_pct"))
                state = "idle_context" if idle else "desktop"
            else:
                state = "compute" if kind in ("C", "C+G") else "unknown"
            process.update(type=kind or None, state=state, created=created)
            if pid not in compute:
                device["processes"].append(process)
        device["processes"].sort(key=lambda p: p["pid"])
    return typed.keys() == devices.keys()


def new_frame():
    return {"schema": SCHEMA, "id": f"{time.time_ns():x}", "source": "nvidia-smi", "started_at": time.time(),
            "started_mono": time.monotonic(), "max_age_s": MAX_AGE_S, "queries": {}, "gpus": {}}


def probe(smi):
    frame = new_frame()
    statuses = frame["queries"]
    if smi is None:
        statuses.update(device={"state": "not_found"}, compute={"state": "not_found"}, processes={"state": "not_found"})
        return frame
    deadline = frame["started_mono"] + MAX_AGE_S
    text, err, record = smi.supported("gpu", GPU_FIELDS, {"uuid", "index"}, deadline - 2)
    statuses["device"] = record
    if record["state"] == "ok":
        devices, complete = parse_devices(text, record["fields"])
        frame["gpus"] = devices
        if not complete or err.strip():
            record["state"] = "partial"
    else:
        devices = frame["gpus"]
    text, err, apps = smi.supported("compute-apps", APP_FIELDS, {"gpu_uuid", "pid"}, deadline - QUERY_TIMEOUT)
    statuses["compute"] = apps
    if apps["state"] == "ok" and (not parse_processes(text, apps["fields"], devices) or err.strip()):
        apps["state"] = "partial"
    text, err, types = smi.process_types(deadline)
    statuses["processes"] = types
    rosters = {}
    if types["state"] == "ok":
        try:
            rosters = typed_rosters(text)
        except (ET.ParseError, ValueError):
            types["state"] = "partial"
    matched = correlate_processes(frame, rosters, windows=system_windows_directory())
    if types["state"] == "ok" and (not matched or err.strip()):
        types["state"] = "partial"
    return frame


def age(frame, *, now=None, monotonic=None):
    if not frame:
        return math.inf
    a = (time.time() if now is None else now) - frame["started_at"]
    b = (time.monotonic() if monotonic is None else monotonic) - frame["started_mono"]
    return max(a, b) if min(a, b) >= 0 else math.inf


def admission_devices(frame, *, now=None, monotonic=None):
    if age(frame, now=now, monotonic=monotonic) >= MAX_AGE_S or frame["queries"]["device"]["state"] != "ok":
        return {}
    known = all(frame["queries"][key]["state"] == "ok" for key in ("compute", "processes"))
    return {uuid: {"index": d["index"], "busy_pct": d["busy_pct"], "free_mib": d["free_mib"],
                   "memory_busy_pct": d["memory_busy_pct"],
                   "processes": d["processes"] if known and d["process_state"] == "ok" else None,
                   "sample_started": frame["started_mono"]}
            for uuid, d in frame["gpus"].items() if d["index"] is not None and d["total_mib"] is not None
            and d["free_mib"] is not None and 0 <= d["free_mib"] <= d["total_mib"] and d["total_mib"] > 0}


def public(frame, *, owns=None):
    if frame is None:
        return {"gpus": {}, "gpu_sample": None}
    elapsed = age(frame)
    known = all(q["state"] == "ok" for q in frame["queries"].values())
    gpus = {}
    for uuid, device in frame["gpus"].items():
        processes = device["processes"]
        if owns is not None and elapsed < MAX_AGE_S:
            processes = [{**p, "state": "ru_compute"} if p.get("state") == "compute" and owns(uuid, p["pid"], p["created"]) else p
                         for p in processes]
        gpus[uuid] = {**device, "processes": processes if processes or known and device["process_state"] == "ok" else None}
    return {"gpus": gpus, "gpu_sample": {**{k: frame[k] for k in ("schema", "id", "source", "started_at", "max_age_s", "queries")},
                                         "age_s": elapsed if math.isfinite(elapsed) else None, "stale": elapsed >= MAX_AGE_S}}


def cache_scope(exe, env):
    session = 0
    if os.name == "nt":
        import ctypes as ct
        from ctypes import wintypes as win
        query = ct.WinDLL("kernel32").ProcessIdToSessionId
        query.argtypes, query.restype = (win.DWORD, ct.POINTER(win.DWORD)), win.BOOL
        data = win.DWORD()
        if not query(os.getpid(), ct.byref(data)):
            return None
        session = data.value
    stat = Path(exe).stat()
    context = ["typed-roster-v2", socket.gethostname(), session, exe, stat.st_size, stat.st_mtime_ns, sorted(env.items())]
    return hashlib.sha256(json.dumps(context).encode()).hexdigest()


def direct_cache_path(path):
    target = path.resolve()
    if os.name != "nt" or target == path:
        return target == path

    def legacy_name(value):
        name = str(value)
        if name.upper().startswith("\\\\?\\UNC\\"):
            return Path("\\\\" + name[8:])
        if name.startswith("\\\\?\\") and re.match(r"^[A-Za-z]:\\", name[4:]):
            return Path(name[4:])
        return value

    # A file created during resolve() can acquire a Win32 extended-length prefix.
    return legacy_name(target) == legacy_name(path)


def collect_gpu(*, trace=None, fresh=False, since=0.):
    env = nvidia_env()
    exe = nvidia_smi(env)
    if not exe:
        return probe(None)
    source = Smi(exe, env, trace)
    if trace is not None:
        return probe(source)
    frame = None
    try:
        key = cache_scope(exe, env)
        root = Path.home().resolve() / ".research-ultra-workstation"
        db_path = root / "gpu-v1.sqlite"
        if not key or not direct_cache_path(root) or not direct_cache_path(db_path):
            return probe(source)
        root.mkdir(mode=0o700, exist_ok=True)
        with closing(sqlite3.connect(db_path, timeout=1.2, isolation_level=None)) as db:
            db.execute("CREATE TABLE IF NOT EXISTS samples(scope TEXT PRIMARY KEY, at REAL, frame TEXT)")
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT frame FROM samples WHERE scope=?", (key,)).fetchone()
            prior = json.loads(row[0]) if row else None
            if not fresh and prior and prior.get("schema") == SCHEMA and prior["started_mono"] >= since and age(prior) < REUSE_S:
                return prior
            frame = probe(source)
            db.execute("INSERT OR REPLACE INTO samples VALUES(?,?,?)", (key, frame["started_at"], json.dumps(frame)))
            db.execute("DELETE FROM samples WHERE scope NOT IN (SELECT scope FROM samples ORDER BY at DESC LIMIT 32)")
            db.commit()
            return frame
    except (OSError, ValueError, TypeError, KeyError, sqlite3.Error):
        # Cache is not an admission authority. If publication failed, do not repeat the query.
        return frame if frame is not None else probe(source)


def clock_sample(smi):
    """Display-only clocks, independent of the shared scheduler admission sample."""
    fields = ("uuid", "clocks.current.graphics", "clocks.current.memory")
    text, err, query = smi.query("gpu", fields, time.monotonic() + QUERY_TIMEOUT)
    sample = {"at": query["started_at"], "state": query["state"], "devices": {}}
    if query["state"] != "ok":
        return sample
    data, complete = rows(text)
    devices = sample["devices"]
    duplicate = set()
    for row in data:
        if len(row) != 3 or not GPU_ID.fullmatch(row[0]):
            complete = False
            continue
        uuid = row[0].lower()
        if uuid in devices or uuid in duplicate:
            devices.pop(uuid, None)
            duplicate.add(uuid)
            complete = False
            continue
        devices[uuid] = {"graphics_mhz": value(row[1], "number")[0], "memory_mhz": value(row[2], "number")[0]}
    if not complete or err.strip():
        sample["state"] = "partial"
    return sample


def cpu_clock_sample():
    sample = {"at": time.time(), "state": "unsupported", "current_mhz": None, "max_mhz": None}
    if os.name != "nt":
        return sample
    import ctypes as ct

    class PowerInfo(ct.Structure):
        _fields_ = [(name, ct.c_uint32) for name in ("number", "max", "current", "limit", "idle_max", "idle_current")]

    try:
        count = os.cpu_count() or 0
        if not 1 <= count <= 1024:
            return {**sample, "state": "unavailable"}
        data = (PowerInfo * count)()
        query = ct.WinDLL("powrprof").CallNtPowerInformation
        query.argtypes = (ct.c_int, ct.c_void_p, ct.c_uint32, ct.c_void_p, ct.c_uint32)
        query.restype = ct.c_long
        if query(11, None, 0, data, ct.sizeof(data)) != 0:
            return {**sample, "state": "unavailable"}
        current = [row.current for row in data if 0 < row.current < 20_000]
        maximum = [row.max for row in data if 0 < row.max < 20_000]
        return {**sample, "state": "ok" if current else "unavailable", "count": len(current),
                "current_mhz": round(sum(current) / len(current)) if current else None,
                "max_mhz": max(maximum) if maximum else None}
    except (OSError, AttributeError):
        return {**sample, "state": "unavailable"}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--diagnose", action="store_true", help="bypass the shared cache and include raw vendor stdout/stderr locally")
    parser.add_argument("--clocks", action="store_true", help="include independent display-only NVIDIA clock readings")
    args = parser.parse_args()
    trace = [] if args.diagnose else None
    result = public(collect_gpu(trace=trace))
    if args.clocks:
        result["cpu_clock"] = cpu_clock_sample()
        env = nvidia_env()
        exe = nvidia_smi(env)
        result["clock_sample"] = (clock_sample(Smi(exe, env, trace)) if exe else
                                  {"state": "not_found", "at": time.time(), "devices": {}})
    if trace is not None:
        result["commands"] = trace
    print(json.dumps(result, ensure_ascii=True))


if __name__ == "__main__":
    main()
