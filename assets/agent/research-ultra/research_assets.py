"""Local RPG/RKG transaction, identity and native bridge."""

from __future__ import annotations

import argparse
import json
import os
from contextlib import ExitStack, contextmanager
from pathlib import Path
import sqlite3
import sys
from uuid import uuid4

from research_network import Network, path_key
from task_protocol import Store, TaskError, bounded_int, fingerprint, ident, json_text, keys, project_file, require, wall

APP_ID = 0x52554153
SCHEMA_VERSION = 1
MAX_REQUEST = 2 * 1024 * 1024
MAX_BATCH = 32
AUTO_PROOF_BYTES = 64 * 1024
AUTO_PROOFS_PER_REFRESH = 4
DOMAINS = ("rpg", "rkg")
ASSET_DOMAINS = (*DOMAINS, "evidence")
ASSET_SCOPES = ("knowledge", "knowledge_contribute", "knowledge_review", "governance")
RPG_CATEGORIES = {
    "integrity": "科研诚信", "method": "科学方法", "innovation": "原创创新", "literature": "文献研究",
    "mathematics": "数学研究", "experiment": "实验设计", "evidence": "统计与证据", "resources": "资源调度",
    "preservation": "科研资产保留", "collaboration": "跨项目协作", "efficiency": "研究效率", "engineering": "工程规范",
    "mission": "项目使命", "stage": "阶段目标", "authority": "权限与安全",
}
SAVED_SEARCHES = """CREATE TABLE IF NOT EXISTS asset_saved_searches(
    project TEXT NOT NULL,id TEXT NOT NULL,name TEXT NOT NULL,name_key TEXT NOT NULL,
    revision INTEGER NOT NULL,filters TEXT NOT NULL,
    PRIMARY KEY(project,id),UNIQUE(project,name_key)) WITHOUT ROWID"""
SCHEMA = (
    """CREATE TABLE asset_events(
        seq INTEGER PRIMARY KEY AUTOINCREMENT, at REAL NOT NULL, domain TEXT NOT NULL, action TEXT NOT NULL,
        asset TEXT, project TEXT NOT NULL, session TEXT, actor TEXT NOT NULL, authority TEXT NOT NULL,
        previous INTEGER, current INTEGER, detail TEXT NOT NULL)""",
    "CREATE INDEX asset_events_project ON asset_events(project,domain,seq DESC)",
    "CREATE INDEX asset_events_entity ON asset_events(domain,asset,seq DESC)",
    """CREATE TABLE asset_intents(
        actor TEXT NOT NULL, domain TEXT NOT NULL, action TEXT NOT NULL, key TEXT NOT NULL,
        digest TEXT NOT NULL, event INTEGER NOT NULL REFERENCES asset_events(seq),
        PRIMARY KEY(actor,domain,action,key)) WITHOUT ROWID""",
    """CREATE TABLE asset_categories(
        domain TEXT NOT NULL, id TEXT NOT NULL, version INTEGER NOT NULL, label TEXT NOT NULL,
        parent TEXT, redirect TEXT, PRIMARY KEY(domain,id),
        FOREIGN KEY(domain,parent) REFERENCES asset_categories(domain,id),
        FOREIGN KEY(domain,redirect) REFERENCES asset_categories(domain,id)) WITHOUT ROWID""",
    """CREATE TABLE asset_maintenance(
        project TEXT NOT NULL, event INTEGER NOT NULL, kind TEXT NOT NULL, task TEXT NOT NULL,
        observed REAL NOT NULL, draft TEXT, resolved TEXT, PRIMARY KEY(project,event)) WITHOUT ROWID""",
    "CREATE INDEX asset_maintenance_open ON asset_maintenance(project,event DESC) WHERE resolved IS NULL",
    "CREATE TABLE asset_cursors(project TEXT PRIMARY KEY, event INTEGER NOT NULL) WITHOUT ROWID",
    """CREATE TABLE asset_subscriptions(
        actor TEXT PRIMARY KEY, project TEXT NOT NULL, filter TEXT NOT NULL, cursor INTEGER NOT NULL) WITHOUT ROWID""",
    SAVED_SEARCHES,
)
COMMON_WRITES = {"category", "batch", "import_apply", "import_revert", "maintain", "maintenance_catch_up",
                 "maintenance_resolve", "subscribe", "ack", "decision", "saved_search"}


def text(value, limit, name):
    require(isinstance(value, str) and 0 < len(value) <= limit and value.strip() and
            all(c.isprintable() or c in "\r\n\t" for c in value), f"invalid {name}")
    return value


def object_input(raw):
    require(len(raw) <= MAX_REQUEST, "assets request exceeds 2 MiB")
    value = json.loads(raw)
    require(isinstance(value, dict), "expected an assets request object")
    return value


def store_path(value):
    path = Path(value)
    require(path.is_absolute() and path.resolve() == path and not path.is_junction(), "redirected research asset database")
    return path


def domain_module(domain):
    if domain == "rpg":
        import research_principles as service
    elif domain == "rkg":
        import research_graph as service
    else:
        import research_graph_evidence as service
    return service


class Assets:
    """An authenticated operation in an existing installation's stable project registry."""

    def __init__(self, path, network, checkout, *, origin=None, operator=False, create=False, read_only=False):
        self.path, self.network_path = store_path(path), store_path(network)
        self.checkout = Path(checkout).resolve(strict=True)
        self.origin, self.operator, self.create = origin, operator, create
        self.read_only = read_only
        self.stack = ExitStack()

    def __enter__(self):
        try:
            bank = os.environ.get("OMP_RU_KNOWLEDGE_DB")
            self.network = self.stack.enter_context(Network(self.network_path, self.checkout, knowledge=bank, read_only=self.read_only))
            self.network.enrolled()
            self.project = self.network.project_id
            if self.origin is not None:
                self.actor, fields = self.network.identity(self.origin)
                self.session, self.root_session, self.role = fields[0], fields[1], fields[4]
            else:
                require(self.operator, "native identity required")
                self.actor, self.session, self.root_session, self.role = f"operator@{self.project}", None, None, "operator"
            self.locator = os.path.normcase(str(self.path))
            bound = self.authority()
            require(bound is None or self.path.is_file(), "previously initialized research assets are unavailable")
            mode = "ro" if self.read_only else "rwc" if self.create and bound is None else "rw"
            db = sqlite3.connect(self.path.as_uri() + f"?mode={mode}", uri=True, timeout=4, isolation_level=None)
            self.stack.callback(db.close)
            self.db = db
            db.row_factory = sqlite3.Row
            db.execute("PRAGMA foreign_keys=ON")
            if self.create and db.execute("PRAGMA user_version").fetchone()[0] == 0:
                self.initialize()
            require(db.execute("PRAGMA application_id").fetchone()[0] == APP_ID and
                    db.execute("PRAGMA user_version").fetchone()[0] == SCHEMA_VERSION, "unsupported research asset database")
            identity = db.execute("SELECT hex(secret) FROM asset_import_key WHERE singleton=1").fetchone()
            require(identity is not None, "research asset identity unavailable")
            self.anchor = fingerprint(["research-asset-authority", identity[0]])
            if bound is None:
                existing = self.authority(self.anchor)
                if existing is not None:
                    self.verify_authority(existing)
                elif self.create:
                    with self.network.transaction(write=True):
                        self.network.db.execute("""CREATE TABLE IF NOT EXISTS asset_authorities(
                            locator TEXT PRIMARY KEY, anchor TEXT NOT NULL UNIQUE,
                            event INTEGER NOT NULL, digest TEXT NOT NULL) WITHOUT ROWID""")
                        self.network.db.execute("INSERT OR IGNORE INTO asset_authorities VALUES(?,?,?,?)",
                                                (self.locator, self.anchor, *self.audit_tip()))
                bound = self.authority(self.anchor)
            self.verify_authority(bound)
            return self
        except BaseException:
            self.stack.close()
            raise

    def __exit__(self, *exc):
        return self.stack.__exit__(*exc)

    def authority(self, anchor=None):
        if not self.network.db.execute("SELECT 1 FROM sqlite_schema WHERE name='asset_authorities' AND type='table'").fetchone():
            return None
        return self.network.db.execute("""SELECT anchor,event,digest FROM asset_authorities
            WHERE locator=? OR anchor=? ORDER BY (locator=?) DESC LIMIT 1""",
                                       (self.locator, anchor, self.locator)).fetchone()

    def audit_tip(self):
        row = self.db.execute("SELECT * FROM asset_events ORDER BY seq DESC LIMIT 1").fetchone()
        return (row["seq"], fingerprint(list(row))) if row else (0, "")

    def verify_authority(self, bound):
        require(bound is not None and bound["anchor"] == self.anchor, "research asset authority belongs to a different database")
        if bound["event"]:
            row = self.db.execute("SELECT * FROM asset_events WHERE seq=?", (bound["event"],)).fetchone()
            require(row is not None and fingerprint(list(row)) == bound["digest"],
                    "research asset backup predates current authority or diverges from it")

    def initialize(self):
        import research_asset_migration

        self.db.execute("PRAGMA journal_mode=WAL")
        self.db.execute("BEGIN IMMEDIATE")
        try:
            if self.db.execute("PRAGMA user_version").fetchone()[0] == 0:
                require(not self.db.execute("SELECT 1 FROM sqlite_schema WHERE name NOT LIKE 'sqlite_%'").fetchone(),
                        "unrecognized database at the assets path")
                schemas = (SCHEMA, *(domain_module(domain).SCHEMA for domain in ASSET_DOMAINS), research_asset_migration.SCHEMA)
                for schema in schemas:
                    for statement in schema:
                        self.db.execute(statement)
                self.db.executemany("INSERT INTO asset_categories VALUES('rpg',?,1,?,NULL,NULL)", RPG_CATEGORIES.items())
                self.db.execute(f"PRAGMA application_id={APP_ID}")
                self.db.execute(f"PRAGMA user_version={SCHEMA_VERSION}")
            self.db.commit()
        except BaseException:
            self.db.rollback()
            raise

    def project_id(self, name):
        key = self.network.project_key(ident(name))
        require(self.network.db.execute("SELECT 1 FROM projects WHERE id=?", (key,)).fetchone() is not None,
                "research project unavailable")
        return key

    def project_path(self, project):
        row = self.network.db.execute("SELECT path FROM projects WHERE id=?", (project,)).fetchone()
        require(row is not None, "research project unavailable")
        path = Path(row[0]).resolve(strict=True)
        require(path_key(path) == row[0], "research project checkout changed")
        return path

    def allowed(self, project, scope):
        return self.network.allowed(self.project, project, scope)

    def audit(self, domain, action, asset, before=None, after=None, detail=None):
        return self.db.execute("""INSERT INTO asset_events(at,domain,action,asset,project,session,actor,authority,previous,current,detail)
            VALUES(?,?,?,?,?,?,?,?,?,?,?)""", (wall(), domain, action, asset, self.project, self.session, self.actor,
            "operator" if self.operator else "agent", before, after, json_text(detail or {}))).lastrowid

    @contextmanager
    def transaction(self, *, write=False, lock_grants=False):
        # Grant mutations and cross-project asset writes serialize in this order.
        with self.network.transaction(write=lock_grants):
            self.db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
            try:
                bound = self.authority(self.anchor)
                self.verify_authority(bound)
                yield
                if write and lock_grants:
                    event, digest = self.audit_tip()
                    if event != bound["event"]:
                        self.network.db.execute("UPDATE asset_authorities SET event=?,digest=? WHERE anchor=?",
                                                (event, digest, self.anchor))
                self.db.commit()
            except BaseException:
                self.db.rollback()
                raise

    def execute(self, domain, action, data, key=None):
        require(domain in (*ASSET_DOMAINS, "common") and isinstance(action, str) and isinstance(data, dict), "invalid assets operation")
        if domain == "rkg" and action.startswith("evidence:"):
            domain, action = "evidence", action.partition(":")[2]
        catch_up = domain == "common" and action == "maintenance_catch_up"
        if catch_up:
            require(self.origin is not None and self.role == "main" and key is None, "maintenance catch-up requires the owning main session")
        edge_read = domain == "rkg" and action == "edge" and data.get("action") == "get"
        preview = domain == "common" and ((action == "import_revert" and data.get("apply") is not True) or
                                          (action == "saved_search" and data.get("action") == "list"))
        writes = COMMON_WRITES if domain == "common" else domain_module(domain).WRITES
        write = not (edge_read or preview) and action in writes
        if write and not self.operator and not catch_up:
            require(key is not None, "writes require a stable operation key")
        if key is not None:
            text(key, 100, "operation key")
        with self.transaction(write=write, lock_grants=write and action not in {"maintain", "maintenance_catch_up", "maintenance_resolve", "ack"}):
            if key is None or not write:
                return self.dispatch(domain, action, data)
            args = (self.actor, domain, action, key)
            digest = fingerprint(data)
            receipt = self.db.execute("SELECT digest,event FROM asset_intents WHERE actor=? AND domain=? AND action=? AND key=?", args).fetchone()
            if receipt:
                require(receipt["digest"] == digest, "operation key already committed different input")
                return {"state": "already_applied", "event": receipt["event"]}
            result = self.dispatch(domain, action, data)
            event = self.audit(domain, "committed", None, detail={"operation": action})
            self.db.execute("INSERT INTO asset_intents VALUES(?,?,?,?,?,?)", (*args, digest, event))
            return dict(result, committed_event=event)

    def dispatch(self, domain, action, data):
        if action == "help" and domain in DOMAINS:
            keys(data, "", "research asset tool help")
            if domain == "rpg":
                return {
                    "effective": {}, "conflicts": {}, "list": {"limit": 20},
                    "get": {"id": "rule-id", "version": 1}, "history": {"id": "rule-id"},
                    "diff": {"id": "rule-id", "from": 1, "to": 2}, "impact": {"id": "rule-id", "version": 2},
                    "propose": {"id": "new-id", "expected": 0, "scope": "global", "level": "DEFAULT",
                                "title": "Rule name", "summary": "Brief instruction", "body": "Full rule"},
                    "revise": {"id": "rule-id", "expected": 2, "changes": {"summary": "New execution summary"}},
                    "rollback": {"id": "rule-id", "expected": 3, "version": 1, "reason": "Why the previous rule should return"},
                    "scopes": ["global", "project", "stage", "session"], "levels": ["HARD", "DEFAULT", "GUIDANCE"],
                    "scope_fields": {"global": [], "project": ["projects?"], "session": ["projects?", "session?"],
                                     "stage": ["projects?", "stage:{start_condition,completion_condition,exit_condition}"]},
                    "writes_require_key": True, "expected_is_current_head": True, "activation_requires_operator_approval": True,
                }
            return {"get": {"id": "node-id"}, "search": {"query": "terms", "limit": 8}, "kinds": list(domain_module("rkg").KINDS),
                    "create": {"id": "new-id", "kind": "experiment_result", "title": "Result title", "body": "Bounded observation",
                               "evidence": [["evidence-id", 1]]},
                    "revise": {"id": "node-id", "expected": 1, "body": "Observation and its limits", "reason": "Evidence reviewed"},
                    "edge": {"action": "create", "kind": "derived_from", "source": "new-id", "target": "node-id", "reason": "Track origin"},
                    "graph": {"id": "node-id", "mode": "ancestors", "depth": 2},
                    "evidence:open": {"id": "evidence-id", "version": 1},
                    "evidence:append": {"expected": 0, "source": {"kind": "task", "id": "task-id", "version": 1}},
                    "common:maintenance": {}, "common:updates": {}, "common:ack": {"cursor": 1},
                    "common:maintenance_resolve": {"event": 1, "node": "node-id"}, "writes_require_key": True}
        if domain in ASSET_DOMAINS:
            return domain_module(domain).dispatch(self, action, data)
        require(domain == "common", "unknown assets domain")
        if action == "projects":
            keys(data, "", "projects")
            return {"project": self.project, "session": self.session, "operator": self.operator,
                    "projects": [{"id": row[0], "label": self.network.project_name(row[0])}
                                 for row in self.network.db.execute("SELECT id FROM projects ORDER BY id")
                                 if self.operator or any(self.allowed(row[0], scope) for scope in ASSET_SCOPES)]}
        if action == "categories":
            keys(data, "domain", "categories")
            lane = data.get("domain")
            require(lane in DOMAINS, "choose rpg or rkg categories")
            return {"categories": [dict(row) for row in self.db.execute(
                "SELECT id,version,label,parent,redirect FROM asset_categories WHERE domain=? ORDER BY id", (lane,))]}
        if action == "category":
            return self.category(data)
        if action == "saved_search":
            return self.saved_search(data)
        if action == "batch":
            keys(data, "operations", "batch")
            operations = data.get("operations")
            require(isinstance(operations, list) and 0 < len(operations) <= MAX_BATCH, "batch requires 1..32 operations")
            results = []
            for item in operations:
                keys(item, "domain operation data", "batch item")
                lane, op, payload = item.get("domain"), item.get("operation"), item.get("data", {})
                require(lane in ASSET_DOMAINS and op in domain_module(lane).WRITES and isinstance(payload, dict), "batch accepts assets writes")
                results.append(self.dispatch(lane, op, payload))
            return {"results": results}
        if action in {"import_preview", "import_apply", "import_revert", "export"}:
            import research_asset_migration as migration

            handlers = {"import_preview": migration.preview, "import_apply": migration.apply,
                        "import_revert": migration.revert, "export": migration.export}
            return handlers[action](self, data)
        if action in ("policy", "principle_status"):
            keys(data, "", "current research policy")
            return self.policy(status=action == "principle_status")
        if action == "maintain":
            keys(data, "", "maintenance")
            self.maintain()
            return self.maintenance()
        if action == "maintenance_catch_up":
            keys(data, "", "maintenance catch-up")
            return self.maintain()
        if action == "maintenance":
            keys(data, "", "maintenance")
            return self.maintenance()
        if action == "maintenance_resolve":
            return self.resolve_maintenance(data)
        if action == "audit":
            keys(data, "domain before limit", "asset audit")
            lane = data.get("domain")
            require(lane is None or lane in self.modules, "unknown audit domain")
            before = bounded_int(data.get("before", 2**53 - 1), 1, 2**53 - 1, "event cursor")
            limit = bounded_int(data.get("limit", 32), 1, 100, "audit page size")
            items = [{**dict(row), "detail": json.loads(row["detail"])} for row in self.db.execute("""SELECT *
                FROM asset_events WHERE project=? AND seq<? AND (? IS NULL OR domain=?) AND (? OR actor=?)
                ORDER BY seq DESC LIMIT ?""", (self.project, before, lane, lane, self.operator, self.actor, limit + 1))]
            return {"items": items[:limit], "next_before": items[limit - 1]["seq"] if len(items) > limit else None}
        if action == "decision":
            return self.decision(data)
        if action in {"subscribe", "updates", "ack"}:
            return self.subscription(action, data)
        raise TaskError("unknown assets operation")

    def category(self, data):
        require(self.operator, "operator authorization required for taxonomy changes")
        keys(data, "domain id expected label parent redirect", "category")
        domain = data.get("domain")
        require(domain in DOMAINS, "invalid category domain")
        category = ident(data.get("id"))
        expected = bounded_int(data.get("expected"), 0, 2**31 - 2, "expected version")
        current = self.db.execute("SELECT * FROM asset_categories WHERE domain=? AND id=?", (domain, category)).fetchone()
        require((current["version"] if current else 0) == expected, "category version conflict")
        label = text(data.get("label", current["label"] if current else None), 100, "category label")
        parent = data.get("parent", current["parent"] if current else None)
        redirect = data.get("redirect", current["redirect"] if current else None)
        parent = ident(parent) if parent is not None else None
        redirect = ident(redirect) if redirect is not None else None
        frontier = [relation for relation in (parent, redirect) if relation is not None]
        visited = set()
        while frontier:
            relation = frontier.pop()
            require(relation != category and len(visited) < 128, "category cycle or excessive hierarchy")
            if relation in visited:
                continue
            visited.add(relation)
            row = self.db.execute("SELECT parent,redirect FROM asset_categories WHERE domain=? AND id=?", (domain, relation)).fetchone()
            require(row is not None, "category target unavailable")
            frontier.extend(value for value in row if value is not None)
        self.db.execute("""INSERT INTO asset_categories VALUES(?,?,?,?,?,?) ON CONFLICT(domain,id) DO UPDATE
            SET version=excluded.version,label=excluded.label,parent=excluded.parent,redirect=excluded.redirect""",
                        (domain, category, expected + 1, label, parent, redirect))
        result = {"id": category, "version": expected + 1, "label": label, "parent": parent, "redirect": redirect}
        self.audit(domain, "category", category, expected or None, expected + 1, result)
        return result

    def saved_search(self, data):
        require(self.operator, "saved searches are managed by the operator")
        action = data.get("action")
        if action == "list":
            keys(data, "action", "saved search list")
            if not self.db.execute("SELECT 1 FROM sqlite_schema WHERE name='asset_saved_searches'").fetchone():
                return {"searches": []}
            return {"searches": [{**dict(row), "filters": json.loads(row["filters"])} for row in self.db.execute(
                "SELECT id,name,revision,filters FROM asset_saved_searches WHERE project=? ORDER BY name_key", (self.project,))]}
        require(action in ("save", "delete"), "unknown saved search action")
        keys(data, "action id expected name filters" if action == "save" else "action id expected", "saved search")
        self.db.execute(SAVED_SEARCHES)
        asset = ident(data["id"]) if "id" in data else "search-" + uuid4().hex
        old = self.db.execute("SELECT revision FROM asset_saved_searches WHERE project=? AND id=?", (self.project, asset)).fetchone()
        expected = bounded_int(data.get("expected", 0), 0, 2**31 - 2, "saved search revision")
        require((old[0] if old else 0) == expected, "stale saved search revision")
        if action == "delete":
            require(old is not None, "saved search unavailable")
            self.db.execute("DELETE FROM asset_saved_searches WHERE project=? AND id=?", (self.project, asset))
            self.audit("common", "saved_search_delete", asset, expected)
            return {"id": asset, "deleted": True}
        name = text(data.get("name"), 80, "search name").strip()
        require(name.isprintable(), "search name must be one line")
        require(not self.db.execute("SELECT 1 FROM asset_saved_searches WHERE project=? AND name_key=? AND id<>?",
                                    (self.project, name.casefold(), asset)).fetchone(), "saved search name already exists")
        if old is None:
            count = self.db.execute("SELECT count(*) FROM asset_saved_searches WHERE project=?", (self.project,)).fetchone()[0]
            require(count < 64, "project already has 64 saved searches")
        filters = data.get("filters")
        require(isinstance(filters, dict) and not {"limit", "cursor"}.intersection(filters), "save only search filters")
        self.dispatch("rkg", "search", {**filters, "limit": 1})
        self.db.execute("""INSERT INTO asset_saved_searches VALUES(?,?,?,?,?,?) ON CONFLICT(project,id) DO UPDATE SET
            name=excluded.name,name_key=excluded.name_key,revision=excluded.revision,filters=excluded.filters""",
                        (self.project, asset, name, name.casefold(), expected + 1, json_text(filters)))
        self.audit("common", "saved_search_save", asset, expected or None, expected + 1)
        return {"id": asset, "name": name, "revision": expected + 1, "filters": filters}


    def policy(self, *, status):
        # Recheck the native actor in the same registry read transaction as grants and policy.
        if self.origin is not None:
            self.network.identity(self.origin)
        rpg = domain_module("rpg")
        service = rpg.Principles(self)
        snapshot = service.effective({})
        if not status:
            return {"policy": snapshot, "checked_at": service.now, "anchor": self.anchor, "locator": self.locator}
        pending = self.db.execute(f"""SELECT v.scope,v.released,v.session,v.policy,p.owner{rpg.VERSIONS}
            WHERE v.version=p.pending AND (p.owner=? OR v.scope='global' OR
                EXISTS (SELECT 1 FROM json_each(v.policy,'$.projects') WHERE value=?))""", (self.project, self.project))
        return {**snapshot, "project_label": self.network.project_name(self.project),
                "effective_count": len(snapshot["principles"]),
                "pending_count": sum(service.visible(row, service.own) for row in pending)}

    def maintain(self):
        """Turn committed unsealed research events into resumable review work."""
        from scientific_discovery import Discovery
        from research_project import Project

        completed = {"succeeded", "failed", "timeout", "research_task_finish"}
        relevant = completed | {"gate_attested", "gate_revoked"}
        try:
            with Store(self.checkout, read_only=True) as source:
                source.db.execute("BEGIN")
                head = source.db.execute("SELECT coalesce(max(seq),0) FROM events").fetchone()[0]
                found = self.db.execute("SELECT event FROM asset_cursors WHERE project=?", (self.project,)).fetchone()
                cursor = found[0] if found else max(0, head - 128)
                require(cursor <= head, "project ledger cursor is ahead of the source")
                events = source.db.execute("SELECT seq,at,task,name FROM events WHERE seq>? ORDER BY seq LIMIT 128", (cursor,)).fetchall()
                work = [row for row in events if row["task"] and row["name"] in relevant]
                if not events:
                    return {"cursor": cursor, "head": head}
                if work:
                    science = Discovery(source)
                    tasks = source.tasks() if science.ready() else {}
                    excluded = science.development_exclusions(tasks) if tasks else set()
                    project = Project(source)
                    completed_tasks = {row["task"] for row in work if row["name"] in completed and row["task"] not in excluded}
                    drafts = {row["task"]: (row["id"], row["digest"], project.revision(row["task"])) for row in source.db.execute(
                        "SELECT id,task,digest FROM ru_experiments WHERE json_type(body,'$.custodian') IS NULL")
                              if row["task"] in completed_tasks} if tasks and completed_tasks else {}
        except (OSError, sqlite3.Error, TaskError):
            return {"cursor": None, "head": None}
        proofs = 0
        for row in work:
            task, kind, seq = row["task"], row["name"], row["seq"]
            if task in excluded:
                continue
            draft = None
            if task in drafts and kind in completed:
                draft = "kg-run-" + fingerprint([self.project, task, seq])[:32]
                if not self.db.execute("SELECT 1 FROM rkg_nodes WHERE id=?", (draft,)).fetchone():
                    experiment, protocol, revision = drafts[task]
                    body = f"Project task {task} committed event #{seq} under protocol {experiment} ({protocol})."
                    evidence = []
                    if kind in {"succeeded", "research_task_finish"} and tasks[task]["state"] == "succeeded":
                        body += f" Original execution source: task {task}@{revision}. Review the actual outputs before drawing a scientific conclusion."
                        spec = tasks[task]["spec"]
                        if proofs < AUTO_PROOFS_PER_REFRESH and not (spec["deps"] or spec["inputs"] or spec["receipt"]):
                            proofs += 1
                            try:
                                size = sum(project_file(self.checkout, path).stat().st_size for path in spec["artifacts"])
                                if size <= AUTO_PROOF_BYTES:
                                    proof = self.dispatch("evidence", "append", {"source": {"kind": "task", "id": task, "version": revision}, "expected": 0})
                                    if proof["status"] == "verified":
                                        evidence.append([proof["id"], proof["version"]])
                            except (OSError, TaskError):
                                pass  # The source locator is retained for explicit inspection.
                    self.dispatch("rkg", "create", {"id": draft, "kind": "experiment_result", "title": f"Execution record · {experiment}",
                        "summary": f"Source experiment {experiment} recorded {kind}. Scientific review pending.",
                        "body": body, "evidence": evidence,
                        "category": "undecided", "fields": {"protocol": experiment}, "visibility": "private"})
                    self.audit("rkg", "draft_from_execution", draft, after=1, detail={"event": seq, "task": task, "kind": kind})
            self.db.execute("INSERT OR IGNORE INTO asset_maintenance VALUES(?,?,?,?,?,?,NULL)",
                            (self.project, seq, kind, task, row["at"], draft))
        self.db.execute("INSERT INTO asset_cursors VALUES(?,?) ON CONFLICT(project) DO UPDATE SET event=excluded.event",
                        (self.project, events[-1]["seq"]))
        return {"cursor": events[-1]["seq"], "head": head}

    def maintenance(self):
        pending = self.db.execute("""SELECT m.event,m.kind,m.task,m.observed,m.draft,
                v.version AS draft_version,v.visibility AS draft_visibility,v.status AS draft_status
            FROM asset_maintenance m
            LEFT JOIN rkg_nodes n ON n.id=m.draft AND n.project=m.project
            LEFT JOIN rkg_node_versions v ON v.id=n.id AND v.version=n.version
            WHERE m.project=? AND m.resolved IS NULL ORDER BY m.event DESC LIMIT 8""", (self.project,))
        return {"items": [dict(row) for row in pending]}

    def resolve_maintenance(self, data):
        keys(data, "event node reason", "maintenance resolution")
        event = bounded_int(data.get("event"), 1, 2**53 - 1, "source event")
        if data.get("node"):
            node = ident(data["node"])
            record = self.dispatch("rkg", "get", {"id": node})
            require(record.get("project") == self.project, "resolve maintenance with a record owned by this project")
            resolution = {"node": node, "version": record["version"]}
        else:
            resolution = {"reason": text(data.get("reason"), 300, "maintenance rationale")}
        changed = self.db.execute("UPDATE asset_maintenance SET resolved=? WHERE project=? AND event=? AND resolved IS NULL",
                                 (json_text(resolution), self.project, event)).rowcount
        require(changed == 1, "pending research event unavailable")
        self.audit("rkg", "maintenance_resolved", resolution.get("node"), detail={"event": event, **resolution})
        return {"event": event, "resolution": resolution}

    def decision(self, data):
        keys(data, "kind subject reason knowledge", "research decision")
        kind = ident(data.get("kind"))
        subject = text(data.get("subject"), 120, "decision subject")
        refs = data.get("knowledge", [])
        require(isinstance(refs, list) and len(refs) <= 16, "decision accepts at most 16 knowledge references")
        for ref in refs:
            verify_knowledge(self, ref)
        task_kind = "experiment" if kind == "science-experiment" else kind
        snapshot = self.dispatch("rpg", "effective", {"task_kind": task_kind})
        require(not snapshot.get("blocked"), "unresolved HARD principle conflict")
        pins = principle_pins(snapshot)
        detail = {"kind": kind, "subject": subject, "reason": text(data.get("reason"), 1200, "decision reason"),
                  "principles": pins, "knowledge": refs}
        return {"event": self.audit("rpg", "decision", None, detail=detail), **detail}

    def subscription(self, action, data):
        if action == "subscribe":
            keys(data, "ids projects tags importance", "asset subscription")
            filters = {}
            for dimension in ("ids", "projects", "tags"):
                values = data.get(dimension, [])
                require(isinstance(values, list) and len(values) <= 16, "subscription dimension accepts up to sixteen values")
                parser = self.project_id if dimension == "projects" else ident
                filters[dimension] = sorted(set(map(parser, values)))
            filters["importance"] = bounded_int(data.get("importance", 0), 0, 100, "minimum importance")
            head = self.db.execute("SELECT coalesce(max(seq),0) FROM asset_events").fetchone()[0]
            self.db.execute("""INSERT INTO asset_subscriptions VALUES(?,?,?,?) ON CONFLICT(actor) DO UPDATE SET
                filter=excluded.filter,cursor=excluded.cursor""", (self.actor, self.project, json_text(filters), head))
            return {"filter": filters, "cursor": head}
        row = self.db.execute("SELECT filter,cursor FROM asset_subscriptions WHERE actor=?", (self.actor,)).fetchone()
        if row is None:
            return {"items": [], "cursor": 0}
        if action == "ack":
            keys(data, "cursor", "asset update acknowledgement")
            head = self.db.execute("SELECT coalesce(max(seq),0) FROM asset_events").fetchone()[0]
            cursor = bounded_int(data.get("cursor"), row["cursor"], max(head, row["cursor"]), "update cursor")
            self.db.execute("UPDATE asset_subscriptions SET cursor=? WHERE actor=?", (cursor, self.actor))
            return {"cursor": cursor}
        keys(data, "", "asset updates")
        filters = json.loads(row["filter"])
        items, cursor = [], row["cursor"]
        rows = self.db.execute("SELECT * FROM asset_events WHERE seq>? AND domain='rkg' AND asset IS NOT NULL ORDER BY seq LIMIT 128", (cursor,))
        for event in rows:
            cursor = event["seq"]
            if filters["ids"] and event["asset"] not in filters["ids"]:
                continue
            if filters["projects"] and event["project"] not in filters["projects"]:
                continue
            try:
                record = self.dispatch("rkg", "get", {"id": event["asset"]})
            except TaskError:
                continue
            record = record.get("node", record)
            if filters["tags"] and not set(filters["tags"]).intersection(record.get("tags", [])):
                continue
            if record.get("importance", 0) < filters["importance"]:
                continue
            items.append({"event": cursor, "id": event["asset"], "version": event["current"], "action": event["action"]})
            if len(items) == 8:
                break
        return {"items": items, "cursor": cursor}


def principle_pins(snapshot):
    return {"digest": snapshot["digest"], "versions": [[row["id"], row["version"]] for row in snapshot["principles"]]}


def verify_knowledge(assets, ref):
    from research_graph import Graph

    keys(ref, "id version", "experiment knowledge reference")
    asset = ident(ref.get("id"))
    version = bounded_int(ref.get("version"), 1, 2**31 - 1, "knowledge version")
    graph = Graph(assets)
    try:
        current = graph.subject("node", asset, active=True)
        require(current["version"] == version and current["status"] not in {"archived", "superseded"},
                "experiment knowledge version is no longer current")
        require(all(graph.evidence(item, revision)["status"] in ("verified", "unverified")
                    for item, revision, _ in graph.pins("node", asset, version)),
                "experiment knowledge evidence is unavailable or has changed")
    finally:
        graph.close()


def reviewed_release_proof(store, ref, task, review_event):
    """Tie a released summary to the approved RKG revision of this source review."""
    from research_graph import Graph
    from research_graph_evidence import reference
    from research_project import Project

    keys(ref, "id version", "reviewed RKG release reference")
    asset = ident(ref.get("id"))
    version = bounded_int(ref.get("version"), 1, 2**31 - 1, "RKG release version")
    path = os.environ.get("OMP_RU_ASSETS_DB") or store.knowledge_path.with_name("research-assets.sqlite")
    network = (os.environ.get("OMP_RU_ASSETS_NETWORK") or store.network_path or
               store.knowledge_path.with_name("collaboration.sqlite"))
    with Assets(path, network, store.project, operator=True, read_only=True) as assets, assets.transaction():
        assets.network.knowledge = store.knowledge_path
        require(store.setting("rpg_catalog") in (None, assets.anchor), "RKG release authority changed")
        graph = Graph(assets)
        try:
            row = graph.subject("node", asset, own=True, active=True)
            require(row["version"] == version and row["status"] not in {"archived", "superseded"} and
                    graph.assessment("node", row) == ("verified", "approved"),
                    "RKG release requires a current independently approved revision")
            exact = {"kind": "review", "project": assets.project, "id": task, "version": Project(store).revision(task),
                     "gate": "acceptance", "review": review_event}
            approved = set(graph.approved_pins("node", row))
            for review in graph.qualified_reviews("node", row):
                pins = set(map(tuple, json.loads(review["evidence"])))
                if review["decision"] == "approve" and pins <= approved:
                    for name, revision in sorted(pins):
                        _, source = reference(assets, name, revision, assets.project)
                        if exact == source:
                            return fingerprint([assets.anchor, asset, version, name, revision])
            raise TaskError("RKG approval does not cite the exact source task review")
        finally:
            graph.close()


def freeze_principles(store, task, origin, refs):
    """Pin current policy in the same project transaction as formal registration."""
    path = os.environ.get("OMP_RU_ASSETS_DB")
    enrolled = store.setting("rpg_catalog")
    require(isinstance(refs, list) and len(refs) <= 16, "choose up to 16 exact RKG revisions")
    if not path:
        require(enrolled is None and not refs, "RPG authority unavailable for this governed project")
        return None
    network = os.environ.get("OMP_RU_ASSETS_NETWORK")
    require(network, "research governance needs a verified project registry")
    with Assets(path, network, store.project, origin=origin, operator=origin is None) as assets, assets.transaction():
        require(enrolled in (None, assets.anchor), "experiment governance catalog changed")
        effective = assets.dispatch("rpg", "effective", {"task_kind": "experiment"})
        require(not effective.get("blocked"), "unresolved HARD principle conflict")
        pins = principle_pins(effective)
        if origin is not None:
            pins["session"] = assets.session
        for ref in refs:
            verify_knowledge(assets, ref)
        if refs:
            pins["knowledge"] = refs
        if enrolled is None:
            store.set("rpg_catalog", assets.anchor)
    existing = store.setting(f"rpg_experiment:{task}")
    if existing is not None:
        require(existing == pins, "experiment already frozen under a different set of principles")
    else:
        store.set(f"rpg_experiment:{task}", pins)
        store.event(task, "rpg_experiment_frozen", pins)
    return pins


def check_governed_experiment(store, pins):
    path, network = (os.environ.get(key) for key in ("OMP_RU_ASSETS_DB", "OMP_RU_ASSETS_NETWORK"))
    require(path and network, "RPG authority unavailable for this governed experiment")
    with Assets(path, network, store.project, operator=True) as assets, assets.transaction():
        require(store.setting("rpg_catalog") in (None, assets.anchor), "experiment governance catalog changed")
        ctx = {"task_kind": "experiment"}
        if pins.get("session"):
            ctx["session"] = pins["session"]
        effective = assets.dispatch("rpg", "effective", ctx)
        require(not effective.get("blocked"), "unresolved HARD principle conflict")
        for ref in pins.get("knowledge", []):
            verify_knowledge(assets, ref)


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", type=Path, required=True)
    parser.add_argument("--network", type=Path, required=True)
    parser.add_argument("--project", type=Path, required=True)
    parser.add_argument("domain")
    parser.add_argument("operation", nargs="?")
    parser.add_argument("input", nargs="?", type=Path)
    parser.add_argument("--key")
    parser.add_argument("--initial", choices=DOMAINS, default="rpg")
    parser.add_argument("--session")
    parser.add_argument("--language", choices=("zh-CN", "en"), help="workbench language (defaults to the browser language)")
    args = parser.parse_args(argv)
    try:
        if args.domain in {"backup", "check", "restore"}:
            import research_asset_migration as migration

            if args.domain == "check":
                require(args.operation is None, "check uses the installed DB")
                result = migration.check(args.db)
            else:
                require(args.operation, "choose a new backup or recovery file")
                file = Path(args.operation).resolve()
                if args.domain == "backup":
                    result = migration.backup(args.db, file)
                else:
                    require(args.input is not None, "restore requires a new database destination")
                    result = migration.restore(file, args.input.resolve())
        elif args.domain == "web":
            from research_assets_web import serve

            with Assets(args.db, args.network, args.project, operator=True, create=True) as initialized:
                origin = None
                if args.session:
                    actor = initialized.network.db.execute("SELECT * FROM actors WHERE project=? AND session=? AND role='main'",
                                                           (initialized.project, args.session)).fetchone()
                    require(actor is not None, "open the workbench from a registered main session")
                    origin = {"session": actor["session"], "root": actor["root"], "native": actor["native"], "role": "main", "depth": 0}
                opening = {"project": initialized.project, "label": initialized.network.project_name(initialized.project), "session": args.session}
                if args.language:
                    opening["language"] = args.language

            def dispatch(domain, operation, data, key=None):
                with Assets(args.db, args.network, args.project, operator=True, origin=origin) as store:
                    return store.execute(domain, operation, data, key)

            serve(dispatch, args.initial, opening)
            return 0
        elif args.domain == "native":
            request = object_input(sys.stdin.buffer.read(MAX_REQUEST + 1))
            keys(request, "origin domain operation data key", "native assets request")
            policy = request["domain"] == "common" and request["operation"] in {"policy", "principle_status"}
            with Assets(args.db, args.network, args.project, origin=request["origin"], read_only=policy) as store:
                result = store.execute(request["domain"], request["operation"], request.get("data", {}), request.get("key"))
        else:
            with Assets(args.db, args.network, args.project, operator=True, create=True) as store:
                if args.domain == "prepare":
                    result = {"ready": True, "project": store.project}
                else:
                    data = {}
                    if args.input:
                        with args.input.open("rb") as stream:
                            data = object_input(stream.read(MAX_REQUEST + 1))
                    result = store.execute(args.domain, args.operation, data, args.key)
        print(json_text(result))
        return 0
    except TaskError as error:
        print(str(error), file=sys.stderr)
    except (OSError, KeyError, ValueError, TypeError, sqlite3.Error):
        print("Research asset operation unavailable. Inspect the durable record before retrying.", file=sys.stderr)
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
