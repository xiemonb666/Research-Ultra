"""Host probes and lifetimes for processes started by this scheduler, not ambient jobs."""

import ctypes as ct
import os
import signal
import subprocess
import sys
import time
from pathlib import Path


MIB = 1024**2
CREATE_NEW_PROCESS_GROUP = getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)


if os.name == "nt":
    from ctypes import wintypes as win

    class BasicLimit(ct.Structure):
        _fields_ = [("process_time", ct.c_int64), ("job_time", ct.c_int64), ("flags", win.DWORD),
                    ("min_ws", ct.c_size_t), ("max_ws", ct.c_size_t), ("active_limit", win.DWORD),
                    ("affinity", ct.c_size_t), ("priority", win.DWORD), ("scheduling", win.DWORD)]

    class IoCounters(ct.Structure):
        _fields_ = [(name, ct.c_uint64) for name in ("read_ops", "write_ops", "other_ops", "read_bytes", "write_bytes", "other_bytes")]

    class ExtendedLimit(ct.Structure):
        _fields_ = [("basic", BasicLimit), ("io", IoCounters), ("process_limit", ct.c_size_t),
                    ("job_limit", ct.c_size_t), ("peak_process", ct.c_size_t), ("peak_job", ct.c_size_t)]

    class BasicAccounting(ct.Structure):
        _fields_ = [("user", ct.c_int64), ("kernel", ct.c_int64), ("period_user", ct.c_int64), ("period_kernel", ct.c_int64),
                    ("faults", win.DWORD), ("total", win.DWORD), ("active", win.DWORD), ("terminated", win.DWORD)]

    class MemoryStatus(ct.Structure):
        _fields_ = [("size", win.DWORD), ("load", win.DWORD), *[(name, ct.c_uint64) for name in
                    ("total", "available", "total_page", "available_page", "total_virtual", "available_virtual", "extended")]]

    _kernel = ct.WinDLL("kernel32", use_last_error=True)

    def winfn(name, result, *args):
        func = getattr(_kernel, name)
        func.restype = result
        func.argtypes = args
        return func

    _memory = winfn("GlobalMemoryStatusEx", win.BOOL, ct.POINTER(MemoryStatus))
    _new_job = winfn("CreateJobObjectW", win.HANDLE, ct.c_void_p, win.LPCWSTR)
    _set_job = winfn("SetInformationJobObject", win.BOOL, win.HANDLE, ct.c_int, ct.c_void_p, win.DWORD)
    _assign_job = winfn("AssignProcessToJobObject", win.BOOL, win.HANDLE, win.HANDLE)
    _query_job = winfn("QueryInformationJobObject", win.BOOL, win.HANDLE, ct.c_int, ct.c_void_p, win.DWORD, ct.c_void_p)
    _kill_job = winfn("TerminateJobObject", win.BOOL, win.HANDLE, win.UINT)
    _close = winfn("CloseHandle", win.BOOL, win.HANDLE)
    _open_process = winfn("OpenProcess", win.HANDLE, win.DWORD, win.BOOL, win.DWORD)
    _in_job = winfn("IsProcessInJob", win.BOOL, win.HANDLE, win.HANDLE, ct.POINTER(win.BOOL))
    _process_times = winfn("GetProcessTimes", win.BOOL, win.HANDLE, *([ct.POINTER(win.FILETIME)] * 4))
    _process_image = winfn("QueryFullProcessImageNameW", win.BOOL, win.HANDLE, win.DWORD, win.LPWSTR, ct.POINTER(win.DWORD))
    _package_family = winfn("GetPackageFamilyName", win.LONG, win.HANDLE, ct.POINTER(win.UINT), win.LPWSTR)
    _windows_dir = winfn("GetSystemWindowsDirectoryW", win.UINT, win.LPWSTR, win.UINT)
    _UNIX_EPOCH = 116444736000000000  # 100 ns ticks since 1601

    def checked(result):
        if not result:
            raise ct.WinError(ct.get_last_error())
        return result

    class JobObject:
        def __init__(self):
            self.handle = checked(_new_job(None, None))
            limit = ExtendedLimit()
            limit.basic.flags = 0x2000  # JOB_OBJECT_LIMIT_KILL_ON_JOB_CLOSE; do not allow breakaway.
            try:
                checked(_set_job(self.handle, 9, ct.byref(limit), ct.sizeof(limit)))
            except BaseException:
                self.close()
                raise

        def assign(self, child):
            # The owned CPython Popen process handle is already open: never resolve a reused PID.
            checked(_assign_job(self.handle, int(child._handle)))

        def measure(self):
            usage = BasicAccounting()
            limits = ExtendedLimit()
            checked(_query_job(self.handle, 1, ct.byref(usage), ct.sizeof(usage), None))
            checked(_query_job(self.handle, 9, ct.byref(limits), ct.sizeof(limits), None))
            return usage.active, (usage.user + usage.kernel) / 10_000_000, limits.peak_job / MIB

        def kill(self):
            checked(_kill_job(self.handle, 1))

        def close(self):
            _close(self.handle)


def system_windows_directory():
    if os.name == "nt":
        path = ct.create_unicode_buffer(260)
        if 0 < _windows_dir(path, len(path)) < len(path):
            return path.value
    return None


def process_identity(pid, *, image=False, job=None):
    """Read liveness and creation identity without signaling a telemetry PID."""
    if os.name == "nt":
        handle = _open_process(0x1000, False, pid)  # PROCESS_QUERY_LIMITED_INFORMATION
        if not handle:
            return ("gone" if ct.get_last_error() == 87 else "unknown"), None, None, None
        try:
            created, exited, kernel, user = (win.FILETIME() for _ in range(4))
            if not _process_times(handle, ct.byref(created), ct.byref(exited), ct.byref(kernel), ct.byref(user)):
                return "unknown", None, None, None
            stamp = ((created.dwHighDateTime << 32) | created.dwLowDateTime) - _UNIX_EPOCH
            if exited.dwHighDateTime or exited.dwLowDateTime:
                return "gone", stamp, None, None
            if job is not None:
                member = win.BOOL()
                if not _in_job(handle, job, ct.byref(member)) or not member.value:
                    return "unknown", None, None, None
            path, family = None, None
            if image:
                buf = ct.create_unicode_buffer(32768)
                size = win.DWORD(len(buf))
                if _process_image(handle, 0, buf, ct.byref(size)):
                    path = buf.value
                    if os.path.basename(path).casefold() == "windowsterminal.exe":
                        size = win.UINT(len(buf))
                        if _package_family(handle, ct.byref(size), buf) == 0:
                            family = buf.value
            return "live", stamp, path, family
        finally:
            _close(handle)
    if sys.platform == "linux":
        try:
            fields = Path(f"/proc/{pid}/stat").read_bytes().rsplit(b")", 1)[1].split()
            return ("gone" if fields[0] in (b"Z", b"X") else "live"), int(fields[19]), None, None
        except FileNotFoundError:
            if Path("/proc/self/stat").is_file():
                return "gone", None, None, None
        except (OSError, ValueError, IndexError):
            pass
    return "unknown", None, None, None


def host_capacity():
    cpu = getattr(os, "process_cpu_count", os.cpu_count)() or 1
    total, free = None, None
    if os.name == "nt":
        status = MemoryStatus()
        status.size = ct.sizeof(status)
        if _memory(ct.byref(status)):
            total, free = status.total // MIB, status.available // MIB
    elif sys.platform == "linux":
        try:
            with open("/proc/meminfo", encoding="ascii") as stream:
                memory = {parts[0]: int(parts[1]) // 1024 for line in stream if (parts := line.split())
                          and parts[0] in ("MemTotal:", "MemAvailable:")}
            total, free = memory.get("MemTotal:"), memory.get("MemAvailable:")
        except (OSError, ValueError):
            pass
    elif sys.platform == "darwin":
        try:
            total = int(subprocess.check_output(["/usr/sbin/sysctl", "-n", "hw.memsize"], timeout=1)) // MIB
        except (OSError, ValueError, subprocess.SubprocessError):
            pass
    return {"cpu": cpu, "ram_total_mib": total, "ram_available_mib": free}


def boot_payload(argv):
    """Start only after the supervising parent has assigned this bootstrap to its Job Object."""
    if sys.stdin.buffer.read(1) != b"1":
        return 125
    try:
        return subprocess.call(argv, stdin=subprocess.DEVNULL)
    except OSError:
        return 126


class Child:
    def __init__(self, argv, cwd, env, stdout, stderr):
        self.job = JobObject() if os.name == "nt" else None
        self.proc = None
        try:
            if self.job is not None:
                call = [sys.executable, "-B", str(Path(__file__).resolve()), "--contained", *argv]
                self.proc = subprocess.Popen(call, cwd=cwd, env=env, stdin=subprocess.PIPE, stdout=stdout, stderr=stderr,
                                             creationflags=CREATE_NEW_PROCESS_GROUP)
                self.job.assign(self.proc)
                try:
                    self.proc.stdin.write(b"1")
                finally:
                    self.proc.stdin.close()
            else:
                self.proc = subprocess.Popen(argv, cwd=cwd, env=env, stdin=subprocess.DEVNULL,
                                             stdout=stdout, stderr=stderr, start_new_session=True)
        except BaseException:
            if self.proc is not None:
                if self.proc.stdin is not None:
                    self.proc.stdin.close()
                self.proc.kill()
                self.proc.wait()
            if self.job is not None:
                self.job.close()
            raise

    def sample(self):
        if self.job is None:
            return {}
        _, cpu, peak = self.job.measure()
        return {"cpu_s": round(cpu, 4), "peak_commit_mib": round(peak, 2)}

    def drained(self):
        if self.proc.poll() is None:
            return False
        if self.job is not None:
            return self.job.measure()[0] == 0
        try:
            os.killpg(self.proc.pid, 0)
        except ProcessLookupError:
            return True
        return False

    def own_pid(self, pid, created):
        if created is None:
            return False
        if self.job is not None:
            state, stamp, _, _ = process_identity(pid, job=self.job.handle)
            return state == "live" and stamp == created
        try:
            if os.getpgid(pid) != self.proc.pid:
                return False
        except OSError:
            return False
        state, stamp, _, _ = process_identity(pid)
        return state == "live" and stamp == created

    def stop(self):
        if self.job is not None:
            self.job.kill()
        elif self.proc.poll() is None:
            try:
                os.killpg(self.proc.pid, signal.SIGKILL)
            except ProcessLookupError:
                pass
        # If a POSIX leader already died, do not signal a potentially reused group ID.
        deadline = time.monotonic() + 2
        while not self.drained() and time.monotonic() < deadline:
            time.sleep(.02)
        return self.drained()

    def close(self):
        if self.job is not None:
            self.job.close()


if __name__ == "__main__":
    if sys.argv[1:2] != ["--contained"] or len(sys.argv) < 3:
        raise SystemExit(2)
    raise SystemExit(boot_payload(sys.argv[2:]))
