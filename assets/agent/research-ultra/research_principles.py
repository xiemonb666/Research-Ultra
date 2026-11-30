"""Versioned research policy. The asset envelope owns authorization origins and transactions."""

from __future__ import annotations

from collections import defaultdict, deque
from difflib import unified_diff
from itertools import combinations
import json
from typing import NamedTuple

from task_protocol import KEY, TaskError, bounded_int, clean_label, fingerprint, ident, json_text, keys, require, wall

SCHEMA = (
    """CREATE TABLE rpg_principles(
        id TEXT PRIMARY KEY, owner TEXT NOT NULL, head INTEGER NOT NULL, current INTEGER, pending INTEGER
    ) WITHOUT ROWID""",
    """CREATE TABLE rpg_versions(
        id TEXT NOT NULL REFERENCES rpg_principles(id), version INTEGER NOT NULL,
        title TEXT NOT NULL, summary TEXT NOT NULL, body TEXT NOT NULL, reason TEXT NOT NULL,
        scope TEXT NOT NULL, level TEXT NOT NULL, state TEXT NOT NULL, released INTEGER NOT NULL, priority INTEGER NOT NULL,
        category TEXT, session TEXT, starts_at REAL, expires_at REAL, policy TEXT NOT NULL,
        event INTEGER NOT NULL UNIQUE REFERENCES asset_events(seq), PRIMARY KEY(id,version)
    ) WITHOUT ROWID""",
    """CREATE TABLE rpg_current_targets(
        project TEXT NOT NULL, id TEXT NOT NULL, version INTEGER NOT NULL, PRIMARY KEY(project,id),
        FOREIGN KEY(id,version) REFERENCES rpg_versions(id,version)
    ) WITHOUT ROWID""",
    "CREATE INDEX rpg_current_target_id ON rpg_current_targets(id)",
    "CREATE INDEX rpg_inventory ON rpg_versions(scope,level,category,id,version)",
    """CREATE TABLE rpg_exceptions(
        grant_event INTEGER PRIMARY KEY REFERENCES asset_events(seq), id TEXT NOT NULL,
        version INTEGER NOT NULL, project TEXT NOT NULL, session TEXT, expires_at REAL NOT NULL,
        revoked INTEGER REFERENCES asset_events(seq), FOREIGN KEY(id,version) REFERENCES rpg_versions(id,version)
    )""",
    """CREATE INDEX rpg_live_exceptions ON rpg_exceptions(project,id,version,expires_at)
       WHERE revoked IS NULL""",
    "CREATE INDEX rpg_exceptions_version ON rpg_exceptions(id,version,grant_event DESC)",
)

WRITES = {"propose", "revise", "approve", "reject", "state", "rollback", "copy", "start_stage", "complete_stage", "exception"}
SCOPES = ("global", "project", "stage", "session")
LEVELS = ("HARD", "DEFAULT", "GUIDANCE")
PRIVATE = ("proposed", "rejected")
TERMINAL = ("deleted", "completed", "exited")
TIMED = ("active", "paused", "scheduled")
STATES = (*PRIVATE, *TERMINAL, *TIMED, "archived", "expired")
CONTEXT = "project session actor task_kind"
VERSION_MAX = 2**31 - 1
EVENT_MAX = 2**53 - 1
CARD = ("id", "version", "title", "summary", "scope", "level")
COLUMNS = ("title", "summary", "body", "reason", "scope", "level", "priority", "category", "session", "starts_at", "expires_at")
STRUCTURED = ("projects", "cohort", "stage", "tags", "effect", "conflicts", "dependencies", "supersedes", "allow_exceptions")
FIELDS = " ".join((*COLUMNS, *STRUCTURED))
META = ("v.id,v.version,v.title,v.summary,v.scope,v.level,v.state,v.released,v.priority,v.category,v.session,"
        "v.starts_at,v.expires_at,v.policy,v.event,p.owner,p.head,p.current,p.pending")
VERSIONS = " FROM rpg_versions v JOIN rpg_principles p USING(id)"
CARD_META = META + ",stamp.at"
CARD_FROM = VERSIONS + " JOIN asset_events stamp ON stamp.seq=v.event"


class Context(NamedTuple):
    project: str
    session: str | None
    root: str | None
    actor: str | None
    role: str | None
    task_kind: str | None


def text(value, limit, name, *, line=False):
    require(isinstance(value, str) and 0 < len(value) <= limit and value.strip()
            and all(c.isprintable() or (not line and c in "\r\n\t") for c in value), f"invalid {name}")
    return value.strip() if line else value


def session_id(value):
    require(isinstance(value, str) and value and clean_label(value) == value, "invalid native session ID")
    return value


def timestamp(value, name):
    if value is not None:
        require(type(value) in (float, int) and 0 < value <= 253402300799, f"invalid {name}; use UTC epoch seconds")
    return value


def names(raw, name, *, limit=16, parse=ident):
    require(isinstance(raw, list) and len(raw) <= limit, f"{name} accepts up to {limit} values")
    result = sorted(set(map(parse, raw)))
    require(len(result) == len(raw), f"duplicate {name} value")
    return result


def version(value):
    return bounded_int(value, 1, VERSION_MAX, "principle version")


def elapsed(row, now):
    return row["expires_at"] is not None and now >= row["expires_at"]


def display_state(row, now):
    if row["state"] in TIMED and elapsed(row, now):
        return "expired"
    if row["state"] == "active" and row["starts_at"] is not None and now < row["starts_at"]:
        return "scheduled"
    return row["state"]


def policy(row):
    return json.loads(row["policy"])


def document(row):
    return {**{name: row[name] for name in COLUMNS}, **policy(row)}


def overlay(base, patch):
    if "scope" in patch and str(patch["scope"]).lower() != base["scope"]:
        # Scope selectors from the old kind are never reinterpreted as selectors for the new kind.
        base = {name: value for name, value in base.items() if name not in ("session", "stage", "projects")}
    return {**base, **patch}


def pins(rows):
    return [[row["id"], row["version"]] for row in rows]


class Principles:
    def __init__(self, store):
        self.store, self.db = store, store.db
        self.now = wall()
        self.grants = {}
        self.own = Context(store.project, store.session, store.root_session, store.actor, store.role, None)

    def governance(self, project, owner=None):
        source = self.store.project if owner is None else owner
        if source == project:
            return True
        key = (source, project)
        if key not in self.grants:
            self.grants[key] = (self.store.allowed(project, "governance") if owner is None
                                else self.store.network.allowed(source, project, "governance"))
        return self.grants[key]

    def project_id(self, name):
        project = self.store.project_id(name)
        require(self.governance(project), "research project unavailable for governance")
        return project

    def native(self, project, *, session=None, actor=None):
        if project == self.own.project and self.own.session is not None and (
            session is None or session == self.own.session
        ) and (actor is None or actor == self.own.actor):
            return self.own
        clause, value = ("id", actor) if actor is not None else ("session", session)
        row = self.store.network.db.execute(
            f"SELECT id,session,root,role FROM actors WHERE project=? AND {clause}=?", (project, value)
        ).fetchone()
        require(row is not None and (session is None or session == row["session"]), "native session unavailable")
        require(self.store.operator or (project == self.own.project and row["root"] == self.store.root_session),
                "native session unavailable")
        return Context(project, row["session"], row["root"], row["id"], row["role"], None)

    def context(self, data):
        project = self.project_id(data["project"]) if "project" in data else self.own.project
        if "session" in data or "actor" in data:
            session = session_id(data["session"]) if "session" in data else None
            actor = ident(data["actor"]) if "actor" in data else None
            ctx = self.native(project, session=session, actor=actor)
        else:
            ctx = self.own if project == self.own.project else Context(project, None, None, None, None, None)
        return ctx._replace(task_kind=ident(data["task_kind"])) if "task_kind" in data else ctx

    def targets(self, row, spec, ctx):
        return row["scope"] == "global" or (
            ctx.project in spec["projects"] and self.governance(ctx.project, row["owner"])
            and (row["scope"] != "session" or row["session"] in (ctx.session, ctx.root))
        )

    def applies(self, row, spec, ctx):
        if not self.targets(row, spec, ctx):
            return False
        cohort = spec["cohort"]
        return (not cohort["roles"] or ctx.role in cohort["roles"]) and (
            not cohort["actors"] or ctx.actor in cohort["actors"]
        ) and (not cohort["task_kinds"] or ctx.task_kind is None or ctx.task_kind in cohort["task_kinds"])

    def visible(self, row, ctx, spec=None):
        if row is None:
            return False
        if row["released"] and row["scope"] == "global":
            return True
        if self.governance(row["owner"]) and (self.store.operator or row["scope"] != "session"):
            return True
        if not row["released"] and not self.governance(row["owner"]):
            return False
        return self.targets(row, spec if spec is not None else policy(row), ctx)

    def row(self, item, revision, *, full=False):
        if revision is None:
            return None
        columns = CARD_META + (",v.body,v.reason" if full else "")
        return self.db.execute(f"SELECT {columns}{CARD_FROM} WHERE v.id=? AND v.version=?", (item, revision)).fetchone()

    def exact(self, item, revision, ctx, *, full=False):
        row = self.row(item, revision, full=full)
        require(self.visible(row, ctx), "principle version unavailable")
        return row

    def summary(self, row):
        result = {name: row[name] for name in CARD}
        result.update(state=display_state(row, self.now), recorded_state=row["state"], released=bool(row["released"]),
                      category=row["category"], priority=row["priority"],
                      starts_at=row["starts_at"], expires_at=row["expires_at"], event=row["event"], at=row["at"], owner=row["owner"])
        spec = policy(row)
        result.update(projects=spec["projects"], tags=spec["tags"], session=row["session"])
        if self.governance(row["owner"]) and (
            self.store.operator or row["scope"] != "session" or row["session"] in (self.own.session, self.own.root)
        ):
            result.update(head=row["head"], current=row["current"], pending=row["pending"])
        return result

    def head(self, data, *, new=False):
        item = ident(data.get("id"))
        expected = bounded_int(data.get("expected"), 0, VERSION_MAX - 1, "expected principle version")
        row = self.db.execute("SELECT * FROM rpg_principles WHERE id=?", (item,)).fetchone()
        if new:
            require(row is None and expected == 0, "principle version conflict")
            return {"id": item, "owner": self.own.project, "head": 0, "current": None, "pending": None}
        require(row is not None and self.governance(row["owner"]), "principle unavailable")
        require(row["head"] == expected, "principle version conflict")
        return row

    def category(self, value):
        if value is None:
            return None
        category = ident(value)
        require(self.db.execute("SELECT 1 FROM asset_categories WHERE domain='rpg' AND id=?", (category,)).fetchone(),
                "principle category unavailable")
        return category

    def check_targets(self, owner, projects):
        require(all(self.governance(project) and self.governance(project, owner) for project in projects),
                "governance authorization is required for every target project")

    def references(self, raw, item, name, *, explicit=False):
        require(isinstance(raw, list) and len(raw) <= 16, f"{name} accepts up to 16 references")
        result = {}
        for ref in raw:
            if explicit and isinstance(ref, str):
                target = ident(ref)
                revisions = self.db.execute("SELECT current,pending,head FROM rpg_principles WHERE id=?", (target,)).fetchone()
                require(revisions is not None and any(self.visible(self.row(target, number), self.own) for number in revisions),
                        "competing principle unavailable")
                normalized = target
            else:
                require(isinstance(ref, list) and len(ref) == 2, f"{name} references must be [id, version]")
                target, number = ident(ref[0]), version(ref[1])
                row = self.exact(target, number, self.own)
                if not explicit:
                    require(row["released"], f"{name} must refer to an approved revision")
                normalized = [target, number]
            require(target != item and target not in result, f"self or duplicate {name} reference")
            result[target] = normalized
        return [result[key] for key in sorted(result)]

    def normalize(self, item, raw, owner, *, baseline=None):
        scope, level = raw.get("scope", "project"), raw.get("level", "DEFAULT")
        require(isinstance(scope, str) and scope.lower() in SCOPES, "use scope: global, project, stage or session")
        require(isinstance(level, str) and level.upper() in LEVELS, "use level: HARD, DEFAULT or GUIDANCE")
        scope, level = scope.lower(), level.upper()
        projects = names(raw.get("projects", [] if scope == "global" else [owner]), "target projects", parse=self.project_id)
        require((not projects if scope == "global" else bool(projects) if scope == "stage" else len(projects) == 1),
                "global has no targets, project/session need one target, and stage needs a nonempty project cohort")
        self.check_targets(owner, projects)
        session = raw.get("session")
        if scope == "session":
            session = session_id(session if session is not None else self.own.session)
            if baseline is None or (baseline["session"], baseline["projects"]) != (session, projects):
                self.native(projects[0], session=session)
        else:
            require(session is None, "only a session principle can name a session")
        stage = raw.get("stage")
        if scope == "stage":
            conditions = ("start_condition", "completion_condition", "exit_condition")
            keys(stage, " ".join(conditions), "stage conditions")
            stage = {name: text(stage.get(name), 1200, name) for name in conditions}
        else:
            require(stage is None, "stage conditions require stage scope")
        starts_at = timestamp(raw.get("starts_at"), "start time")
        expires_at = timestamp(raw.get("expires_at"), "expiry time")
        require(starts_at is None or expires_at is None or starts_at < expires_at, "principle window is empty")

        cohort = raw.get("cohort", {})
        keys(cohort, "roles actors task_kinds", "principle cohort")
        cohort = {name: names(cohort.get(name, []), f"cohort {name}") for name in ("roles", "actors", "task_kinds")}
        require(all(role in ("main", "research-collaborator", "research-challenger") for role in cohort["roles"]),
                "cohort requires verified native Agent roles")
        same_cohort = baseline is not None and (baseline["scope"], baseline["projects"], baseline["session"], baseline["cohort"]) == (
            scope, projects, session, cohort
        )
        for actor in cohort["actors"]:
            if actor == self.own.actor and self.own.session is not None:
                actor_project, actor_session, actor_root, actor_role = self.own.project, self.own.session, self.own.root, self.own.role
            else:
                actor_row = self.store.network.db.execute("SELECT project,session,root,role FROM actors WHERE id=?", (actor,)).fetchone()
                # The original submitter's verified origin may predate its network presence record.
                if actor_row is None and same_cohort:
                    continue
                require(actor_row is not None and self.governance(actor_row["project"]), "cohort actor unavailable")
                actor_project, actor_session, actor_root, actor_role = actor_row
            require((scope == "global" or actor_project in projects) and (session is None or session in (actor_session, actor_root))
                    and (not cohort["roles"] or actor_role in cohort["roles"]), "cohort actor is outside the principle scope")

        effect = raw.get("effect")
        if effect is not None:
            keys(effect, "key value", "declared policy effect")
            key, value = effect.get("key"), effect.get("value")
            require(isinstance(key, str) and KEY.fullmatch(key), "invalid policy effect key")
            require(type(value) in (bool, int, str), "effect value must be a boolean, integer, or string")
            if type(value) is int:
                bounded_int(value, -EVENT_MAX, EVENT_MAX, "effect value")
            if type(value) is str:
                value = text(value, 140, "effect value", line=True)
            effect = {"key": key.lower(), "value": value}
        exceptions = raw.get("allow_exceptions", False)
        require(type(exceptions) is bool and (not exceptions or level == "DEFAULT"), "only a DEFAULT principle may permit exceptions")
        reason = raw.get("reason", "")
        return {"title": text(raw.get("title"), 140, "principle title", line=True),
                "summary": text(raw.get("summary"), 480, "execution summary", line=True),
                "body": text(raw.get("body"), 16384, "principle body"),
                "reason": text(reason, 4000, "principle rationale") if reason != "" else "",
                "scope": scope, "level": level, "priority": bounded_int(raw.get("priority", 0), -100, 100, "principle priority"),
                "category": self.category(raw.get("category")), "session": session, "starts_at": starts_at, "expires_at": expires_at,
                "projects": projects, "cohort": cohort, "stage": stage, "tags": names(raw.get("tags", []), "tags"), "effect": effect,
                "conflicts": self.references(raw.get("conflicts", []), item, "conflicts", explicit=True),
                "dependencies": self.references(raw.get("dependencies", []), item, "dependencies"),
                "supersedes": self.references(raw.get("supersedes", []), item, "supersedes"), "allow_exceptions": exceptions}

    def operator(self):
        require(self.store.operator, "operator authorization required for formal principle changes")

    def opened(self, row):
        require(row is None or (row["state"] not in TERMINAL and not elapsed(row, self.now)),
                "closed or expired principle cannot be reactivated; make a new proposal with a new ID")

    def append(self, head, doc, state, action, *, publish=False, released=False, pending=False, clear_pending=False, detail=None):
        item, expected = head["id"], head["head"]
        number = expected + 1
        prev = head["current"] if publish else head["pending"]
        event = self.store.audit("rpg", action, item, prev, number, detail)
        if not expected:
            self.db.execute("INSERT INTO rpg_principles VALUES(?,?,0,NULL,NULL)", (item, head["owner"]))
        self.db.execute("""INSERT INTO rpg_versions(id,version,title,summary,body,reason,scope,level,priority,category,
                         session,starts_at,expires_at,policy,state,released,event) VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
                        (item, number, *(doc[name] for name in COLUMNS),
                         json_text({name: doc[name] for name in STRUCTURED}), state, released, event))
        current = number if publish else head["current"]
        proposal = number if pending else None if clear_pending else head["pending"]
        changed = self.db.execute("UPDATE rpg_principles SET head=?,current=?,pending=? WHERE id=? AND head=?",
                                  (number, current, proposal, item, expected)).rowcount
        require(changed == 1, "principle version conflict")
        if publish:
            self.db.execute("DELETE FROM rpg_current_targets WHERE id=?", (item,))
            if state == "active":
                targets = [""] if doc["scope"] == "global" else doc["projects"]
                self.db.executemany("INSERT INTO rpg_current_targets VALUES(?,?,?)", ((p, item, number) for p in targets))
        # The creator/operator has the mutation receipt even when the resulting scope differs from this session.
        return dict(self.summary(self.row(item, number)), head=number, current=current, pending=proposal)

    def propose(self, data):
        keys(data, f"id expected {FIELDS}", "principle proposal")
        head = self.head(data, new=True)
        doc = self.normalize(head["id"], data, head["owner"])
        return self.append(head, doc, "proposed", "propose", pending=True)

    def revise(self, data):
        keys(data, f"id expected changes {FIELDS}", "principle revision")
        head = self.head(data)
        current = self.row(head["id"], head["current"])
        self.opened(current)
        source = self.exact(head["id"], head["pending"] or head["current"] or head["head"], self.own, full=True)
        changed = {name: data[name] for name in data.keys() & set(FIELDS.split())}
        if "changes" in data:
            require(not changed, "use either changes or top-level revision fields")
            changed = data["changes"]
            keys(changed, FIELDS, "principle fields")
        require(bool(changed), "principle revision needs changed fields")
        base = document(source)
        doc = self.normalize(head["id"], overlay(base, changed), head["owner"], baseline=base)
        return self.append(head, doc, "proposed", "revise", pending=True, detail={"source": source["version"]})

    def review(self, op, data):
        keys(data, "id expected version reason", "principle review")
        self.operator()
        head = self.head(data)
        proposed = head["pending"]
        require(proposed is not None and ("version" not in data or version(data["version"]) == proposed),
                "pending principle version unavailable")
        draft = self.exact(head["id"], proposed, self.own, full=True)
        detail = {"source": proposed, "reason": text(data.get("reason"), 4000, "review rationale")}
        if op == "reject":
            return self.append(head, document(draft), "rejected", op, clear_pending=True, detail=detail)
        current = self.row(head["id"], head["current"])
        self.opened(current)
        require(not elapsed(draft, self.now), "cannot approve an expired principle version")
        base = document(draft)
        doc = self.normalize(head["id"], base, head["owner"], baseline=base)
        stage_scope = doc["scope"] == "stage"
        state = "paused" if current is not None and current["state"] == "paused" else "active"
        if stage_scope:
            old = policy(current) if current is not None and current["scope"] == "stage" else None
            same_stage = old is not None and all(doc[name] == old[name] for name in ("projects", "stage", "cohort")) and all(
                doc[name] == current[name] for name in ("starts_at", "expires_at")
            )
            if not same_stage or current["state"] not in ("active", "paused"):
                state = "scheduled"
        return self.append(head, doc, state, op, publish=True, released=True, clear_pending=True, detail=detail)

    def state(self, data):
        keys(data, "id expected state reason", "principle state")
        self.operator()
        head = self.head(data)
        row = self.exact(head["id"], head["current"] or head["pending"] or head["head"], self.own, full=True)
        target = data.get("state")
        allowed = {"proposed": ("archived", "deleted"), "rejected": ("archived", "deleted"),
                   "scheduled": ("archived", "deleted"), "active": ("paused", "archived", "deleted"),
                   "paused": ("active", "archived", "deleted"), "archived": ("deleted",),
                   "completed": ("deleted",), "exited": ("deleted",)}
        require(target in allowed.get(row["state"], ()), "invalid principle state transition")
        doc = document(row)
        if target in ("active", "paused"):
            self.opened(row)
            self.check_targets(head["owner"], doc["projects"])
        return self.append(head, doc, target, "state", publish=True, released=row["released"], clear_pending=target in ("archived", "deleted"),
                           detail={"reason": text(data.get("reason"), 4000, "state rationale"), "source": row["version"]})

    def transition_stage(self, op, data):
        keys(data, "id expected reason" if op == "start_stage" else "id expected reason outcome", "stage transition")
        self.operator()
        head = self.head(data)
        row = self.exact(head["id"], head["current"], self.own, full=True)
        require(row["scope"] == "stage", "principle is outside stage scope")
        doc = document(row)
        start = op == "start_stage"
        outcome = "active" if start else data.get("outcome", "completed")
        if start:
            self.opened(row)
            require(row["state"] == "scheduled" and (row["starts_at"] is None or row["starts_at"] <= self.now),
                    "stage is outside its approved start conditions or time window")
            self.check_targets(head["owner"], doc["projects"])
        else:
            require((outcome == "completed" and row["state"] in ("active", "paused")) or
                    (outcome == "exited" and row["state"] in ("scheduled", "active", "paused")), "invalid stage outcome")
        condition = "start_condition" if start else "completion_condition" if outcome == "completed" else "exit_condition"
        return self.append(head, doc, outcome, op, publish=True, released=True, clear_pending=not start,
                           detail={"reason": text(data.get("reason"), 4000, "stage condition evidence"), "condition": condition})

    def rollback(self, data):
        keys(data, "id expected version reason", "principle rollback")
        head = self.head(data)
        self.opened(self.row(head["id"], head["current"]))
        row = self.exact(head["id"], version(data.get("version")), self.own, full=True)
        require(row["released"], "rollback requires a formally approved historical version")
        self.opened(row)
        base = document(row)
        doc = self.normalize(head["id"], base, head["owner"], baseline=base)
        detail = {"source": row["version"], "reason": text(data.get("reason"), 4000, "rollback rationale")}
        return self.append(head, doc, "proposed", "rollback", pending=True, detail=detail)

    def copy(self, data):
        keys(data, "id expected source changes", "principle copy")
        head = self.head(data, new=True)
        source = data.get("source")
        require(isinstance(source, list) and len(source) == 2, "copy source must be [id, version]")
        row = self.exact(ident(source[0]), version(source[1]), self.own, full=True)
        changes = data.get("changes", {})
        keys(changes, FIELDS, "copied principle fields")
        base = document(row)
        doc = self.normalize(head["id"], overlay(base, changes), head["owner"], baseline=base)
        return self.append(head, doc, "proposed", "copy", pending=True, detail={"source": [row["id"], row["version"]]})

    def exception(self, data):
        keys(data, "id expected action scope project session expires_at reason exception", "principle exception")
        self.operator()
        head = self.head(data)
        row = self.exact(head["id"], head["current"], self.own)
        action = data.get("action", "grant")
        require(action in ("grant", "revoke"), "invalid exception action")
        reason = text(data.get("reason"), 4000, "scientific exception rationale")
        item, number = row["id"], row["version"]
        if action == "revoke":
            keys(data, "id expected action reason exception", "exception revocation")
            grant = bounded_int(data.get("exception"), 1, EVENT_MAX, "exception grant ID")
            prior = self.db.execute("SELECT * FROM rpg_exceptions WHERE grant_event=? AND id=? AND version=? AND revoked IS NULL",
                                    (grant, item, number)).fetchone()
            require(prior is not None and self.governance(prior["project"]), "exception unavailable")
            project, session, expires = prior["project"], prior["session"], prior["expires_at"]
            detail = {"project": project, "session": session, "reason": reason, "exception": grant}
            event = self.store.audit("rpg", "exception_revoked", item, number, number, detail)
            self.db.execute("UPDATE rpg_exceptions SET revoked=? WHERE grant_event=?", (event, grant))
        else:
            keys(data, "id expected action scope project session expires_at reason", "exception grant")
            spec = policy(row)
            require(row["level"] == "DEFAULT" and spec["allow_exceptions"] and display_state(row, self.now) == "active",
                    "only an effective DEFAULT principle with explicit exception permission can be waived")
            scope = data.get("scope", "session")
            require(scope in ("project", "session"), "an exception requires project or session scope")
            project = self.project_id(data["project"]) if "project" in data else self.own.project
            if scope == "session":
                session = session_id(data.get("session", self.own.session))
                ctx = self.native(project, session=session)
                require(self.applies(row, spec, ctx), "principle does not apply to that session")
            else:
                require("session" not in data and row["scope"] != "session", "project exception cannot waive a session principle")
                session = None
                require(self.targets(row, spec, Context(project, None, None, None, None, None)), "principle does not apply to that project")
            expires = timestamp(data.get("expires_at"), "exception expiry time")
            require(expires is not None and expires > self.now and (row["expires_at"] is None or expires <= row["expires_at"]),
                    "exception needs a future expiry within the principle window")
            require(not self.db.execute("""SELECT 1 FROM rpg_exceptions WHERE id=? AND version=? AND project=?
                    AND session IS ? AND revoked IS NULL AND expires_at>?""", (item, number, project, session, self.now)).fetchone(),
                    "that scope already has a live exception")
            detail = {"project": project, "session": session, "expires_at": expires, "reason": reason}
            event = self.store.audit("rpg", "exception_granted", item, number, number, detail)
            grant = event
            self.db.execute("INSERT INTO rpg_exceptions VALUES(?,?,?,?,?,?,NULL)", (grant, item, number, project, session, expires))
        return {"id": item, "version": number, "head": head["head"], "state": "granted" if action == "grant" else "revoked",
                "exception": grant, "project": project, "session": session, "expires_at": expires, "event": event}

    def effective(self, data):
        keys(data, CONTEXT, "effective principles context")
        ctx = self.context(data)
        selected = {}
        boundaries = []
        candidates = self.db.execute(f"""SELECT {META}{VERSIONS} JOIN rpg_current_targets t ON t.id=v.id AND t.version=v.version
            WHERE t.project IN ('',?) AND (v.expires_at IS NULL OR v.expires_at>?)""", (ctx.project, self.now))
        for row in candidates:
            spec = policy(row)
            if not self.applies(row, spec, ctx):
                continue
            start, end = row["starts_at"], row["expires_at"]
            if start is not None and start > self.now:
                boundaries.append(start)
                continue
            if end is not None:
                boundaries.append(end)
            selected[row["id"]] = (row, spec)
        exceptions = []
        if any(spec["allow_exceptions"] for _, spec in selected.values()):
            for grant in self.db.execute("""SELECT * FROM rpg_exceptions WHERE project=? AND (session IS NULL OR session=?)
                    AND revoked IS NULL AND expires_at>? ORDER BY id,grant_event""", (ctx.project, ctx.session, self.now)):
                active = selected.get(grant["id"])
                if active is not None and active[0]["version"] == grant["version"]:
                    exceptions.append({"id": grant["id"], "version": grant["version"], "exception": grant["grant_event"],
                                       "expires_at": grant["expires_at"], "scope": "session" if grant["session"] else "project"})
                    boundaries.append(grant["expires_at"])
            for grant in exceptions:
                selected.pop(grant["id"], None)
        unavailable = remove_unavailable(selected, ctx.task_kind)
        conflicts, shadowed = resolve_competition(selected, ctx.task_kind)
        for item in shadowed:
            selected.pop(item)
        unavailable.extend(remove_unavailable(selected, ctx.task_kind))
        conflicts.extend(unavailable)
        conflicts.sort(key=lambda item: (item["principles"], item["type"], item.get("key", "")))
        ordered = sorted(selected.values(), key=lambda item: (LEVELS.index(item[0]["level"]), SCOPES.index(item[0]["scope"]),
                                                              -item[0]["priority"], item[0]["id"]))
        principles = []
        for row, spec in ordered:
            card = {name: row[name] for name in CARD}
            if spec["cohort"]["task_kinds"]:
                card["task_kinds"] = spec["cohort"]["task_kinds"]
            principles.append(card)
        snapshot = {"principles": principles, "pins": pins(principles), "conflicts": conflicts, "exceptions": exceptions,
                    "blocked": any(conflict["blocked"] for conflict in conflicts)}
        return {**snapshot, "digest": fingerprint(["rpg-effective/v1", snapshot["pins"], conflicts, exceptions]),
                "recheck_at": min(boundaries, default=None), "context": ctx._asdict()}

    def list(self, data):
        keys(data, f"{CONTEXT} scope level state category tag query limit after", "principle inventory")
        ctx = self.context(data)
        limit = bounded_int(data.get("limit", 40), 1, 100, "principle inventory limit")
        clauses = ["(v.version=p.current OR v.version=p.pending OR (v.version=p.head AND v.state='rejected'))",
                   "(p.owner IN (?,?) OR v.scope='global' OR EXISTS (SELECT 1 FROM json_each(v.policy,'$.projects') WHERE value=?))"]
        args = [self.own.project, ctx.project, ctx.project]
        for name, options in (("scope", SCOPES), ("level", LEVELS)):
            if name in data:
                require(data[name] in options, f"invalid principle {name}")
                clauses.append(f"v.{name}=?")
                args.append(data[name])
        if "state" in data:
            require(data["state"] in STATES, "invalid principle state")
        if "category" in data:
            category = self.category(data["category"])
            require(category is not None, "choose a principle category")
            clauses.append("""v.category IN (WITH RECURSIVE aliases(id) AS (
                SELECT ? UNION SELECT c.id FROM asset_categories c JOIN aliases a ON a.id=c.redirect WHERE c.domain='rpg'
            ) SELECT id FROM aliases)""")
            args.append(category)
        if "tag" in data:
            clauses.append("EXISTS (SELECT 1 FROM json_each(v.policy,'$.tags') WHERE value=?)")
            args.append(ident(data["tag"]))
        if "query" in data:
            query = text(data["query"], 140, "principle query", line=True).lower()
            clauses.append("instr(lower(v.title || ' ' || v.summary),?)>0")
            args.append(query)
        if "after" in data:
            after = data["after"]
            require(isinstance(after, list) and len(after) == 2, "inventory cursor must be [id, version]")
            item, number = ident(after[0]), version(after[1])
            clauses.append("(v.id>? OR (v.id=? AND v.version<?))")
            args.extend((item, item, number))
        where = " AND ".join(clauses)
        found = []
        for row in self.db.execute(f"SELECT {CARD_META}{CARD_FROM} WHERE {where} ORDER BY v.id,v.version DESC", args):
            if ("state" not in data or display_state(row, self.now) == data["state"]) and self.visible(row, ctx):
                found.append(self.summary(row))
                if len(found) > limit:
                    return {"principles": found[:limit], "next": pins([found[limit - 1]])[0]}
        return {"principles": found, "next": None}

    def get(self, data):
        keys(data, f"id version {CONTEXT}", "exact principle version")
        ctx = self.context(data)
        row = self.exact(ident(data.get("id")), version(data.get("version")), ctx, full=True)
        event = self.db.execute("SELECT seq,at,action,actor,authority,detail FROM asset_events WHERE seq=?", (row["event"],)).fetchone()
        audit = dict(event, detail=json.loads(event["detail"]))
        exceptions = []
        rows = self.db.execute("""SELECT x.*,e.actor,e.detail FROM rpg_exceptions x JOIN asset_events e ON e.seq=x.grant_event
            WHERE x.id=? AND x.version=? ORDER BY grant_event DESC""", (row["id"], row["version"]))
        for record in rows:
            if self.exception_visible(record["project"], record["session"], ctx, row["owner"]):
                exceptions.append({"exception": record["grant_event"], "revoked": record["revoked"], "project": record["project"],
                                   "session": record["session"], "expires_at": record["expires_at"], "actor": record["actor"],
                                   "reason": json.loads(record["detail"])["reason"]})
        return {**self.summary(row), **document(row), "audit": audit, "exceptions": exceptions}

    def history(self, data):
        keys(data, f"id before limit {CONTEXT}", "principle history")
        ctx = self.context(data)
        item = ident(data.get("id"))
        before = bounded_int(data.get("before", VERSION_MAX + 1), 1, VERSION_MAX + 1, "history cursor")
        limit = bounded_int(data.get("limit", 40), 1, 100, "history limit")
        rows = self.db.execute(f"SELECT {CARD_META}{CARD_FROM} WHERE v.id=? AND v.version<? ORDER BY v.version DESC", (item, before))
        found = []
        for row in rows:
            if self.visible(row, ctx):
                found.append(self.summary(row))
                if len(found) > limit:
                    return {"id": item, "versions": found[:limit], "next": found[limit - 1]["version"]}
        return {"id": item, "versions": found, "next": None}

    def diff(self, data):
        keys(data, f"id from to {CONTEXT}", "principle diff")
        ctx = self.context(data)
        item = ident(data.get("id"))
        older, newer = (self.exact(item, version(data.get(name)), ctx, full=True) for name in ("from", "to"))
        before, after = document(older), document(newer)
        before["state"], after["state"] = older["state"], newer["state"]
        changed = {}
        for name, value in before.items():
            if json_text(value) == json_text(after[name]):
                continue
            if name in ("body", "reason"):
                changed[name] = {"patch": list(unified_diff(value.splitlines(keepends=True), after[name].splitlines(keepends=True),
                                                           n=2, lineterm=""))}
            else:
                changed[name] = {"from": value, "to": after[name]}
        return {"id": item, "from": older["version"], "to": newer["version"], "changes": changed}

    def impact(self, data):
        keys(data, f"id version {CONTEXT}", "principle impact")
        ctx = self.context(data)
        item = ident(data.get("id"))
        if "version" in data:
            row = self.exact(item, version(data["version"]), ctx)
        else:
            rows = self.db.execute(f"""SELECT {META}{VERSIONS} WHERE v.id=? AND v.version IN (p.pending,p.current,p.head)
                ORDER BY v.version DESC""", (item,))
            row = next((record for record in rows if self.visible(record, ctx)), None)
            require(row is not None, "principle unavailable")
        spec = policy(row)
        all_enrolled = row["scope"] == "global"
        if all_enrolled:
            projects = [project[0] for project in self.store.network.db.execute("SELECT id FROM projects ORDER BY id")
                        if self.store.operator or self.governance(project[0])]
        else:
            projects = spec["projects"]
        sessions = []
        for project in projects:
            if not self.governance(project) and not (self.store.operator and all_enrolled):
                continue
            bindings = self.store.network.db.execute("SELECT id,session,root,role FROM actors WHERE project=? ORDER BY session", (project,))
            for native in bindings:
                if not self.store.operator and native["root"] != self.store.root_session:
                    continue
                target = Context(project, native["session"], native["root"], native["id"], native["role"], ctx.task_kind)
                if self.applies(row, spec, target):
                    sessions.append({"project": project, "session": target.session, "actor": target.actor, "role": target.role})
        return {"id": item, "version": row["version"], "scope": row["scope"], "state": display_state(row, self.now),
                "projects": projects, "all_enrolled": all_enrolled, "sessions": sessions, "session": row["session"],
                "cohort": spec["cohort"], "starts_at": row["starts_at"], "expires_at": row["expires_at"]}

    def exception_visible(self, project, session, ctx, owner):
        return (self.store.operator and self.governance(owner) and self.governance(project)) or (
            project == ctx.project and (session is None or session == ctx.session)
        )

    def changes(self, data):
        keys(data, f"id after limit {CONTEXT}", "principle changes")
        ctx = self.context(data)
        after = bounded_int(data.get("after", 0), 0, EVENT_MAX, "changes cursor")
        limit = bounded_int(data.get("limit", 40), 1, 100, "change limit")
        item = ident(data["id"]) if "id" in data else None
        args = (after,) if item is None else (after, item)
        by_item = "" if item is None else " AND asset=?"
        events = self.db.execute(f"""SELECT * FROM asset_events WHERE domain='rpg' AND seq>?{by_item}
            AND (asset IS NOT NULL OR action='decision') ORDER BY seq""", args)
        changes = []
        for event in events:
            action, item = event["action"], event["asset"]
            detail = json.loads(event["detail"])
            base = {"seq": event["seq"], "at": event["at"], "action": action, "id": item}
            if action == "decision" and item is None:
                if not ((self.store.operator and event["project"] == ctx.project) or event["actor"] == self.own.actor):
                    continue
                change = dict(base, actor=event["actor"], authority=event["authority"], detail=detail)
            elif action in WRITES or action in ("exception_granted", "exception_revoked"):
                current = self.row(item, event["current"])
                prior = self.row(item, event["previous"])
                can_view = self.visible(current, ctx)
                if action.startswith("exception_"):
                    can_view = can_view and self.exception_visible(detail["project"], detail["session"], ctx, current["owner"])
                    if not can_view:
                        continue
                if can_view:
                    change = dict(base, version=current["version"], previous=prior["version"] if self.visible(prior, ctx) else None,
                                  actor=event["actor"], authority=event["authority"], detail=detail)
                elif action in ("approve", "state") and self.visible(prior, ctx):
                    change = dict(base, action="withdrawn", version=prior["version"])
                else:
                    continue
            else:
                continue
            if len(changes) == limit:
                return {"changes": changes, "cursor": changes[-1]["seq"], "more": True}
            changes.append(change)
        return {"changes": changes, "cursor": changes[-1]["seq"] if changes else after, "more": False}


def task_covers(source, target, kind):
    source_kinds = source["cohort"]["task_kinds"]
    target_kinds = target["cohort"]["task_kinds"]
    return kind is not None or not source_kinds or (bool(target_kinds) and set(target_kinds).issubset(source_kinds))


def remove_unavailable(selected, task_kind):
    waiting = deque()
    downstream = defaultdict(list)
    for item in sorted(selected):
        _, spec = selected[item]
        for target, revision in spec["dependencies"]:
            required = selected.get(target)
            if required is None or required[0]["version"] != revision or not task_covers(required[1], spec, task_kind):
                waiting.append((item, target, revision))
            else:
                downstream[target].append((item, target, revision))
    unavailable = []
    while waiting:
        item, target, revision = waiting.popleft()
        active = selected.pop(item, None)
        if active is None:
            continue
        row, _ = active
        hard = row["level"] == "HARD"
        unavailable.append({"type": "dependency", "principles": pins([row]), "required": [target, revision],
                            "resolution": "unavailable", "blocked": hard})
        waiting.extend(downstream[item])
    return unavailable


def resolve_competition(selected, task_kind):
    """Use declared incompatible effects and explicit links, without interpreting prose."""
    pairs = {}
    effects = defaultdict(list)
    overrides = defaultdict(set)
    for item in sorted(selected):
        row, spec = selected[item]
        effect = spec["effect"]
        if effect is not None:
            effects[effect["key"]].append((item, json_text(effect["value"])))
        for ref in spec["conflicts"]:
            target, number = (ref, None) if isinstance(ref, str) else ref
            if target in selected and (number is None or selected[target][0]["version"] == number):
                pairs[tuple(sorted((item, target)))] = None
        for target, number in spec["supersedes"]:
            if target in selected:
                other, other_spec = selected[target]
                if other["version"] == number and other["level"] != "HARD" and LEVELS.index(row["level"]) <= LEVELS.index(other["level"]) and (
                    task_covers(spec, other_spec, task_kind)
                ):
                    overrides[item].add(target)
    for key, values in effects.items():
        for (first, value), (second, other) in combinations(values, 2):
            if value != other:
                pairs[first, second] = key

    conflicts = []
    for (first, second), key in sorted(pairs.items()):
        left, left_spec = selected[first]
        right, right_spec = selected[second]
        kinds = set(left_spec["cohort"]["task_kinds"])
        other_kinds = set(right_spec["cohort"]["task_kinds"])
        if kinds and other_kinds and kinds.isdisjoint(other_kinds):
            continue
        affected = (kinds & other_kinds) if kinds and other_kinds else kinds | other_kinds
        left_rank, right_rank = LEVELS.index(left["level"]), LEVELS.index(right["level"])
        blocked = left_rank == right_rank == 0
        record = {"type": "effect" if key is not None else "explicit", "principles": pins([left, right]),
                  "resolution": "blocked" if blocked else "review", "blocked": blocked}
        if key is not None:
            record.update(key=key, values=[left_spec["effect"]["value"], right_spec["effect"]["value"]])
        if affected and task_kind is None:
            record["task_kinds"] = sorted(affected)
        left_explicit = second in overrides.get(first, ())
        right_explicit = first in overrides.get(second, ())
        if not blocked and (left_rank != right_rank or left_explicit or right_explicit):
            winner, loser = (first, second) if left_rank < right_rank or left_explicit else (second, first)
            record.update(resolution="precedence", winner=pins([selected[winner][0]])[0])
            if task_covers(selected[winner][1], selected[loser][1], task_kind):
                overrides[winner].add(loser)
        conflicts.append(record)

    # At a given level only explicitly pinned supersession has priority. Its source is newer than its target.
    shadowed = set()
    for item in sorted(selected, key=lambda name: (LEVELS.index(selected[name][0]["level"]), -selected[name][0]["event"])):
        if item not in shadowed:
            shadowed.update(overrides[item])
    for conflict in conflicts:
        winner = conflict.get("winner")
        if (winner is not None and winner[0] in shadowed) or (
            winner is None and not conflict["blocked"] and any(item in shadowed for item, _ in conflict["principles"])
        ):
            conflict.pop("winner", None)
            conflict["resolution"] = "shadowed"
    return conflicts, shadowed


def dispatch(store, op, data):
    service = Principles(store)
    if op in ("approve", "reject"):
        return service.review(op, data)
    if op in ("start_stage", "complete_stage"):
        return service.transition_stage(op, data)
    if op == "conflicts":
        result = service.effective(data)
        return {name: result[name] for name in ("conflicts", "blocked", "digest", "recheck_at", "context")}
    if op in WRITES or op in ("effective", "list", "get", "history", "diff", "impact", "changes"):
        return getattr(service, op)(data)
    raise TaskError("unknown principle operation")
