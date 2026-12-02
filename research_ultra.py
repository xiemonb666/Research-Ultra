"""Install and launch a versioned Research Ultra profile without importing personal OMP data."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
import posixpath
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import time
import unicodedata
import uuid
import zipfile
from contextlib import closing, contextmanager
from pathlib import Path, PurePosixPath
from urllib.parse import unquote, urlsplit

SOURCE = Path(__file__).resolve().parent
VERSION = re.compile(r"[0-9]+\.[0-9]+\.[0-9]+(?:-[a-z0-9.-]+)?\Z")
AGENT_PREFIX = "assets/agent/"
GUIDE_PREFIX = "skills/research-ultra/"
RUNNER = "research-ultra/"
SKILLS = ("research-ultra", "research-harness")
HEALTH_LOG = "release-health.jsonl"
REQUIRED_ASSETS = {"WATCHDOG.yml", *(f"skills/{name}/SKILL.md" for name in SKILLS),
                   *(RUNNER + name for name in (
                       "verify_release.ts", "control_center.ts", "research_collaboration.ts", "tasks.py",
                       "research_network.py", "research_knowledge.py", "research_assets.py",
                       "research_impact.py", "research_impact_runtime.ts", "release_health.py", "clm_workset.ts", "research_carry.ts"))}
LINK = re.compile(r'\]\(\s*(?:<([^>]+)>|([^\s)]+))|^ {0,3}\[[^\]]+\]:\s*(?:<([^>]+)>|(\S+))|\b(?:href|src)="([^"]+)"')
SKILL_URI = re.compile(r"skill://(research-(?:ultra|harness))(?:/([\w./%-]+))?(?![\w-])")
LOCAL_IMPORT = re.compile(r'''(?:\bfrom\s+|\bimport\s*(?:\(\s*)?)["'](\.[^"']+)["']''')
SERVICE_NAMES = {"projects", "queue", "knowledge", "network", "assets", "impact"}
SERVICE_STATES = {"ready", "uninitialized", "unenrolled", "unavailable", "disabled"}
FIXED_EXPORT = (".gitignore", "release.json", "research_ultra.py", "README.md", "CLM-STUDY.md", "CHANGELOG.md",
                "tests/test_release.py", "tests/verify_clm.ts", "assets/harness.yml", "assets/models.example.yml")
PUBLIC_EXTRAS = ("CONTEXT-BUDGET.md", "READINESS.md", "MANUAL.zh-CN.md", "tests/verify_rollover.ts",
                 "CONTROL-CENTER.zh-CN.md", "TASKS.zh-CN.md", "tests/verify_control_center.py", "tests/control_center_probe.ts",
                 "tests/verify_workstation_queue.py", "tests/verify_release_resources.py",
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
PUBLIC_EXTRAS += ("tests/verify_goal_continuation.py",)


class ReleaseError(Exception):
    pass

class ResourceError(ReleaseError):
    pass


def read_json(file):
    return json.loads(file.read_text(encoding="utf-8"))


def regular(root, name):
    target = root / name
    if target.resolve() != target or (target.exists() and not target.is_file()):
        raise ReleaseError(f"Non-regular or redirected managed path: {name}")
    return target


def resource_bytes(root, name):
    try:
        return regular(root, name).read_bytes()
    except (OSError, ReleaseError) as exc:
        raise ResourceError(f"Missing, unreadable or redirected resource: {root / name}") from exc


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
    if "skill_resources" in metadata:
        if type(metadata["skill_resources"]) is not int or metadata["skill_resources"] != 1:
            raise ReleaseError("Unsupported skill resource contract")
        required = REQUIRED_ASSETS - set(assets)
        if required:
            raise ResourceError("Missing required runtime assets: " + ", ".join(sorted(required)))
    return metadata


def export_names(metadata):
    return (*FIXED_EXPORT, *metadata.get("extras", []), *(AGENT_PREFIX + p for p in metadata["assets"]))


def digest(data):
    return hashlib.sha256(data).hexdigest()


def markdown_lines(text):
    fence = ""
    for number, line in enumerate(text.splitlines(), 1):
        marker = re.match(r"^\s*(`{3,}|~{3,})", line)
        if marker:
            if not fence:
                fence = marker[1]
            elif marker[1][0] == fence[0] and len(marker[1]) >= len(fence):
                fence = ""
        elif not fence:
            yield number, line


def markdown_anchors(lines):
    used = set()
    for _, line in lines:
        used.update(re.findall(r'<a\b[^>]*\b(?:id|name)="([^"]+)"', line))
        heading = re.match(r"^ {0,3}#{1,6}\s+(.+?)\s*#*\s*$", line)
        if heading:
            slug = "".join(c for c in heading[1].lower()
                           if c in " _-" or unicodedata.category(c)[0] in "LM" or c.isdecimal()).replace(" ", "-")
            anchor, suffix = slug, 1
            while anchor in used:
                anchor, suffix = f"{slug}-{suffix}", suffix + 1
            used.add(anchor)
    return used


def guide_projection(files, *, strict):
    """Project published Markdown and its local link targets without a second source tree."""
    if not strict and "RU-SKB.zh-CN.md" not in files:
        return set()
    markdown = {name: tuple(markdown_lines(data.decode("utf-8-sig"))) for name, data in files.items()
                if name.endswith(".md")}
    anchors = {name: markdown_anchors(lines) for name, lines in markdown.items()} if strict else {}
    links = {}
    for name, lines in markdown.items():
        refs = links[name] = set()
        for number, line in lines:
            for match in LINK.finditer(line):
                url = urlsplit(next(part for part in match.groups() if part is not None))
                if url.scheme in ("http", "https", "mailto", "skill"):
                    continue
                path = unquote(url.path)
                target = posixpath.normpath(posixpath.join(posixpath.dirname(name), path)) if path else name
                if url.scheme or url.netloc or target not in files:
                    if strict:
                        raise ResourceError(f"{name}:{number}: unpublished local target: {match[0]}")
                    continue
                if strict and url.fragment and target in anchors and unquote(url.fragment) not in anchors[target]:
                    raise ResourceError(f"{name}:{number}: missing heading in {target}: #{url.fragment}")
                if path:
                    refs.add(target)
    projection = {name for name in markdown if not name.startswith(AGENT_PREFIX)}
    for name in tuple(projection):
        projection.update(links[name])
    if strict:
        for name, data in files.items():
            if not (name.endswith(".md") or name.startswith(AGENT_PREFIX) and name.endswith(".ts")):
                continue
            text = data.decode("utf-8-sig")
            for skill, path in SKILL_URI.findall(text):
                path = path.rstrip(".")
                if not path or path == "SKILL.md":
                    present = AGENT_PREFIX + f"skills/{skill}/SKILL.md" in files
                else:
                    present = skill == "research-ultra" and unquote(path) in projection
                if not present:
                    raise ResourceError(f"{name}: missing skill resource: skill://{skill}/{path}")
            if name.startswith(AGENT_PREFIX) and name.endswith(".ts"):
                for specifier in LOCAL_IMPORT.findall(text):
                    target = posixpath.normpath(posixpath.join(posixpath.dirname(name), specifier))
                    if not any(candidate in files for candidate in (target, target + ".ts", target + ".js", target + "/index.ts")):
                        raise ResourceError(f"{name}: missing runtime import: {specifier}")
        overlap = {GUIDE_PREFIX + name for name in projection}.intersection(
            name.removeprefix(AGENT_PREFIX) for name in files if name.startswith(AGENT_PREFIX))
        if overlap:
            raise ResourceError("Conflicting skill resource paths: " + ", ".join(sorted(overlap)))
    return projection


def bundle(root, metadata):
    files = {name: resource_bytes(root, name) for name in export_names(metadata)}
    if metadata.get("skill_resources"):
        guide_projection(files, strict=True)
    return files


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
        if any(digest(resource_bytes(staged, name)) != expected for name, expected in manifest.items()):
            raise ResourceError("Staged release failed read-back verification")
        staged.rename(destination)
    return metadata


def validated_snapshot(root, ident):
    if not VERSION.fullmatch(ident):
        raise ReleaseError("Invalid installed version")
    base = root / "versions" / ident
    if base.resolve() != base:
        raise ReleaseError("Redirected release directory")
    metadata = release(base)
    manifest = read_json(regular(base, "integrity.json"))
    if ident != metadata["id"] or set(manifest) != set(export_names(metadata)):
        raise ReleaseError("Invalid installed release inventory")
    source = {}
    for name, expected in manifest.items():
        data = resource_bytes(base, name)
        if digest(data) != expected:
            raise ResourceError(f"Installed release integrity mismatch: {base / name}")
        source[name] = data if name.endswith((".md", ".ts")) else b""
    projection = guide_projection(source, strict=bool(metadata.get("skill_resources")))
    return base, manifest, metadata, projection


def verified_release(root, ident):
    base, manifest, _, _ = validated_snapshot(root, ident)
    return base, manifest


def profile_inventory(base, manifest, projection):
    files = {name.removeprefix(AGENT_PREFIX): (base / name, sha) for name, sha in manifest.items()
             if name.startswith(AGENT_PREFIX)}
    files.update({GUIDE_PREFIX + name: (base / name, manifest[name]) for name in projection})
    return files


def managed(root, ident):
    if ident is None:
        return {}
    base, manifest, _, projection = validated_snapshot(root, ident)
    return profile_inventory(base, manifest, projection)


def profile(root):
    directory = root / "omp" / "agent"
    if directory.resolve() != directory:
        raise ReleaseError("Private profile is redirected")
    return directory


def verify_profile(root, files):
    directory = profile(root)
    for name, (_, expected) in files.items():
        if digest(resource_bytes(directory, name)) != expected:
            raise ResourceError(f"Managed file drift: {directory / name}; preserve and restore the release copy")


def apply_transition(root, old, new, *, write):
    before = managed(root, old)
    after = before if old == new else managed(root, new)
    if old == new and not write:
        verify_profile(root, before)
        return
    directory = profile(root)
    changes = []
    for name in sorted(before.keys() | after.keys()):
        target = regular(directory, name)
        existing = digest(resource_bytes(directory, name)) if target.exists() else None
        old_hash = before[name][1] if name in before else None
        new_hash = after[name][1] if name in after else None
        missing_guide = existing is None and name.startswith(GUIDE_PREFIX) and name != GUIDE_PREFIX + "SKILL.md"
        if existing != old_hash and not (missing_guide or write and existing == new_hash):
            raise ResourceError(f"Managed file drift: {target}; preserve and restore the release copy")
        if existing != new_hash:
            changes.append((name, target, after.get(name)))
    if write:
        for name, target, resource in changes:
            if resource is None:
                target.unlink()
            else:
                source, expected = resource
                data = resource_bytes(source.parent, source.name)
                if digest(data) != expected:
                    raise ResourceError(f"Source resource changed during activation: {name}")
                atomic(target, data)
        verify_profile(root, after)


@contextmanager
def activation_lock(root):
    root.mkdir(parents=True, exist_ok=True)
    with regular(root, "release.lock").open("a+b") as lock:
        lock.seek(0)
        try:
            if os.name == "nt":
                import msvcrt
                msvcrt.locking(lock.fileno(), msvcrt.LK_NBLCK, 1)
            else:
                import fcntl
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError as exc:
            raise ReleaseError("Another release operation owns the activation lock; check status after it finishes") from exc
        yield


def record_health(root, ident, component, phase, code, *, follow=False):
    """Append bounded infrastructure observations with no project or payload data."""
    if not ident or not VERSION.fullmatch(ident):
        return
    try:
        log = regular(root, HEALTH_LOG)
        last = None
        tail = b""
        if log.is_file():
            with log.open("rb") as stream:
                offset = max(0, stream.seek(0, os.SEEK_END) - 65536)
                stream.seek(offset)
                data = stream.read(65536)
                tail = data[-1:]
                recent = data.splitlines(keepends=True)[bool(offset):]
            for line in reversed(recent):
                if not line.endswith(b"\n") or len(line) > 1024:
                    continue
                try:
                    event = json.loads(line)
                except ValueError:
                    continue
                if isinstance(event, dict) and (event.get("release"), event.get("component"), event.get("code")) == (ident, component, code):
                    last = event.get("phase")
                    break
        if last == phase or follow and last not in {"detected", "remediated"}:
            return
        event = {"schema": 1, "id": f"release-health:{uuid.uuid4().hex}", "at": time.time(), "release": ident,
                 "component": component, "phase": phase, "code": code}
        with log.open("ab", buffering=0) as stream:
            start = b"!\n" if tail and tail != b"\n" else b""
            stream.write(start + json.dumps(event, separators=(",", ":")).encode("ascii") + b"\n")
            os.fsync(stream.fileno())
    except (OSError, ReleaseError):
        print("Research Ultra: release health journal unavailable", file=sys.stderr)


def state_at(root, *, recover=True):
    file = regular(root, "state.json")
    state = read_json(file) if file.exists() else {"active": None, "previous": None}
    if "pending" in state:
        if not recover:
            raise ReleaseError("An activation was interrupted; run status with the current release manager to recover it")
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
    with activation_lock(root):
        store_release(root, source)
        state = state_at(root)
        directory = profile(root)
        if not any((directory / n).exists() for n in ("models.yml", "models.yaml", "models.json")):
            seed = root / "versions" / metadata["id"]
            atomic(regular(directory, "models.yml"), resource_bytes(seed, "assets/models.example.yml"))
        if state["active"] == metadata["id"]:
            apply_transition(root, state["active"], state["active"], write=True)
            record_health(root, state["active"], "skill-resources", "remediated", "integrity", follow=True)
            return state
        return switch(root, state, metadata["id"])


def project_root(cwd):
    current = cwd.resolve(strict=True)
    if (current / ".ru-tasks" / "state.sqlite").exists():
        return current
    for parent in (current, *current.parents[:11]):
        marker = parent / ".git"
        if not marker.is_symlink() and (marker.is_dir() or marker.is_file()):
            return parent
    return current


def impact_file_name(project):
    scope = digest(os.path.normcase(str(project)).encode("utf-8"))[:32]
    return f"impact-{scope}.sqlite"


def impact_file(root, project):
    return regular(root, impact_file_name(project))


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


def service_preflight(root, runtime, ident, project, scopes, *, prepare):
    script = runtime / "release_health.py"
    if not script.is_file():  # legacy snapshots have no preflight protocol
        return {}
    request = {"root": str(root), "project": str(project), "scopes": sorted(scopes), "prepare": prepare,
               "impact": str(root / impact_file_name(project))}
    try:
        done = subprocess.run([sys.executable, "-B", str(script)], cwd=project, input=json.dumps(request),
                              encoding="utf-8", capture_output=True, timeout=8, check=True)
        services = json.loads(done.stdout)
        if not isinstance(services, dict) or services.keys() != SERVICE_NAMES or set(services.values()) - SERVICE_STATES:
            raise ValueError("invalid service health receipt")
    except (OSError, ValueError, TypeError, subprocess.SubprocessError):
        services = {name: "unavailable" if name in scopes or name == "assets" and "network" in scopes else "disabled"
                    for name in SERVICE_NAMES}
    scope = digest(os.path.normcase(str(project)).encode("utf-8"))[:12]
    for name, status in services.items():
        code = "backend-unavailable" if name == "queue" else f"backend-unavailable-{scope}"
        if status == "unavailable":
            record_health(root, ident, name, "detected", code)
        elif status == "ready":
            record_health(root, ident, name, "recovered", code, follow=True)
    return services


def invocation(root, state, args, clm_manifest=None, *, carry_plan=None, control_center=True, project_tools=True,
               context_offload=False, knowledge=True, network=True, observatory=True, snapshot=None, cwd=None):
    ident = state["active"]
    if ident is None:
        raise ReleaseError("No active release; run install first")
    base, manifest, metadata, guides = snapshot if snapshot is not None else validated_snapshot(root, ident)
    verify_profile(root, profile_inventory(base, manifest, guides))
    if any(a == "--profile" or a.startswith("--profile=") or a == "--alias" or a.startswith("--alias=") for a in args):
        raise ReleaseError("The project selects an isolated profile; use plain omp for other profiles")
    call = [omp_binary(metadata["omp"]), "--profile", "default", "--config", str(base / "assets" / "harness.yml")]
    overrides = root / "overrides.yml"
    if overrides.is_file():
        call += ["--config", str(overrides)]
    env = environment(root)
    env.pop("OMP_RU_RELEASE", None)
    for key in ("OMP_RU_TASK_DRIVER", "OMP_RU_TASK_PYTHON", "OMP_RU_NATIVE_JOB", "OMP_RU_WAVE_OWNER", "OMP_RU_PROJECT_ROOT",
                "OMP_RU_PROJECT_CWD", "OMP_RU_CENTER_ROOT", "OMP_RU_CONTEXT_OFFLOAD", "OMP_RU_NETWORK_DB", "OMP_RU_NETWORK_STATUS",
                "OMP_RU_IMPACT_DB", "OMP_RU_ASSETS_DB", "OMP_RU_ASSETS_NETWORK", "OMP_RU_KNOWLEDGE_DB", "OMP_RU_HEALTH_LOG",
                "OMP_RU_SERVICE_HEALTH", "OMP_RU_GUIDE_ROOT", "OMP_RU_GUIDES", "OMP_RU_EXCLUSIVE_TODO",
                "OMP_RU_NATIVE_OMP", "OMP_RU_SESSION_TOKEN", "OMP_RU_CONTINUATION_RUN", "OMP_RU_TODO_ONLY"):
        env.pop(key, None)
    assets = base / "assets" / "agent" / "research-ultra"
    center = "research-ultra/control_center.ts"
    native_extensions_only = any(a in {"--no-tools", "--no-extensions", "--trusted-extension", "-p", "--print", "--mode"}
                                 or a.startswith(("--trusted-extension=", "--mode=")) for a in args)
    cwd = (cwd if cwd is not None else Path.cwd()).resolve(strict=True)
    if not cwd.is_dir():
        raise ReleaseError("Launch directory must be a directory")
    project = project_root(cwd) if not native_extensions_only else cwd
    inventory = metadata["assets"]
    if not native_extensions_only:
        scopes = set()
        if control_center or project_tools:
            scopes.add("queue")
        if project_tools and RUNNER + "research_collaboration.ts" in inventory:
            scopes.add("projects")
            if knowledge:
                scopes.add("knowledge")
            if network:
                scopes.add("network")
        if observatory:
            scopes.add("impact")
        services = service_preflight(root, assets, ident, project, scopes, prepare=True) if scopes else {}
        env["OMP_RU_HEALTH_LOG"] = str(root / HEALTH_LOG)
        if services:
            env["OMP_RU_SERVICE_HEALTH"] = json.dumps(services, sort_keys=True)
            unavailable = sorted(name for name, status in services.items() if status == "unavailable")
            if unavailable:
                print(f"Research Ultra: unavailable local services: {', '.join(unavailable)}. Check doctor before dependent work.", file=sys.stderr)
    else:
        services = {}
    todo_enabled = project_tools and RUNNER + "ru_todo.yml" in inventory
    if (control_center or todo_enabled) and not native_extensions_only and center in inventory:
        if not control_center:
            env["OMP_RU_TODO_ONLY"] = "1"
        env["OMP_RU_RELEASE"] = ident
        env["OMP_RU_CENTER_ROOT"] = str(project)
        call += ["-e", str(assets / "control_center.ts"), "--ru-shared-todo-dock"]
        driver = "research-ultra/tasks.py"
        if driver in inventory:
            env.update(OMP_RU_TASK_PYTHON=sys.executable, OMP_RU_TASK_DRIVER=str(assets / "tasks.py"))
    cooperation = "research-ultra/research_collaboration.ts"
    if project_tools and not native_extensions_only and cooperation in inventory:
        if RUNNER + "ru_todo.yml" in inventory:
            env["OMP_RU_EXCLUSIVE_TODO"] = "1"
        if knowledge and (assets / "research_knowledge.py").is_file():
            env["OMP_RU_KNOWLEDGE_DB"] = str(regular(root, "knowledge.sqlite"))
        call += ["-e", str(base / "assets" / "agent" / cooperation)]
        env.update(OMP_RU_PROJECT_ROOT=str(project), OMP_RU_PROJECT_CWD=str(cwd), OMP_RU_TASK_PYTHON=sys.executable,
                   OMP_RU_TASK_DRIVER=str(assets / "tasks.py"))
        if network and services:
            if services["network"] == "ready":
                env["OMP_RU_NETWORK_DB"] = str(root / "collaboration.sqlite")
                env["OMP_RU_NATIVE_OMP"] = str(Path(call[0]).resolve())
            else:
                env["OMP_RU_NETWORK_STATUS"] = "unavailable"
            # Keep the authority selection even if degraded. Governed operations fail closed.
            env.update(OMP_RU_ASSETS_NETWORK=str(root / "collaboration.sqlite"), OMP_RU_ASSETS_DB=str(root / "research-assets.sqlite"))
        elif network and "research-ultra/research_network.py" in inventory:
            try:
                db = regular(root, "collaboration.sqlite")
                subprocess.run([sys.executable, "-B", str(assets / "research_network.py"), "--db", str(db),
                                "--project", str(project), "prepare-local"], stdin=subprocess.DEVNULL,
                               stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=4, check=True)
                env["OMP_RU_NETWORK_DB"] = str(db)
            except (ReleaseError, subprocess.SubprocessError, OSError):
                env["OMP_RU_NETWORK_STATUS"] = "unavailable"
                print("Research Ultra: local collaboration initialization unavailable.", file=sys.stderr)
        if network and not services and "research-ultra/research_assets.py" in inventory:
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
    if observatory and not native_extensions_only and services.get("impact") != "unavailable" and RUNNER + "research_impact_runtime.ts" in inventory:
        env.update(OMP_RU_IMPACT_DB=str(impact_file(root, project)), OMP_RU_TASK_PYTHON=sys.executable,
                   OMP_RU_TASK_DRIVER=str(assets / "tasks.py"), OMP_RU_RELEASE=ident)
        env.setdefault("OMP_RU_CENTER_ROOT", str(project))
        env.setdefault("OMP_RU_PROJECT_CWD", str(cwd))
        call += ["-e", str(assets / "research_impact_runtime.ts")]
    if clm_manifest is not None:
        if RUNNER + "clm_workset.ts" not in inventory:
            raise ReleaseError("The active release does not provide CLM")
        env["OMP_CLM_MANIFEST"] = str(clm_manifest.resolve(strict=True))
        call += ["-e", str(assets / "clm_workset.ts")]
    if carry_plan is not None:
        candidate = "research-ultra/research_carry.ts"
        if candidate not in inventory:
            raise ReleaseError("The active release does not provide explicit evidence carry")
        env["OMP_RESEARCH_CARRY_PLAN"] = str(carry_plan.resolve())
        call += ["-e", str(base / AGENT_PREFIX / candidate)]
    if "OMP_RU_EXCLUSIVE_TODO" in env:
        end = args.index("--") if "--" in args else len(args)
        args = [*args[:end], "--config", str(assets / "ru_todo.yml"), *args[end:]]
    return [*call, *args], env


def doctor(root, state):
    if not shutil.which("git"):
        raise ReleaseError("Git must be on PATH for isolated worktrees and experiment receipts")
    ident = state["active"]
    if ident is None:
        raise ReleaseError("No active release; run install first")
    snapshot = validated_snapshot(root, ident)
    base, _, _, guides = snapshot
    assets = base / AGENT_PREFIX / RUNNER
    opts = ["-p", "--mode=json", "--advisor", "--no-session", "--no-title", "--no-rules", "--no-context-files",
            "--no-lsp", "--trusted-extension", str(assets / "verify_release.ts")]
    call, env = invocation(root, state, opts, snapshot=snapshot)
    env["OMP_RU_GUIDE_ROOT"] = str(profile(root) / GUIDE_PREFIX)
    env["OMP_RU_GUIDES"] = json.dumps(sorted(guides))
    env["PIXEL_API_KEY"] = "research-ultra-local-check-not-a-credential"
    with tempfile.TemporaryDirectory(prefix="ru-doctor-") as cwd:
        completed = subprocess.run(call, env=env, cwd=cwd, stdin=subprocess.DEVNULL,
                                   stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=18, check=True)
    frames = [json.loads(line.partition(b" ")[2]) for line in completed.stdout.splitlines() if line.startswith(b"RU_RELEASE ")]
    if len(frames) != 1 or frames[0].get("ok") is not True:
        step = frames[0].get("step", "missing receipt") if frames else "missing receipt"
        error = ResourceError if step == "skill-resources" else ReleaseError
        raise error("Native verification failed: " + step)
    result = frames[0]
    project = project_root(Path.cwd())
    services = service_preflight(root, assets, ident, project, SERVICE_NAMES, prepare=False)
    if services:
        result["services"] = services
        result["ok"] = all(status != "unavailable" for status in services.values())
    result["release"] = ident
    record_health(root, ident, "skill-resources", "recovered", "integrity", follow=True)
    return result


def main(argv=None):
    if sys.version_info < (3, 12):
        print("Research Ultra requires Python 3.12 or later for experiment receipt handling.", file=sys.stderr)
        return 2
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=Path.home() / ".research-ultra")
    sub = parser.add_subparsers(dest="action", required=True)
    for name in ("install", "doctor", "rollback", "uninstall"):
        sub.add_parser(name)
    sub.add_parser("status").add_argument("--paths", action="store_true", help="show verified active launcher and Skill paths")
    launch = sub.add_parser("launch")
    launch.add_argument("--project", type=Path, help="start in this project directory, including when launched from elsewhere")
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
    selected = None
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
                options = (["--knowledge", str(regular(root, "knowledge.sqlite"))] if command == "network"
                           else ["--release", selected])
                forwarded = getattr(args, f"{command}_args")
                if forwarded[:1] == ["--"]:
                    forwarded = forwarded[1:]
                health_only = command == "impact" and forwarded[:1] == ["health"]
                db = (regular(root, "collaboration.sqlite") if command == "network" else
                      root / impact_file_name(project) if health_only else impact_file(root, project))
                env = {**os.environ, "PYTHONIOENCODING": "utf-8"}
                if command == "impact":
                    env["OMP_RU_HEALTH_LOG"] = str(root / HEALTH_LOG)
                if command == "impact" and not health_only:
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
                forwarded = args.task_args[1:] if args.task_args[:1] == ["--"] else args.task_args
                script_root = snapshot / "assets" / "agent" if "assets/agent/research-ultra/research_collaboration.ts" in manifest else profile(root)
                if script_root != snapshot / AGENT_PREFIX:
                    apply_transition(root, selected, selected, write=False)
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
            mutable = args.action in {"status", "rollback", "uninstall"}
            if args.action == "status" and not regular(root, "state.json").is_file():
                print(json.dumps({"active": None, "previous": None}))
                return 0
            if mutable:
                with activation_lock(root):
                    state = state_at(root)
                    selected = state["active"]
                    if args.action == "rollback":
                        if state["previous"] is None:
                            raise ReleaseError("No previous release to restore")
                        result = switch(root, state, state["previous"])
                    elif args.action == "uninstall":
                        result = switch(root, state, None)
                    else:
                        result = state
                        if selected is not None:
                            base, manifest, _, guides = validated_snapshot(root, selected)
                            verify_profile(root, profile_inventory(base, manifest, guides))
                            if args.paths:
                                result = {**state, "launcher": str(base / "research_ultra.py"), "agent": str(profile(root)),
                                          "skill": str(profile(root) / GUIDE_PREFIX), "guide_resources": len(guides)}
            else:
                state = state_at(root, recover=False)
                selected = state["active"]
                if args.action == "launch":
                    forwarded = args.omp_args[1:] if args.omp_args[:1] == ["--"] else args.omp_args
                    cwd = args.project.expanduser().resolve(strict=True) if args.project is not None else None
                    call, env = invocation(root, state, forwarded, args.clm_manifest, carry_plan=args.carry_plan,
                                           control_center=not args.no_control_center, project_tools=not args.no_project_tools,
                                           context_offload=args.context_offload, knowledge=not args.no_knowledge,
                                           network=not args.no_network, observatory=args.observatory, cwd=cwd)
                    return subprocess.call(call, env=env, cwd=cwd)
                result = doctor(root, state)
        print(json.dumps(result, ensure_ascii=True))
        return 2 if result.get("ok") is False else 0
    except (ReleaseError, OSError, ValueError, TypeError, KeyError, sqlite3.Error, subprocess.SubprocessError) as error:
        if isinstance(error, ResourceError) and args.action in {"launch", "doctor", "status", "rollback"}:
            record_health(root, selected, "skill-resources", "detected", "integrity")
        print(str(error) if isinstance(error, ReleaseError) else f"{type(error).__name__}: local release operation failed", file=sys.stderr)
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
