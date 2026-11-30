"""Install and launch a versioned Research Ultra profile without importing personal OMP data."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import zipfile
from contextlib import closing
from pathlib import Path, PurePosixPath

SOURCE = Path(__file__).resolve().parent
VERSION = re.compile(r"[0-9]+\.[0-9]+\.[0-9]+(?:-[a-z0-9.-]+)?\Z")
FIXED_EXPORT = (".gitignore", "release.json", "research_ultra.py", "README.md", "CLM-STUDY.md", "CHANGELOG.md",
                "tests/test_release.py", "tests/verify_clm.ts", "assets/harness.yml", "assets/models.example.yml")
PUBLIC_EXTRAS = ("CONTEXT-BUDGET.md", "READINESS.md", "MANUAL.zh-CN.md", "tests/verify_rollover.ts",
                 "CONTROL-CENTER.zh-CN.md", "TASKS.zh-CN.md", "tests/verify_control_center.py", "tests/control_center_probe.ts",
                 "tests/verify_workstation_queue.py",
                 "tests/test_control_center.ts", "tests/test_tasks.py", "tests/task_payload.py",
                 "tests/test_control_center_journal.ts", "tests/test_control_center_research.ts", "tests/test_control_center_todo.ts",
                 "tests/verify_unified_todo.py", "tests/test_control_center_organization.ts", "tests/test_research_mail.py",
                 "tests/verify_native_todo_gate.py", "tests/verify_research_coordination.py",
                 "GPU-TELEMETRY.zh-CN.md", "tests/test_gpu_telemetry.py",
                 "tests/verify_context_view.ts", "tests/verify_context_view.py", "tests/verify_revision_refetch.ts",
                 "tests/verify_revision_refetch.py", "studies/revision-refetch/PLAN.md", "studies/revision-refetch/RESULTS.json",
                 "studies/online-context/README.md", "studies/online-context/PLAN.md", "studies/online-context/HANDOFF.md",
                 "studies/online-context/FILIP.md", "studies/online-context/evidence.py", "studies/online-context/working_context.mjs",
                 "studies/online-context/longley.txt", "studies/online-context/admissions.txt", "studies/online-context/filip.txt",
                 "studies/online-context/RESULTS.json", "studies/native-rollover/README.md",
                 "studies/native-rollover/PLAN.md", "studies/native-rollover/RESULTS.json",
                 "studies/native-rollover/checkpoint.ts", "studies/native-rollover/evidence.py",
                 "studies/production-optimization/PLAN.zh-CN.md", "tests/verify_carry.ts", "tests/verify_carry.py",
                 "tests/verify_live_views.ts", "tests/verify_live_views.py",
                 "studies/context-research/PLAN.md", "studies/context-research/HARNESS-RESULTS.json",
                 "studies/context-research/CLM-RESULTS.json", "studies/context-research/holdout.py",
                 "studies/context-research/holdout_native.ts", "studies/long-horizon/PLAN.md",
                 "studies/long-horizon/RESULTS.json", "studies/long-horizon/trajectory.py", "studies/long-horizon/trajectory.ts",
                 "studies/long-horizon/CONTINUATION-RESULTS.json",
                 "studies/production-optimization/filip-live-result-0.1.9.json",
                 "studies/production-optimization/pontius-harness-result-0.1.9.json")
PUBLIC_EXTRAS += ("ARCHITECTURE.zh-CN.md", "HISTORY.zh-CN.md", "RELEASE-VALIDATION.zh-CN.md", "tests/test_research_project.py",
                  "tests/verify_research_project.py", "tests/verify_knowledge_science.py", "SCIENTIFIC-DISCOVERY.zh-CN.md", "RU-SKB.zh-CN.md", "LICENSE")
PUBLIC_EXTRAS += ("studies/core-mechanisms/influence_worker.py", "studies/core-mechanisms/influence_study.py",
                  "studies/core-mechanisms/transfer_study.py")
PUBLIC_EXTRAS += ("COLLABORATION-IMPACT.zh-CN.md", "tests/test_research_network.py", "tests/test_research_impact.py",
                  "tests/verify_cross_session.py", "tests/verify_network_depth.py", "assets/docs/control-center-network.png")
PUBLIC_EXTRAS += ("RPG-RKG.zh-CN.md", "tests/test_research_assets.py", "tests/test_research_principles.py",
                  "tests/test_research_graph.py", "tests/test_graph_evidence.py", "tests/test_asset_migration.py",
                  "tests/verify_research_assets.py", "tests/verify_research_assets_live.py", "tests/measure_research_assets.py")
PUBLIC_EXTRAS += ("tests/test_experiment_modes.py", "tests/test_research_goals.py", "tests/test_research_behavior.py")
PUBLIC_EXTRAS += ("tests/test_control_center_training.ts", "tests/test_research_assets_policy.ts", "tests/test_behavior_runtime.ts")


class ReleaseError(Exception):
    pass


def read_json(file):
    return json.loads(file.read_text(encoding="utf-8"))


def regular(root, name):
    target = root / name
    if target.resolve() != target or (target.exists() and not target.is_file()):
        raise ReleaseError(f"Non-regular or redirected managed path: {name}")
    return target


def release(root):
    metadata = read_json(regular(root, "release.json"))
    version, omp, assets = (metadata[k] for k in ("id", "omp", "assets"))
    if not VERSION.fullmatch(version) or not VERSION.fullmatch(omp) or not isinstance(assets, list) or not assets:
        raise ReleaseError("Invalid release manifest")
    extras = metadata.get("extras", [])
    if (not isinstance(extras, list) or any(name not in PUBLIC_EXTRAS for name in extras)
            or len(set(extras)) != len(extras)):
        raise ReleaseError("Invalid extra release file inventory")
    for name in assets:
        item = PurePosixPath(name)
        if (name != item.as_posix() or item.is_absolute() or ".." in item.parts or "\\" in name or ":" in name
                or not (name == "WATCHDOG.yml" or len(item.parts) >= 2 and item.parts[0] in {"agents", "skills", "research-ultra"})):
            raise ReleaseError("Invalid managed resource path")
    if len(set(n.casefold() for n in assets)) != len(assets):
        raise ReleaseError("Duplicate managed resource")
    return metadata


def export_names(metadata):
    return (*FIXED_EXPORT, *metadata.get("extras", []), *(f"assets/agent/{p}" for p in metadata["assets"]))


def digest(data):
    return hashlib.sha256(data).hexdigest()


def bundle(root, metadata):
    return {name: regular(root, name).read_bytes() for name in export_names(metadata)}


def atomic(file, data):
    file.parent.mkdir(parents=True, exist_ok=True)
    fd, temporary = tempfile.mkstemp(prefix=".ru-", dir=file.parent)
    try:
        with os.fdopen(fd, "wb") as stream:
            stream.write(data)
            stream.flush()
            os.fsync(stream.fileno())
        os.replace(temporary, file)
    finally:
        Path(temporary).unlink(missing_ok=True)


def save_state(root, state):
    atomic(regular(root, "state.json"), (json.dumps(state, sort_keys=True) + "\n").encode())


def store_release(root, source):
    metadata = release(source)
    files = bundle(source, metadata)
    manifest = {name: digest(data) for name, data in files.items()}
    destination = root / "versions" / metadata["id"]
    if destination.exists():
        if verified_release(root, metadata["id"])[1] != manifest:
            raise ReleaseError("Release ID already identifies different bytes; bump release.json id")
        return metadata
    destination.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix=".release-", dir=destination.parent) as directory:
        staged = Path(directory) / "release"
        for name, data in files.items():
            target = staged / name
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(data)
        (staged / "integrity.json").write_text(json.dumps(manifest, sort_keys=True), encoding="utf-8")
        staged.rename(destination)
    return metadata


def verified_release(root, ident):
    if not VERSION.fullmatch(ident):
        raise ReleaseError("Invalid installed version")
    base = root / "versions" / ident
    if base.resolve() != base:
        raise ReleaseError("Redirected release directory")
    metadata = release(base)
    manifest = read_json(regular(base, "integrity.json"))
    if ident != metadata["id"] or set(manifest) != set(export_names(metadata)):
        raise ReleaseError("Invalid installed release inventory")
    for name, expected in manifest.items():
        if digest(regular(base, name).read_bytes()) != expected:
            raise ReleaseError(f"Installed release integrity mismatch: {name}")
    return base, manifest


def managed(root, ident):
    if ident is None:
        return {}
    base, manifest = verified_release(root, ident)
    prefix = "assets/agent/"
    return {name.removeprefix(prefix): (base / name, sha) for name, sha in manifest.items() if name.startswith(prefix)}


def profile(root):
    directory = root / "omp" / "agent"
    if directory.resolve() != directory:
        raise ReleaseError("Private profile is redirected")
    return directory


def apply_transition(root, old, new, *, write):
    before, after = managed(root, old), managed(root, new)
    directory = profile(root)
    changes = []
    for name in sorted(before.keys() | after.keys()):
        target = regular(directory, name)
        existing = digest(target.read_bytes()) if target.exists() else None
        old_hash = before[name][1] if name in before else None
        new_hash = after[name][1] if name in after else None
        if existing != old_hash and (not write or existing != new_hash):
            raise ReleaseError(f"Managed file drift: {name}; preserve it separately and restore the release copy first")
        if existing != new_hash:
            changes.append((target, after[name][0] if name in after else None))
    if write:
        for target, source in changes:
            if source is None:
                target.unlink()
            else:
                atomic(target, source.read_bytes())


def state_at(root, *, recover=True):
    file = regular(root, "state.json")
    state = read_json(file) if file.exists() else {"active": None, "previous": None}
    if "pending" in state:
        if not recover:
            raise ReleaseError("An activation was interrupted; run status to recover it before auditing")
        apply_transition(root, state["active"], state["pending"], write=True)
        state = {"active": state["pending"], "previous": state["active"]}
        save_state(root, state)
    return state


def switch(root, state, ident):
    if state["active"] == ident:
        apply_transition(root, ident, ident, write=False)
        return state
    apply_transition(root, state["active"], ident, write=False)
    save_state(root, {**state, "pending": ident})
    return state_at(root)


def omp_binary(required):
    executable = shutil.which("omp")
    if not executable or (os.name == "nt" and Path(executable).suffix.lower() != ".exe"):
        raise ReleaseError("Install native OMP on PATH first (omp.exe on Windows)")
    proc = subprocess.run([executable, "--version"], capture_output=True, text=True, timeout=10, check=True)
    if not re.search(rf"(?<![0-9.]){re.escape(required)}(?![0-9.\w-])", proc.stdout.strip()):
        raise ReleaseError(f"This release requires OMP {required}")
    return executable


def environment(root):
    env = dict(os.environ)
    for name in ("PI_PROFILE", "PI_CONFIG_FILES", "OMP_AUTH_BROKER_URL", "OMP_AUTH_BROKER_TOKEN", "OMP_CLM_MANIFEST",
                 "OMP_RESEARCH_CARRY_PLAN"):
        env.pop(name, None)
    try:
        config_dir = os.path.relpath(root / "omp", Path.home())
    except ValueError as exc:
        raise ReleaseError("The private profile root must be on the home volume for this OMP version") from exc
    env.update(OMP_PROFILE="default", PI_CONFIG_DIR=config_dir, PI_CODING_AGENT_DIR=str(profile(root)))
    for name, folder in (("XDG_CONFIG_HOME", "xdg-config"), ("XDG_DATA_HOME", "xdg-data"),
                         ("XDG_STATE_HOME", "xdg-state"), ("XDG_CACHE_HOME", "xdg-cache")):
        env[name] = str(root / folder)
    # Match getStatsDbPath() in OMP 19.2.0, with the private XDG path selected only if present.
    xdg_data = root / "xdg-data" / "omp"
    data_root = xdg_data if sys.platform in ("linux", "darwin") and xdg_data.exists() else root / "omp"
    env["OMP_RESEARCH_STATS_DB"] = str(regular(root, (data_root / "stats.db").relative_to(root)))
    return env


def install(root, source):
    metadata = release(source)
    environment(root)  # refuse a root the pinned OMP cannot isolate before installing files
    omp_binary(metadata["omp"])
    store_release(root, source)
    result = switch(root, state_at(root), metadata["id"])
    directory = profile(root)
    if not any((directory / n).exists() for n in ("models.yml", "models.yaml", "models.json")):
        seed, _ = verified_release(root, metadata["id"])
        atomic(regular(directory, "models.yml"), (seed / "assets" / "models.example.yml").read_bytes())
    return result


def project_root(cwd):
    current = cwd.resolve(strict=True)
    if (current / ".ru-tasks" / "state.sqlite").exists():
        return current
    for parent in (current, *current.parents[:11]):
        marker = parent / ".git"
        if not marker.is_symlink() and (marker.is_dir() or marker.is_file()):
            return parent
    return current


def impact_file(root, project):
    scope = digest(os.path.normcase(str(project)).encode("utf-8"))[:32]
    return regular(root, f"impact-{scope}.sqlite")


def asset_authority_present(registry, ledger):
    if ledger.is_file():
        return True
    if not registry.is_file():
        return False
    try:
        with closing(sqlite3.connect(registry.as_uri() + "?mode=ro", uri=True, timeout=2)) as db:
            exists = db.execute("SELECT 1 FROM sqlite_schema WHERE name='asset_authorities' AND type='table'").fetchone()
            return bool(exists and db.execute("SELECT 1 FROM asset_authorities WHERE locator=?",
                                            (os.path.normcase(str(ledger)),)).fetchone())
    except sqlite3.Error:
        return True  # An unreadable registry cannot establish that the catalog is optional.


def invocation(root, state, args, clm_manifest=None, *, carry_plan=None, control_center=True, project_tools=True,
               context_offload=False, knowledge=True, network=True, observatory=True):
    ident = state["active"]
    if ident is None:
        raise ReleaseError("No active release; run install first")
    apply_transition(root, ident, ident, write=False)
    base, _ = verified_release(root, ident)
    if any(a == "--profile" or a.startswith("--profile=") or a == "--alias" or a.startswith("--alias=") for a in args):
        raise ReleaseError("The project selects an isolated profile; use plain omp for other profiles")
    call = [omp_binary(release(base)["omp"]), "--profile", "default", "--config", str(base / "assets" / "harness.yml")]
    overrides = root / "overrides.yml"
    if overrides.is_file():
        call += ["--config", str(overrides)]
    env = environment(root)
    env.pop("OMP_RU_RELEASE", None)
    for key in ("OMP_RU_TASK_DRIVER", "OMP_RU_TASK_PYTHON", "OMP_RU_NATIVE_JOB", "OMP_RU_WAVE_OWNER", "OMP_RU_PROJECT_ROOT",
                "OMP_RU_PROJECT_CWD", "OMP_RU_CENTER_ROOT", "OMP_RU_CONTEXT_OFFLOAD", "OMP_RU_NETWORK_DB",
                "OMP_RU_NETWORK_STATUS", "OMP_RU_IMPACT_DB", "OMP_RU_ASSETS_DB", "OMP_RU_ASSETS_NETWORK"):
        env.pop(key, None)
    env.pop("OMP_RU_KNOWLEDGE_DB", None)
    assets = base / "assets" / "agent" / "research-ultra"
    center = "research-ultra/control_center.ts"
    native_extensions_only = any(a in {"--no-tools", "--no-extensions", "--trusted-extension", "-p", "--print", "--mode"}
                                 or a.startswith(("--trusted-extension=", "--mode=")) for a in args)
    cwd = Path.cwd().resolve()
    project = project_root(cwd) if not native_extensions_only else cwd
    inventory = release(base)["assets"]
    if control_center and not native_extensions_only and center in inventory:
        env["OMP_RU_RELEASE"] = ident
        env["OMP_RU_CENTER_ROOT"] = str(project)
        call += ["-e", str(assets / "control_center.ts"), "--ru-shared-todo-dock"]
        driver = "research-ultra/tasks.py"
        if driver in inventory:
            env.update(OMP_RU_TASK_PYTHON=sys.executable, OMP_RU_TASK_DRIVER=str(assets / "tasks.py"))
    cooperation = "research-ultra/research_collaboration.ts"
    if project_tools and not native_extensions_only and cooperation in inventory:
        if knowledge and (assets / "research_knowledge.py").is_file():
            env["OMP_RU_KNOWLEDGE_DB"] = str(regular(root, "knowledge.sqlite"))
        call += ["-e", str(base / "assets" / "agent" / cooperation)]
        env.update(OMP_RU_PROJECT_ROOT=str(project), OMP_RU_PROJECT_CWD=str(cwd), OMP_RU_TASK_PYTHON=sys.executable,
                   OMP_RU_TASK_DRIVER=str(assets / "tasks.py"))
        if network and "research-ultra/research_network.py" in inventory:
            try:
                db = regular(root, "collaboration.sqlite")
                subprocess.run([sys.executable, "-B", str(assets / "research_network.py"), "--db", str(db),
                                "--project", str(project), "prepare-local"], stdin=subprocess.DEVNULL,
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=4, check=True)
                env["OMP_RU_NETWORK_DB"] = str(db)
            except (ReleaseError, subprocess.SubprocessError, OSError):
                env["OMP_RU_NETWORK_STATUS"] = "unavailable"
                print("Research Ultra: local collaboration initialization unavailable.", file=sys.stderr)
        if network and "research-ultra/research_assets.py" in inventory:
            registry = regular(root, "collaboration.sqlite")
            ledger = regular(root, "research-assets.sqlite")
            env.update(OMP_RU_ASSETS_NETWORK=str(registry), OMP_RU_ASSETS_DB=str(ledger))
            if not ledger.is_file() and registry.is_file():
                try:
                    subprocess.run([sys.executable, "-B", str(assets / "research_assets.py"), "--db", str(ledger),
                                    "--network", str(registry), "--project", str(project), "prepare"],
                                   stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=8, check=True)
                except (OSError, subprocess.SubprocessError):
                    print("Research Ultra: RPG and RKG initialization unavailable. Governed actions require current authority.", file=sys.stderr)
        if context_offload:
            env["OMP_RU_CONTEXT_OFFLOAD"] = "1"
    elif context_offload:
        raise ReleaseError("Context offload requires the interactive project tools")
    if observatory and not native_extensions_only and "research-ultra/research_impact_runtime.ts" in inventory:
        env.update(OMP_RU_IMPACT_DB=str(impact_file(root, project)), OMP_RU_TASK_PYTHON=sys.executable,
                   OMP_RU_TASK_DRIVER=str(assets / "tasks.py"), OMP_RU_RELEASE=ident)
        env.setdefault("OMP_RU_CENTER_ROOT", str(project))
        env.setdefault("OMP_RU_PROJECT_CWD", str(cwd))
        call += ["-e", str(assets / "research_impact_runtime.ts")]
    if clm_manifest is not None:
        env["OMP_CLM_MANIFEST"] = str(clm_manifest.resolve(strict=True))
        call += ["-e", str(profile(root) / "research-ultra" / "clm_workset.ts")]
    if carry_plan is not None:
        candidate = "research-ultra/research_carry.ts"
        if candidate not in release(base)["assets"]:
            raise ReleaseError("The active release does not provide explicit evidence carry")
        env["OMP_RESEARCH_CARRY_PLAN"] = str(carry_plan.resolve())
        call += ["-e", str(profile(root) / candidate)]
    return [*call, *args], env


def doctor(root, state):
    if not shutil.which("git"):
        raise ReleaseError("Git must be on PATH for isolated worktrees and experiment receipts")
    tool = profile(root) / "research-ultra" / "verify_release.ts"
    opts = ["-p", "--mode=json", "--advisor", "--no-session", "--no-title", "--no-rules", "--no-context-files",
            "--no-lsp", "--trusted-extension", str(tool)]
    call, env = invocation(root, state, opts)
    env["PIXEL_API_KEY"] = "research-ultra-local-check-not-a-credential"
    with tempfile.TemporaryDirectory(prefix="ru-doctor-") as cwd:
        completed = subprocess.run(call, env=env, cwd=cwd, stdin=subprocess.DEVNULL,
                                   stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=18, check=True)
    frames = [json.loads(line.partition(b" ")[2]) for line in completed.stdout.splitlines() if line.startswith(b"RU_RELEASE ")]
    if len(frames) != 1 or frames[0].get("ok") is not True:
        raise ReleaseError("Native verification failed: " + (frames[0].get("step", "missing receipt") if frames else "missing receipt"))
    return frames[0]


def main(argv=None):
    if sys.version_info < (3, 12):
        print("Research Ultra requires Python 3.12 or later for experiment receipt handling.", file=sys.stderr)
        return 2
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path.home() / ".research-ultra")
    sub = parser.add_subparsers(dest="action", required=True)
    for name in ("install", "doctor", "status", "rollback", "uninstall"):
        sub.add_parser(name)
    launch = sub.add_parser("launch")
    launch.add_argument("--clm-manifest", type=Path)
    launch.add_argument("--carry-plan", type=Path, help="enable /research-carry with an evaluator-authorized plan")
    launch.add_argument("--no-control-center", action="store_true", help="launch without the native research dashboard")
    launch.add_argument("--no-project-tools", action="store_true", help="launch without the project collaboration tools")
    launch.add_argument("--context-offload", action="store_true", help="enable model-directed offload of earlier evidence packets")
    launch.add_argument("--no-knowledge", action="store_true", help="launch without shared RU-SKB access")
    launch.add_argument("--no-network", action="store_true", help="omit cross-session collaboration in this launch")
    observation = launch.add_mutually_exclusive_group()
    observation.add_argument("--observatory", action="store_true", default=True, help="index local project impact (enabled by default)")
    observation.add_argument("--no-observatory", dest="observatory", action="store_false", help="omit the observatory in this launch")
    launch.add_argument("omp_args", nargs=argparse.REMAINDER)
    sub.add_parser("pack").add_argument("file", type=Path)
    audit = sub.add_parser("audit", help="run cache_audit.py against the selected profile (read-only)")
    audit.add_argument("audit_args", nargs=argparse.REMAINDER)
    sub.add_parser("budget", help="run the selected release's offline context cost estimate").add_argument("plan", type=Path)
    sub.add_parser("tasks", help="operate the selected release's local task ledger").add_argument("task_args", nargs=argparse.REMAINDER)
    sub.add_parser("network", help="authorize and inspect the local research network").add_argument("network_args", nargs=argparse.REMAINDER)
    sub.add_parser("impact", help="query or export this project's observatory").add_argument("impact_args", nargs=argparse.REMAINDER)
    sub.add_parser("assets", help="manage RPG and RKG in the selected profile").add_argument("asset_args", nargs=argparse.REMAINDER)
    args = parser.parse_args(argv)
    root = args.root.expanduser().resolve()
    try:
        if args.action == "pack":
            files = bundle(SOURCE, release(SOURCE))
            with zipfile.ZipFile(args.file, "x", compression=zipfile.ZIP_DEFLATED) as archive:
                for file, data in files.items():
                    archive.writestr(file, data)
            result = {"files": len(files)}
        elif args.action == "install":
            result = install(root, SOURCE)
        elif args.action in ("audit", "budget", "tasks", "network", "impact", "assets"):
            selected = state_at(root, recover=False)["active"]
            if selected is None:
                raise ReleaseError("No active release; install a verified release first")
            snapshot, manifest = verified_release(root, selected)
            if args.action == "assets":
                entry = "assets/agent/research-ultra/research_assets.py"
                if entry not in manifest:
                    raise ReleaseError("The active release does not provide RPG and RKG")
                apply_transition(root, selected, selected, write=False)
                project = project_root(Path.cwd())
                forwarded = args.asset_args[1:] if args.asset_args[:1] == ["--"] else args.asset_args
                registry = regular(root, "collaboration.sqlite")
                ledger = regular(root, "research-assets.sqlite")
                env = {**os.environ, "PYTHONIOENCODING": "utf-8", "OMP_RU_NETWORK_DB": str(registry),
                       "OMP_RU_KNOWLEDGE_DB": str(regular(root, "knowledge.sqlite"))}
                return subprocess.call([sys.executable, "-B", str(snapshot / entry), "--db", str(ledger),
                                        "--network", str(registry), "--project", str(project), *forwarded], env=env)
            if args.action in ("network", "impact"):
                project = project_root(Path.cwd())
                command = args.action
                entry = f"assets/agent/research-ultra/research_{command}.py"
                if entry not in manifest:
                    raise ReleaseError(f"The active release does not provide {command}")
                db = regular(root, "collaboration.sqlite") if command == "network" else impact_file(root, project)
                options = (["--knowledge", str(regular(root, "knowledge.sqlite"))] if command == "network"
                           else ["--release", selected])
                forwarded = getattr(args, f"{command}_args")
                if forwarded[:1] == ["--"]:
                    forwarded = forwarded[1:]
                env = {**os.environ, "PYTHONIOENCODING": "utf-8"}
                if command == "impact":
                    env.pop("OMP_RU_NETWORK_DB", None)
                    network_db = regular(root, "collaboration.sqlite")
                    if network_db.is_file():
                        env["OMP_RU_NETWORK_DB"] = str(network_db)
                    env["OMP_RU_KNOWLEDGE_DB"] = str(regular(root, "knowledge.sqlite"))
                return subprocess.call([sys.executable, "-B", str(snapshot / entry), "--db", str(db),
                                        "--project", str(project), *options, *forwarded], env=env)
            if args.action == "tasks":
                script = "research-ultra/tasks.py"
                if "assets/agent/" + script not in manifest:
                    raise ReleaseError("The active release does not provide workstation orchestration")
                apply_transition(root, selected, selected, write=False)
                forwarded = args.task_args[1:] if args.task_args[:1] == ["--"] else args.task_args
                script_root = snapshot / "assets" / "agent" if "assets/agent/research-ultra/research_collaboration.ts" in manifest else profile(root)
                env = dict(os.environ)
                env.pop("OMP_RU_KNOWLEDGE_DB", None)
                env.pop("OMP_RU_NETWORK_DB", None)
                env.pop("OMP_RU_ASSETS_DB", None)
                env.pop("OMP_RU_ASSETS_NETWORK", None)
                if "assets/agent/research-ultra/research_knowledge.py" in manifest:
                    env["OMP_RU_KNOWLEDGE_DB"] = str(regular(root, "knowledge.sqlite"))
                if "assets/agent/research-ultra/research_network.py" in manifest:
                    network_db = regular(root, "collaboration.sqlite")
                    if network_db.is_file():
                        env["OMP_RU_NETWORK_DB"] = str(network_db)
                    asset_db = regular(root, "research-assets.sqlite")
                    if "assets/agent/research-ultra/research_assets.py" in manifest and asset_authority_present(network_db, asset_db):
                        env.update(OMP_RU_ASSETS_DB=str(asset_db), OMP_RU_ASSETS_NETWORK=str(network_db))
                return subprocess.call([sys.executable, "-B", str(script_root / script), *forwarded], env=env)
            if args.action == "budget":
                entry = "assets/agent/research-ultra/context_budget.py"
                if entry not in manifest:
                    raise ReleaseError("The active release does not provide a context budget estimator")
                return subprocess.call([sys.executable, "-B", str(snapshot / entry), str(args.plan)])
            forwarded = args.audit_args[1:] if args.audit_args[:1] == ["--"] else args.audit_args
            script = snapshot / "assets" / "agent" / "research-ultra" / "cache_audit.py"
            env = environment(root)
            if forwarded and forwarded[0] in ("history", "lifecycle", "episodes") and not any(
                    a == "--db" or a.startswith("--db=") or a in ("-h", "--help") for a in forwarded[1:]):
                db = Path(env["OMP_RESEARCH_STATS_DB"])
                if not db.is_file():
                    raise ReleaseError("The selected profile has no indexed stats.db; use launch -- stats --json or supply --db")
                # Older verified snapshots do not know the profile environment variable.
                forwarded = [forwarded[0], "--db", str(db), *forwarded[1:]]
            return subprocess.call([sys.executable, "-B", str(script), *forwarded], env=env)
        else:
            state = state_at(root)
            if args.action == "launch":
                forwarded = args.omp_args[1:] if args.omp_args[:1] == ["--"] else args.omp_args
                call, env = invocation(root, state, forwarded, args.clm_manifest, carry_plan=args.carry_plan,
                                       control_center=not args.no_control_center, project_tools=not args.no_project_tools,
                                       context_offload=args.context_offload, knowledge=not args.no_knowledge,
                                       network=not args.no_network, observatory=args.observatory)
                return subprocess.call(call, env=env)
            if args.action == "rollback":
                if state["previous"] is None:
                    raise ReleaseError("No previous release to restore")
                result = switch(root, state, state["previous"])
            elif args.action == "uninstall":
                result = switch(root, state, None)
            elif args.action == "doctor":
                result = doctor(root, state)
            else:
                apply_transition(root, state["active"], state["active"], write=False)
                result = state
        print(json.dumps(result, ensure_ascii=True))
        return 0
    except (ReleaseError, OSError, ValueError, TypeError, KeyError, sqlite3.Error, subprocess.SubprocessError) as error:
        print(str(error) if isinstance(error, ReleaseError) else f"{type(error).__name__}: local release operation failed", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
