"""Install a local claim fence before a network delegation binds an exact Todo revision."""

from collections import Counter
import re

from task_protocol import COLLAB_KIND, Store, bounded_int, ident, require



def binding_schema(db):
    db.execute("""CREATE TABLE IF NOT EXISTS ru_network_tasks(
        task TEXT PRIMARY KEY REFERENCES tasks(id), revision INTEGER NOT NULL,
        request TEXT NOT NULL UNIQUE)""")
    db.execute("""CREATE TABLE IF NOT EXISTS ru_network_permits(
        task TEXT PRIMARY KEY REFERENCES ru_network_tasks(task))""")
    db.execute("""CREATE TRIGGER IF NOT EXISTS ru_network_claim_guard
        BEFORE UPDATE OF state,result ON tasks
        WHEN NEW.state IN ('claimed','running','external','succeeded')
          AND EXISTS(SELECT 1 FROM ru_network_tasks WHERE task=OLD.id)
          AND NOT EXISTS(SELECT 1 FROM ru_network_permits WHERE task=OLD.id)
        BEGIN SELECT RAISE(ABORT,'cross-session dependency requires a current Research Ultra driver'); END""")
    db.execute("""CREATE TRIGGER IF NOT EXISTS ru_network_review_guard
        BEFORE INSERT ON gates
        WHEN EXISTS(SELECT 1 FROM ru_network_tasks WHERE task=NEW.task)
          AND NOT EXISTS(SELECT 1 FROM ru_network_permits WHERE task=NEW.task)
        BEGIN SELECT RAISE(ABORT,'cross-session review requires a current Research Ultra driver'); END""")


def current_revision(db, task):
    return db.execute("SELECT coalesce(max(revision),1) FROM ru_todo_revisions WHERE task=?", (task,)).fetchone()[0]


def registered_binding(project, task, revision):
    with Store(project, read_only=True) as store:
        if not store.network_tasks or current_revision(store.db, task) != revision:
            return None
        row = store.db.execute("SELECT request FROM ru_network_tasks WHERE task=? AND revision=?", (task, revision)).fetchone()
        return row[0] if row else None


def require_resource_envelope(rows, name, limits):
    """Account for the bound leaf and each distinct declared local prerequisite once."""
    if limits is None:  # Ordinary requests and receipts written before resource envelopes.
        return
    demand = Counter()
    pending, visited = [name], set()
    while pending:
        task = pending.pop()
        if task in visited:
            continue
        visited.add(task)
        spec = rows[task]["spec"]
        demand.update(spec["resources"])
        if spec["kind"] == COLLAB_KIND:
            demand["agent"] += 1  # Each live Todo claim uses one Agent, even when the project has no configured slot cap.
        if gpu := spec["gpu"]:
            demand.update(gpu_devices=gpu["count"], gpu_vram_mib=gpu["count"] * gpu["vram_mib"], gpu_slots=gpu["count"] * gpu["slots"])
        pending.extend(edge["task"] for edge in spec["deps"])
    require(all(quantity <= limits.get(key, 0) for key, quantity in demand.items()),
            "local Todo work exceeds the delegated resource envelope")


def binding_target(local, origin, name, revision, rows, limits):
    require(local.ready, "join the local project before binding a request")
    actor, _ = local.participant(origin, join=False)
    row = rows.get(name)
    require(row and local.assignment(name) is not None and local.revision(name) == revision,
            "local research task revision changed")
    require(row["spec"]["kind"] == COLLAB_KIND and row["state"] != "group" and
            all(item["spec"]["parent"] != name for item in rows.values()), "bind an executable local research Todo leaf")
    require(local.todo_access(actor, name, rows, local.todo_scopes(), manage=True), "local task is outside your Todo scope")
    assigned = (local.db.execute("SELECT assignee FROM ru_todo_assignees WHERE task=?", (name,)).fetchone()
                if local.has_table("ru_todo_assignees") else None)
    require(assigned is None or assigned[0] == actor, "local task was assigned to another Agent")
    require(not local.protected_thread(name, rows), "sealed work is outside the collaboration network")
    require_resource_envelope(rows, name, limits)
    return actor


def prepare_binding(project, origin, request, task, revision, limits=None):
    from research_project import Project
    require(isinstance(request, (str, int)) and not isinstance(request, bool) and
            re.fullmatch(r"[A-Za-z0-9_-]{1,96}", str(request)), "invalid collaboration request")
    request = str(request)
    name = ident(task)
    revision = bounded_int(revision, 1, 2**31 - 1, "local task revision")
    with Store(project) as store, store.tx():
        local = Project(store)
        rows = store.tasks()
        actor = binding_target(local, origin, name, revision, rows, limits)
        require(rows[name]["state"] == "queued" and local.assignment(name)["owner"] is None,
                "bind a queued, unclaimed research task")
        local.setup_todo()
        binding_schema(store.db)
        existing = store.db.execute("SELECT revision,request FROM ru_network_tasks WHERE task=?", (name,)).fetchone()
        if existing is not None:
            if tuple(existing) == (revision, request):
                return
            require(existing["revision"] < revision, "this task already has an immutable collaboration binding")
            store.db.execute("UPDATE ru_network_tasks SET revision=?,request=? WHERE task=?", (revision, request, name))
        else:
            store.db.execute("INSERT INTO ru_network_tasks VALUES(?,?,?)", (name, revision, request))
        store.event(name, "research_network_bound", {"actor": actor, "revision": revision, "request": request})
        store.network_tasks = True
