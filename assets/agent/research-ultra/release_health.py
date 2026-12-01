"""Bounded local RU startup probes. Inspect existing authorities without changing them."""
from contextlib import closing
import json
import os
from pathlib import Path
import re
import sqlite3
import sys

from task_protocol import Store, fingerprint, require

JOURNAL_FIELDS = {"schema", "id", "at", "release", "component", "phase", "code"}
PHASES = ("detected", "remediated", "recovered")
VERSION_ID = re.compile(r"[0-9]+\.[0-9]+\.[0-9]+(?:-[a-z0-9.-]+)?\Z")
TOKEN = re.compile(r"[a-z][a-z0-9-]{0,47}\Z")


def journal(path, *, component=None, phase=None, version=None, limit=64):
    if not path or not exists(path):
        return {"state": "unset", "events": [], "partial": False}
    require(path.is_absolute(), "release health path must be absolute")
    with path.open("rb") as stream:
        offset = max(0, stream.seek(0, os.SEEK_END) - 65536)
        stream.seek(offset)
        data = stream.read(65536)
    lines = data.split(b"\n")
    tail = lines.pop()
    partial = bool(offset or tail)
    if offset:
        lines = lines[1:]
    events = []
    seen = set()
    for line in reversed(lines):
        try:
            row = json.loads(line) if len(line) <= 1024 else None
            require(isinstance(row, dict) and row.keys() == JOURNAL_FIELDS and type(row["schema"]) is int and row["schema"] == 1,
                    "invalid health journal fields")
            require(re.fullmatch(r"release-health:[0-9a-f]{32}", row["id"]) and VERSION_ID.fullmatch(row["release"])
                    and TOKEN.fullmatch(row["component"]) and TOKEN.fullmatch(row["code"]) and row["phase"] in PHASES
                    and type(row["at"]) in (int, float) and 0 < row["at"] <= 253402300799, "invalid health journal record")
        except (ValueError, TypeError, RecursionError):
            partial = True
            continue
        if row["id"] in seen:
            partial = True
            continue
        seen.add(row["id"])
        if ((component is None or row["component"] == component) and (phase is None or row["phase"] == phase)
                and (version is None or row["release"] == version)):
            events.append(row)
    return {"state": "ready", "events": events[:limit], "partial": partial or len(events) > limit}


def exists(path):
    require(path.resolve() == path and (not path.exists() or path.is_file()), "unexpected local service path")
    return path.is_file()


def probe(operation):
    try:
        return operation()
    except (OSError, ValueError, TypeError, sqlite3.Error):
        return "unavailable"


def ledger_state(project):
    if not exists(project / ".ru-tasks" / "state.sqlite"):
        return "uninitialized"
    with Store(project, read_only=True) as store:
        store.db.execute("SELECT id,state FROM tasks LIMIT 0")
        store.db.execute("SELECT seq,name FROM events LIMIT 0")
    return "ready"


def queue_state():
    from workstation_queue import database, root_path

    with database(root_path()) as queue:
        if queue is None:
            return "uninitialized"
        queue.execute("SELECT id,state,position FROM waves LIMIT 0")
    return "ready"


def knowledge_state(path, project):
    from research_knowledge import connection, participant

    ledger = project / ".ru-tasks" / "state.sqlite"
    if not exists(path):
        if exists(ledger):
            with Store(project, read_only=True) as store:
                require(not store.shared_tasks or store.db.execute("SELECT 1 FROM ru_skb_tasks LIMIT 1").fetchone() is None,
                        "the project's bound knowledge bank is missing")
        return "uninitialized"
    with closing(connection(path)) as db:
        require(db.execute("PRAGMA user_version").fetchone()[0] == 1, "unsupported knowledge schema")
        require(db.execute("SELECT id FROM collection LIMIT 1").fetchone() is not None, "knowledge identity unavailable")
        db.execute("SELECT a.item, r.version FROM audience a JOIN revisions r ON r.id=a.item LIMIT 0")
        expected = db.execute("SELECT 1 FROM projects WHERE path=?", (str(project),)).fetchone()
        if exists(ledger):
            with Store(project, read_only=True) as store:
                if participant(db, store):
                    return "ready"
        require(expected is None, "knowledge checkout binding unavailable")
    return "unenrolled"


def governance_binding(project):
    if exists(project / ".ru-tasks" / "state.sqlite"):
        with Store(project, read_only=True) as store:
            return store.setting("rpg_catalog")


def network_state(path, project, binding, *, prepare):
    from research_network import Network, require_registry_seed

    if exists(path):
        with Network(path, project, read_only=True) as network:
            network.db.execute("SELECT event,actor FROM deliveries LIMIT 0")
            if network.project_id is not None:
                network.enrolled()
                return "ready"
        if not prepare:
            return "unenrolled"
    else:
        require_registry_seed(path)
        require(binding is None, "the governed project's collaboration authority is missing")
        if not prepare:
            return "uninitialized"
    with Network(path, project, create=True) as network:
        network.enroll()
        network.enrolled()
    return "ready"


def assets_state(path, registry, project, network, binding, *, prepare):
    from research_assets import Assets

    missing = not exists(path)
    require(not missing or binding is None, "the governed project's catalog is missing")
    if missing and network in {"ready", "unenrolled"}:
        with closing(sqlite3.connect(registry.as_uri() + "?mode=ro", uri=True, timeout=1)) as db:
            authorities = db.execute("SELECT 1 FROM sqlite_schema WHERE name='asset_authorities' AND type='table'").fetchone()
            require(not authorities or db.execute("SELECT 1 FROM asset_authorities WHERE locator=?", (os.path.normcase(str(path)),)).fetchone() is None,
                    "research assets authority lost its database")
    if network != "ready":
        return "unavailable" if network == "unavailable" else network
    if missing and not prepare:
        return "uninitialized"
    with Assets(path, registry, project, operator=True, create=missing, read_only=not missing) as store:
        require(binding is None or store.anchor == binding, "the governed project's catalog identity changed")
        store.db.execute("SELECT seq FROM asset_events LIMIT 0")
    return "ready"


def impact_state(path, project):
    from research_impact import SCHEMA

    if not exists(path):
        return "uninitialized"
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=1)) as db:
        require(db.execute("PRAGMA user_version").fetchone()[0] == SCHEMA, "unsupported impact schema")
        row = db.execute("SELECT scope FROM meta LIMIT 1").fetchone()
        require(row is not None and row[0] == fingerprint(os.path.normcase(str(project))), "impact checkout binding unavailable")
        db.execute("SELECT id,release FROM events LIMIT 0")
    return "ready"


def main():
    request = json.load(sys.stdin)
    root, project = Path(request["root"]), Path(request["project"])
    scopes = request["scopes"]
    prepare = request["prepare"]
    registry, catalog = root / "collaboration.sqlite", root / "research-assets.sqlite"
    services = {"projects": "disabled", "queue": "disabled", "knowledge": "disabled", "network": "disabled",
                "assets": "disabled", "impact": "disabled"}
    if "projects" in scopes:
        services["projects"] = probe(lambda: ledger_state(project))
    if "queue" in scopes:
        services["queue"] = probe(queue_state)
    if "knowledge" in scopes:
        services["knowledge"] = probe(lambda: knowledge_state(root / "knowledge.sqlite", project))
    if "network" in scopes:
        binding = probe(lambda: governance_binding(project))
        services["network"] = "unavailable" if binding == "unavailable" else probe(
            lambda: network_state(registry, project, binding, prepare=prepare))
        services["assets"] = probe(lambda: assets_state(catalog, registry, project, services["network"], binding, prepare=prepare))
    if "impact" in scopes:
        services["impact"] = probe(lambda: impact_state(Path(request["impact"]), project))
    print(json.dumps(services, sort_keys=True))


if __name__ == "__main__":
    main()
