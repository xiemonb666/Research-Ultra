"""Install a local claim fence before a network delegation binds an exact Todo revision."""

import json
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


def prepare_binding(project, origin, request, task, revision):
    from research_project import Project
    require(isinstance(request, (str, int)) and not isinstance(request, bool) and
            re.fullmatch(r"[A-Za-z0-9_-]{1,96}", str(request)), "invalid collaboration request")
    request = str(request)
    name = ident(task)
    revision = bounded_int(revision, 1, 2**31 - 1, "local task revision")
    with Store(project) as store, store.tx():
        local = Project(store)
        require(local.ready, "join the local project before binding a request")
        actor, lead = local.participant(origin, join=False)
        row = store.db.execute("SELECT state,spec FROM tasks WHERE id=?", (name,)).fetchone()
        assignment = local.assignment(name)
        require(row and assignment is not None and local.revision(name) == revision, "local research task revision changed")
        creator, _ = local.creator(name)
        require(lead or creator == actor, "only the local lead or task creator may bind this task")
        require(row["state"] == "queued" and assignment["owner"] is None, "bind a queued, unclaimed research task")
        require(json.loads(row["spec"])["kind"] == COLLAB_KIND, "only a local research Todo task may be bound")
        require(not local.protected_thread(name, store.tasks()), "sealed work is outside the collaboration network")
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
