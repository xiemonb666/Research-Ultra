"""Run one trusted command in a clean Git checkout and record durable evidence."""

import argparse
import hashlib
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import time
from contextlib import ExitStack, closing, contextmanager
from pathlib import Path

from gpu_telemetry import GPU_ID, MAX_AGE_S, admission_devices, age, collect_gpu
from task_process import Child
from task_schedule import GPU_LOAD, GPU_TELEMETRY, gpu_blocker

RUNTIME_ENV = frozenset({
    "PATH", "PATHEXT", "SYSTEMROOT", "WINDIR", "SYSTEMDRIVE", "COMSPEC", "TEMP", "TMP", "TMPDIR",
    "LANG", "LC_ALL", "LC_CTYPE", "TZ", "NUMBER_OF_PROCESSORS", "PROCESSOR_ARCHITECTURE",
})
RUN_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,71}\Z")


class RunError(ValueError):
    pass


def sha256(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream, "sha256").hexdigest()


def atomic_json(path, fields):
    temporary = path.with_suffix(".tmp")
    with temporary.open("x", encoding="utf-8", newline="\n") as stream:
        json.dump(fields, stream, ensure_ascii=False, indent=2, allow_nan=False)
        stream.write("\n")
        stream.flush()
        os.fsync(stream.fileno())
    temporary.replace(path)


def git(root, *args):
    result = subprocess.run(["git", "--no-optional-locks", "-C", str(root), *args],
                            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, check=False, timeout=10)
    if result.returncode:
        raise RunError(f"Git {args[0]} failed in the execution checkout")
    return result.stdout


def git_status(root):
    return git(root, "status", "--porcelain=v1", "-z", "--untracked-files=all")


def local_file(root, name):
    rel = Path(name)
    if rel.anchor or not rel.parts or ".." in rel.parts or any(":" in part for part in rel.parts):
        raise RunError("declared paths must be relative files inside the checkout")
    target = root / rel
    if any(p.is_symlink() or p.is_junction() for p in (target, *target.parents) if p.is_relative_to(root) and p != root):
        raise RunError("declared input or artifact traverses a symbolic link or junction")
    target = target.resolve()
    if not target.is_relative_to(root) or any(part.casefold() == ".git" for part in target.relative_to(root).parts):
        raise RunError("declared path resolves outside the data/code checkout")
    return rel.as_posix(), target


def declared(root, names, must_exist):
    files = dict(local_file(root, name) for name in names)
    if len(set(files.values())) != len(names):
        raise RunError("duplicate declared path")
    for target in files.values():
        if must_exist and not target.is_file():
            raise RunError("declared input is missing or is not a regular file")
        if not must_exist and target.exists():
            raise RunError("declared artifacts must not already exist before the run")
    return files


@contextmanager
def exclusive_lease(folder, name):
    if folder.resolve() != folder or folder.is_junction():
        raise RunError("GPU lease directory is redirected")
    folder.mkdir(exist_ok=True)
    lock_path = folder / name
    if lock_path.resolve() != lock_path:
        raise RunError("GPU lease file is redirected")
    with closing(sqlite3.connect(lock_path, timeout=0)) as lock:
        try:
            lock.execute("BEGIN EXCLUSIVE")
        except sqlite3.OperationalError as exc:
            raise RunError("GPU lease is busy or unavailable; no process started") from exc
        yield


@contextmanager
def gpu_lease(uuid, index):
    if not GPU_ID.fullmatch(uuid) or type(index) is not int or not 0 <= index < 2**32:
        raise RunError("GPU lease requires a valid physical UUID and driver index")
    # An installed release snapshot and its live profile share the old runner's lock.
    module = Path(__file__).resolve().parent
    release = module.parents[2]
    if release.parent.name == "versions" and (release / "integrity.json").is_file():
        module = release.parent.parent / "omp" / "agent" / "research-ultra"
    # The on-disk file is not a reservation. The legacy index transaction also excludes older runners.
    station = Path.home().resolve() / ".research-ultra-workstation"
    with (exclusive_lease(station, uuid.lower() + ".sqlite"),
          exclusive_lease(module / "leases", f"gpu-{index}.sqlite")):
        yield


def run_command(argv, cwd, env, timeout, stdout, stderr):
    child = Child(argv, cwd, env, stdout, stderr)
    deadline = time.monotonic() + timeout
    try:
        try:
            while True:
                code = child.proc.poll()
                if child.drained():
                    return code, "succeeded" if code == 0 else "failed", None
                if code not in (None, 0):
                    status = "failed"
                    break
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    status = "timeout"
                    break
                if code is not None:
                    time.sleep(min(.02, remaining))
                else:
                    try:
                        child.proc.wait(timeout=min(.1, remaining))
                    except subprocess.TimeoutExpired:
                        pass
        except KeyboardInterrupt:
            status = "interrupted"
        except BaseException:
            child.stop()
            raise
        drained = child.stop()
        return child.proc.poll(), status if drained else "uncertain", "owned-tree-stopped" if drained else "unconfirmed"
    finally:
        child.close()


def execute(args):
    if not RUN_ID.fullmatch(args.id):
        raise RunError("run id must be 1–72 letters, digits, dashes or underscores")
    if not 0 <= args.seed < 2**32 or not 0 < args.timeout <= 7 * 86400:
        raise RunError("seed must be uint32, timeout must be 1 to 604800 seconds")
    if args.gpu is not None and not 0 <= args.gpu <= 255:
        raise RunError("GPU device must be a numeric index from 0 to 255")
    argv = args.command[1:] if args.command[:1] == ["--"] else args.command
    if not argv:
        raise RunError("supply a trusted executable after --")
    token = os.environ.get("PIXEL_API_KEY")
    if token and any(token in arg for arg in argv):
        raise RunError("command arguments contain the installed provider credential; no process started")
    root = args.workspace.resolve(strict=True)
    git_root = Path(os.fsdecode(git(root, "rev-parse", "--show-toplevel").strip())).resolve()
    if root != git_root:
        raise RunError("workspace must be the Git checkout root")
    head = git(root, "rev-parse", "--verify", "HEAD").decode().strip()
    if git_status(root):
        raise RunError("checkout starts dirty (including non-ignored untracked files)")
    out = args.out.resolve()
    if out.is_relative_to(root):
        raise RunError("evidence output must be outside the execution checkout")
    inputs = declared(root, args.input, True)
    outputs = declared(root, args.artifact, False)
    input_hashes = {name: sha256(target) for name, target in inputs.items()}
    executable = shutil.which(argv[0])
    if not executable or (os.name == "nt" and Path(executable).suffix.lower() in {".bat", ".cmd"}):
        raise RunError("trusted executable not found or is a Windows shell script; call its interpreter explicitly")
    argv = [str(Path(executable).resolve()), *argv[1:]]
    env = {key: value for key, value in os.environ.items() if key.upper() in RUNTIME_ENV}
    env.update(OMP_RESEARCH_SEED=str(args.seed), PYTHONHASHSEED=str(args.seed), PYTHONIOENCODING="utf-8", CUDA_VISIBLE_DEVICES="")
    with ExitStack() as leases:
        gpu_uuid = None
        frame = None
        if args.gpu is not None:
            gpu_uuid = next((uuid for uuid, device in admission_devices(collect_gpu()).items() if device["index"] == args.gpu), None)
            if gpu_uuid is None:
                raise RunError(GPU_TELEMETRY)
            leases.enter_context(gpu_lease(gpu_uuid, args.gpu))
            frame = collect_gpu(fresh=True)
            device = admission_devices(frame).get(gpu_uuid)
            if device is None or device["index"] != args.gpu:
                raise RunError(GPU_TELEMETRY)
            reason = gpu_blocker(device)
            if reason or device["free_mib"] < 1:
                raise RunError(reason or GPU_LOAD)
            env["CUDA_VISIBLE_DEVICES"] = "GPU-" + gpu_uuid[4:]
        folder = out / args.id
        folder.mkdir(parents=True, exist_ok=False)
        spec_path = folder / "spec.json"
        atomic_json(spec_path, {
            "schema": 1, "id": args.id, "workspace": str(root), "head": head, "clean_before": True,
            "seed": args.seed, "timeout_seconds": args.timeout, "gpu": args.gpu, "argv": argv,
            **({"gpu_uuid": gpu_uuid, "gpu_sample": frame["id"]} if gpu_uuid else {}),
            "input_sha256": input_hashes, "required_artifacts": sorted(outputs),
            "platform": sys.platform, "runner_python": sys.version.split()[0], "started_at_unix_ns": time.time_ns(),
        })
        spec_digest = sha256(spec_path)
        start = time.monotonic()
        stdout_path, stderr_path = folder / "stdout.log", folder / "stderr.log"
        with stdout_path.open("xb") as stdout, stderr_path.open("xb") as stderr:
            try:
                if frame is not None and age(frame) >= MAX_AGE_S:
                    raise RunError(GPU_TELEMETRY)
                code, status, cleanup = run_command(argv, root, env, args.timeout, stdout, stderr)
            except OSError:
                code, status, cleanup = None, "launch_failed", None
        checkout_changed = False
        changed_inputs = []
        try:
            # Parse raw Git paths, never quoted status text. Any tracked change is disqualifying.
            remaining = set(git_status(root).rstrip(b"\0").split(b"\0")) - {b""}
            allowed = {b"?? " + name.encode("utf-8") for name in outputs}
            checkout_changed = bool(remaining - allowed) or git(root, "rev-parse", "HEAD").decode().strip() != head
            for name, expected in input_hashes.items():
                _, current = local_file(root, name)
                if not current.is_file() or sha256(current) != expected:
                    changed_inputs.append(name)
        except (RunError, OSError, subprocess.TimeoutExpired):
            checkout_changed = True
        artifacts, missing = {}, []
        for name, original in outputs.items():
            try:
                _, target = local_file(root, name)
                if target != original or not target.is_file():
                    missing.append(name)
                    continue
                archived = folder / "artifacts" / Path(name)
                archived.parent.mkdir(parents=True, exist_ok=True)
                shutil.copyfile(target, archived)
                artifacts[name] = {"sha256": sha256(archived), "bytes": archived.stat().st_size}
            except (RunError, OSError):
                missing.append(name)
        if status == "succeeded" and (checkout_changed or changed_inputs or missing):
            status = "invalid_evidence"
        record = {
            "status": status, "id": args.id, "head": head, "seed": args.seed, "exit_code": code,
            "spec_sha256": spec_digest,
            "elapsed_seconds": round(time.monotonic() - start, 3), "timeout_cleanup": cleanup,
            "checkout_changed": checkout_changed, "changed_inputs": changed_inputs, "missing_artifacts": missing,
            "artifacts": artifacts, "stdout_sha256": sha256(stdout_path), "stderr_sha256": sha256(stderr_path),
        }
        atomic_json(folder / "result.json", record)
        return record


def verify_receipt(directory):
    """Validate a stopped run's archived bytes without invoking its command or opening its checkout."""
    folder = directory.resolve(strict=True)
    _, spec_path = local_file(folder, "spec.json")
    _, result_path = local_file(folder, "result.json")
    if not spec_path.is_file() or not result_path.is_file():
        return {"status": "incomplete_receipt", "integrity_verified": False}
    spec_bytes = spec_path.read_bytes()
    spec = json.loads(spec_bytes)
    result = json.loads(result_path.read_bytes())
    ident = spec["id"]
    if spec["schema"] != 1 or not RUN_ID.fullmatch(ident) or any(result[key] != spec[key] for key in ("id", "head", "seed")):
        raise RunError("spec and result do not identify the same run")
    seal = result.get("spec_sha256")
    if seal is not None and seal != hashlib.sha256(spec_bytes).hexdigest():
        raise RunError("spec fingerprint mismatch")
    if result["status"] != "succeeded":
        return {"id": ident, "status": "run_not_successful", "integrity_verified": False}
    if (type(result["exit_code"]) is not int or result["exit_code"] != 0 or spec["clean_before"] is not True
            or result["checkout_changed"] is not False or result["changed_inputs"] or result["missing_artifacts"]):
        raise RunError("success receipt conflicts with run state")

    artifacts = result["artifacts"]
    required = spec["required_artifacts"]
    if (not isinstance(required, list) or not isinstance(artifacts, dict)
            or len(required) != len(artifacts) or set(required) != artifacts.keys()):
        raise RunError("declared artifact inventory mismatch")
    for stream in ("stdout", "stderr"):
        _, target = local_file(folder, stream + ".log")
        if not target.is_file() or sha256(target) != result[stream + "_sha256"]:
            raise RunError("archived log fingerprint mismatch")
    for name, expected in artifacts.items():
        canonical, target = local_file(folder, "artifacts/" + name)
        if canonical != "artifacts/" + name or not target.is_file() or target.stat().st_size != expected["bytes"]:
            raise RunError("archived artifact missing or changed")
        if sha256(target) != expected["sha256"]:
            raise RunError("archived artifact fingerprint mismatch")
    return {"id": ident, "status": "verified" if seal is not None else "legacy_unsealed",
            "integrity_verified": seal is not None, "checked_artifacts": len(artifacts)}


def main(argv=None):
    argv = sys.argv[1:] if argv is None else argv
    if argv[:1] == ["verify"]:
        verifier = argparse.ArgumentParser(prog="run.py verify", description="Verify a run receipt without rerunning it.")
        verifier.add_argument("directory", type=Path)
        args = verifier.parse_args(argv[1:])
        try:
            report = verify_receipt(args.directory)
        except (OSError, ValueError, TypeError, KeyError, AttributeError) as error:
            reason = str(error) if isinstance(error, RunError) else "unreadable or malformed receipt"
            print(json.dumps({"status": "invalid_receipt", "integrity_verified": False, "reason": reason}))
            return 2
        print(json.dumps(report))
        return 0 if report["integrity_verified"] else 1
    parser = argparse.ArgumentParser(description=__doc__, epilog="Read-only receipt check: run.py verify <directory>")
    parser.add_argument("--workspace", required=True, type=Path)
    parser.add_argument("--out", required=True, type=Path)
    parser.add_argument("--id", required=True)
    parser.add_argument("--seed", required=True, type=int)
    parser.add_argument("--timeout", required=True, type=int)
    parser.add_argument("--input", action="append", default=[])
    parser.add_argument("--artifact", action="append", default=[])
    parser.add_argument("--gpu", type=int)
    parser.add_argument("command", nargs=argparse.REMAINDER)
    try:
        record = execute(parser.parse_args(argv))
    except (RunError, OSError, RuntimeError, subprocess.TimeoutExpired, sqlite3.Error) as exc:
        print(json.dumps({"status": "refused", "reason": str(exc)}, ensure_ascii=False))
        return 2
    print(json.dumps(record, ensure_ascii=False))
    return 0 if record["status"] == "succeeded" else 1


if __name__ == "__main__":
    raise SystemExit(main())
