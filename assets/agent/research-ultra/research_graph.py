"""Versioned research objects and relationships in the installation assets store."""

from base64 import urlsafe_b64decode, urlsafe_b64encode
from binascii import Error as Base64Error
from collections import Counter
from itertools import combinations
import json
import math
from unicodedata import category as unicode_category, normalize
from uuid import uuid4

from task_protocol import TaskError, bounded_int, fingerprint, ident, json_text, keys, require, wall

# Each kind has its own category path, fields and additional lifecycle states.
KINDS = {
    "idea": ("unadopted design interdisciplinary", "motivation origin potential_value intuition implementation limitations validation_plan", "unadopted implemented"),
    "question": ("basic applied bottleneck", "context bottleneck success_criterion scope", ""),
    "hypothesis": ("candidate competing falsified", "conditions falsifiability competing_explanations applicability", "refuted"),
    "mathematics": ("derivation theorem proof counterexample", "definitions formula assumptions derivation proof counterexample complexity applicability implementation", "refuted"),
    "architecture": ("system topology unit module", "topology information_flow mechanism parameters compute cost training limitations", "unadopted implemented refuted"),
    "learning_mechanism": ("optimizer initialization normalization gradient dynamics", "function assumptions information_flow gradients complexity cost implementation limitations", "unadopted implemented refuted"),
    "experiment_result": ("positive negative inconclusive undecided", "question subjects controls metrics statistics protocol applicability limitations", "refuted"),
    "success_experience": ("root_cause mechanism conditions", "observation root_cause effective_design necessary_conditions transfer failure_conditions", "refuted"),
    "failure_experience": ("root_cause conflict boundary", "observation environment root_cause competing_explanations retained_mechanisms limitations remedies", ""),
    "scientific_law": ("local cross_architecture cross_domain", "conditions support counterevidence applicability generalization", "refuted"),
    "synergy": ("potential validated conflict", "mechanisms function resource_cost rationale conditions limitations validation_plan", "refuted"),
    "literature": ("paper code architecture insight", "citation url authors methods limitations", ""),
    "decision": ("promote retire pause reactivate", "rationale criteria alternatives scope", ""),
    "engineering": ("gpu precision operator scheduling deployment system", "environment symptoms cause remedy tradeoffs compute cost limitations", "implemented"),
    "transfer": ("delivery replication result", "origin destination procedure protocol outcome conditions limitations", "implemented refuted"),
    "open_problem": ("theory experiment contradiction", "context barrier competing_explanations success_criterion", ""),
}
COMMON_STATES = ("draft", "pending", "researching", "paused", "corrected", "superseded", "archived", "reactivated", "deleted")
EDGE_KINDS = (
    "derived_from", "inspires", "supports", "contradicts", "refutes", "extends", "refines", "supersedes",
    "reproduces", "transfers_to", "combines_with", "complements", "conflicts_with", "depends_on", "implements",
    "contains", "validated_by", "limited_by", "related_to", "merged_from", "split_from",
)
LINEAGE = ("derived_from", "supersedes", "merged_from", "split_from")
EDGE_STATES = ("proposed", "withdrawn", "deleted")
CONTRIBUTIONS = ("evidence", "replication", "negative_result", "counterexample", "comment", "revision_proposal")
VISIBILITIES = ("private", "shared", "global")
NODE_FIELDS = "kind title summary body category fields domains tags applicability importance visibility audience evidence"
FILTERS = "query id kind category project projects domain tag status validation evidence_kind importance since until sort cross_project_contributions limit cursor"
MAX_VERSION = 2**31 - 1
MAX_PAGE = 100
MAX_GRAPH = 1024
MAX_RANKED = 256
VERIFIED_LIFECYCLES = ("draft", "pending", "researching", "implemented", "proposed", "corrected", "reactivated")
NODE_SUMMARY_COLUMNS = ("v.id,v.version,v.kind,v.title,v.summary,v.category,v.domains,v.tags,"
                        "v.visibility,v.audience,v.status,v.updated_at,v.actor,v.reason,v.importance,"
                        "n.project,n.created_by,n.origin_session,n.created_at")

SCHEMA = (
    """CREATE TABLE IF NOT EXISTS rkg_nodes(
        seq INTEGER PRIMARY KEY, id TEXT NOT NULL UNIQUE, project TEXT NOT NULL,
        version INTEGER NOT NULL, created_by TEXT NOT NULL, origin_session TEXT NOT NULL,
        origin_root TEXT NOT NULL, created_at REAL NOT NULL)""",
    "CREATE INDEX IF NOT EXISTS rkg_nodes_project ON rkg_nodes(project,id)",
    """CREATE TABLE IF NOT EXISTS rkg_node_versions(
        id TEXT NOT NULL REFERENCES rkg_nodes(id), version INTEGER NOT NULL,
        kind TEXT NOT NULL, title TEXT NOT NULL, summary TEXT NOT NULL, body TEXT NOT NULL,
        category TEXT NOT NULL, fields TEXT NOT NULL, domains TEXT NOT NULL, tags TEXT NOT NULL,
        importance INTEGER NOT NULL CHECK(importance BETWEEN 0 AND 100),
        applicability TEXT NOT NULL, visibility TEXT NOT NULL, audience TEXT NOT NULL, grant_epoch INTEGER NOT NULL,
        status TEXT NOT NULL, actor TEXT NOT NULL, actor_root TEXT NOT NULL, updated_at REAL NOT NULL, reason TEXT NOT NULL,
        PRIMARY KEY(id,version)) WITHOUT ROWID""",
    "CREATE INDEX IF NOT EXISTS rkg_node_versions_time ON rkg_node_versions(id,updated_at DESC,version DESC)",
    """CREATE VIRTUAL TABLE IF NOT EXISTS rkg_search USING fts5(
        id, title, summary, body, metadata, tokenize='trigram case_sensitive 1')""",
    """CREATE TABLE IF NOT EXISTS rkg_edges(
        id TEXT PRIMARY KEY, project TEXT NOT NULL, version INTEGER NOT NULL,
        source TEXT NOT NULL REFERENCES rkg_nodes(id), target TEXT NOT NULL REFERENCES rkg_nodes(id),
        created_by TEXT NOT NULL, origin_session TEXT NOT NULL, origin_root TEXT NOT NULL, created_at REAL NOT NULL,
        CHECK(source<>target)) WITHOUT ROWID""",
    "CREATE INDEX IF NOT EXISTS rkg_edges_source ON rkg_edges(source,id)",
    "CREATE INDEX IF NOT EXISTS rkg_edges_target ON rkg_edges(target,id)",
    """CREATE TABLE IF NOT EXISTS rkg_edge_versions(
        id TEXT NOT NULL REFERENCES rkg_edges(id), version INTEGER NOT NULL,
        kind TEXT NOT NULL, source_version INTEGER NOT NULL, target_version INTEGER NOT NULL,
        visibility TEXT NOT NULL, audience TEXT NOT NULL, grant_epoch INTEGER NOT NULL,
        status TEXT NOT NULL, actor TEXT NOT NULL, actor_root TEXT NOT NULL, updated_at REAL NOT NULL, reason TEXT NOT NULL,
        PRIMARY KEY(id,version)) WITHOUT ROWID""",
    "CREATE INDEX IF NOT EXISTS rkg_edge_versions_time ON rkg_edge_versions(id,updated_at DESC,version DESC)",
    """CREATE TABLE IF NOT EXISTS rkg_source_links(
        subject TEXT NOT NULL, id TEXT NOT NULL, version INTEGER NOT NULL,
        evidence_id TEXT NOT NULL, evidence_version INTEGER NOT NULL, stance TEXT NOT NULL,
        PRIMARY KEY(subject,id,version,evidence_id)) WITHOUT ROWID""",
    """CREATE INDEX IF NOT EXISTS rkg_source_links_evidence
        ON rkg_source_links(evidence_id,evidence_version,subject,id,version)""",
    """CREATE TABLE IF NOT EXISTS rkg_reviews(
        subject TEXT NOT NULL, id TEXT NOT NULL, version INTEGER NOT NULL, actor TEXT NOT NULL,
        project TEXT NOT NULL, grant_epoch INTEGER NOT NULL, evidence TEXT NOT NULL,
        decision TEXT NOT NULL, reason TEXT NOT NULL, at REAL NOT NULL,
        PRIMARY KEY(subject,id,version,actor)) WITHOUT ROWID""",
    """CREATE TABLE IF NOT EXISTS rkg_contributions(
        seq INTEGER PRIMARY KEY, id TEXT NOT NULL UNIQUE, target TEXT NOT NULL,
        version INTEGER NOT NULL, actor TEXT NOT NULL, project TEXT NOT NULL, grant_epoch INTEGER NOT NULL,
        kind TEXT NOT NULL, body TEXT NOT NULL, at REAL NOT NULL,
        FOREIGN KEY(target,version) REFERENCES rkg_node_versions(id,version))""",
    "CREATE INDEX IF NOT EXISTS rkg_contributions_target ON rkg_contributions(target,version,seq DESC)",
)

# `edge` also exposes `get`; it shares the transaction class with the write actions.
WRITES = {"create", "revise", "state", "rollback", "edge", "review", "contribute", "merge", "split"}


def choice(value, options, name):
    require(isinstance(value, str) and value in options, f"unknown {name}")
    return value


def text(value, maximum, name, *, required=False):
    require(isinstance(value, str) and len(value) <= maximum and not any(
        char == "\x00" or 0xD800 <= ord(char) <= 0xDFFF for char in value
    ), f"{name} must be text of at most {maximum} characters")
    value = value.strip()
    require(bool(value) or not required, f"{name} is required")
    return value


def fold(value):
    return normalize("NFKC", value).casefold()


def terms(value, name, *, limit=16):
    require(isinstance(value, list) and len(value) <= limit, f"{name} must be a list of up to {limit} terms")
    result = [text(term, 80, name, required=True) for term in value]
    require(len({fold(term) for term in result}) == len(result), f"{name} must be distinct")
    return result


def version(value, name="version"):
    return bounded_int(value, 1, MAX_VERSION, name)


def stamp(value, name):
    require(type(value) in (int, float) and 0 <= value <= 253402300799 and math.isfinite(value),
            f"{name} must be a Unix timestamp in seconds")
    return value


def placeholders(values):
    return ",".join("?" for _ in values)


def page_args(data, route, *, default=24, size=MAX_PAGE):
    limit = bounded_int(data.get("limit", default), 1, size, "page limit")
    binding = fingerprint([route, {key: value for key, value in data.items() if key not in ("limit", "cursor")}])
    cursor = data.get("cursor")
    if cursor is None:
        return limit, binding, None
    encoded = text(cursor, 768, "cursor", required=True)
    try:
        decoded = json.loads(urlsafe_b64decode(encoded))
        require(isinstance(decoded, list) and len(decoded) == 2 and decoded[0] == binding and
                isinstance(decoded[1], list), "cursor does not match this query")
    except (Base64Error, UnicodeError, ValueError, RecursionError) as exc:
        raise TaskError("invalid cursor for this query") from exc
    return limit, binding, decoded[1]


def encode_cursor(binding, anchor):
    return urlsafe_b64encode(json_text([binding, anchor]).encode("ascii")).decode("ascii")


def anchor(saved, *types):
    if saved is not None:
        require(len(saved) == len(types) and all(type(value) in accepted for value, accepted in zip(saved, types)),
                "invalid cursor position")
    return saved


def subject_kind(data):
    require(type(data.get("edge", False)) is bool, "edge must be a boolean")
    return "edge" if data.get("edge") else "node"


def _snapshot_columns(head, rev):
    return f"{head}.project,{head}.created_by,{head}.origin_session,{head}.origin_root,{head}.created_at,{rev}.*"


def _historical(table, head, at):
    if at is None:
        return f"{head}.version"
    return (f"(SELECT w.version FROM {table} w WHERE w.id={head}.id AND w.updated_at<=:{at} "
            "ORDER BY w.updated_at DESC,w.version DESC LIMIT 1)")


class Graph:
    def __init__(self, store):
        self.store, self.db = store, store.db
        self.now = wall()
        self.view_time = self.now
        self.grants = {}
        self.evidence_cache = {}
        self.endpoint_checks = {}
        self.assessments = {}
        # SQLite can be iterating another statement in a parent assets batch.
        # Register once and bind the caller for the duration of the dispatch.
        slot = getattr(store, "_rkg_sql", None)
        if slot is None:
            slot = [None]
            self.db.create_function("rkg_fold", 1, fold, deterministic=True)
            self.db.create_function("rkg_visible", 5, lambda *args: slot[0].visible(*args), deterministic=True)
            self.db.create_function("rkg_validation", 3, lambda *args: slot[0].validation(*args), deterministic=True)
            self.db.create_function("rkg_has_evidence", 4, lambda *args: slot[0].has_evidence(*args), deterministic=True)
            self.db.create_function("rkg_contribution_visible", 3, lambda *args: slot[0].contribution_visible(*args), deterministic=True)
            store._rkg_sql = slot
        self.sql_slot, self.prior_sql_context = slot, slot[0]
        slot[0] = self

    def close(self):
        self.sql_slot[0] = self.prior_sql_context
        self.prior_sql_context = None

    def grant(self, owner, viewer, scope="knowledge", epoch=None):
        if owner == viewer:
            return True
        key = owner, viewer, scope, epoch
        if key not in self.grants:
            if epoch is None and viewer == self.store.project:
                self.grants[key] = self.store.allowed(owner, scope)
            else:
                self.grants[key] = self.store.network.allowed(owner, viewer, scope, epoch)
        return self.grants[key]

    def epoch(self):
        return self.store.network.db.execute("SELECT COALESCE(MAX(seq),0) FROM events").fetchone()[0]

    def visible(self, owner, visibility, audience, epoch, status):
        viewer = self.store.project
        return owner == viewer or (status != "deleted" and visibility != "private" and
                                    (visibility == "global" or viewer in json.loads(audience)) and
                                    self.grant(owner, viewer, epoch=epoch))

    def can_read(self, row):
        return self.visible(row["project"], row["visibility"], row["audience"], row["grant_epoch"], row["status"])

    @staticmethod
    def acl(head, revision):
        return (f"rkg_visible({head}.project,{revision}.visibility,{revision}.audience,"
                f"{revision}.grant_epoch,{revision}.status)")

    def scope(self, data, old):
        if old is not None and "visibility" not in data and "audience" not in data:
            return old["visibility"], old["audience"], old["grant_epoch"]
        visibility = choice(data.get("visibility", old["visibility"] if old else "private"), VISIBILITIES, "visibility")
        raw = data.get("audience", json.loads(old["audience"]) if old and visibility == "shared" else [])
        require(isinstance(raw, list) and len(raw) <= 32, "select up to 32 audience projects")
        audience = sorted({self.store.project_id(ident(project)) for project in raw})
        require(len(audience) == len(raw) and self.store.project not in audience, "audience projects must be distinct peers")
        require(bool(audience) == (visibility == "shared"), "shared visibility requires a named audience")
        require(all(self.grant(project, self.store.project) for project in audience), "knowledge scope is required for each audience project")
        return visibility, json_text(audience), self.epoch()

    @staticmethod
    def narrow_scope(current, old):
        epoch = min(current["grant_epoch"], old["grant_epoch"])
        visibilities = {current["visibility"], old["visibility"]}
        if "private" in visibilities:
            return "private", "[]", epoch
        if "shared" in visibilities:
            audiences = [set(json.loads(row["audience"])) for row in (current, old) if row["visibility"] == "shared"]
            audience = set.intersection(*audiences)
            return ("shared" if audience else "private"), json_text(sorted(audience)), epoch
        return "global", "[]", epoch

    def continuous(self, subject, current, exact):
        if not self.can_read(exact):
            return False
        if current["project"] == self.store.project or current["version"] == exact["version"]:
            return True
        table = "rkg_node_versions" if subject == "node" else "rkg_edge_versions"
        return self.db.execute(f"""SELECT 1 FROM {table} prior WHERE prior.id=? AND prior.version>?
            AND prior.version<? AND NOT rkg_visible(?,prior.visibility,prior.audience,prior.grant_epoch,prior.status)
            LIMIT 1""", (current["id"], exact["version"], current["version"], current["project"])).fetchone() is None

    def _node(self, asset, rev=None):
        return self.db.execute(f"""SELECT {_snapshot_columns('n', 'v')}
            FROM rkg_nodes n JOIN rkg_node_versions v ON v.id=n.id AND v.version={"n.version" if rev is None else "?"}
            WHERE n.id=?""", (asset,) if rev is None else (rev, asset)).fetchone()

    def _edge(self, asset, rev=None):
        return self.db.execute(f"""SELECT {_snapshot_columns('e', 'v')},e.source,e.target
            FROM rkg_edges e JOIN rkg_edge_versions v ON v.id=e.id AND v.version={"e.version" if rev is None else "?"}
            WHERE e.id=?""", (asset,) if rev is None else (rev, asset)).fetchone()

    def endpoints_visible(self, row):
        for side in ("source", "target"):
            current = self._node(row[side])
            if current is None or not self.can_read(current):
                return False
            exact = current if row[f"{side}_version"] == current["version"] else self._node(row[side], row[f"{side}_version"])
            if exact is None or not self.continuous("node", current, exact):
                return False
        return True

    def endpoints_current(self, row):
        key = row["id"], row["version"]
        if key not in self.endpoint_checks:
            selected = _historical("rkg_node_versions", "n", "at" if self.view_time != self.now else None)
            count = self.db.execute(f"""SELECT count(*) FROM rkg_nodes n JOIN rkg_node_versions v
                ON v.id=n.id AND v.version={selected} WHERE v.status<>'deleted' AND
                ((n.id=:source AND v.version=:source_version) OR (n.id=:target AND v.version=:target_version))""",
                {**{name: row[name] for name in ("source", "target", "source_version", "target_version")}, "at": self.view_time}).fetchone()[0]
            self.endpoint_checks[key] = count == 2
        return self.endpoint_checks[key]

    def subject(self, subject, asset, rev=None, *, own=False, active=False):
        asset = ident(asset)
        require(subject in ("node", "edge"), "unknown knowledge subject")
        if rev is not None:
            version(rev)
        load = self._node if subject == "node" else self._edge
        current = load(asset)
        require(current is not None and self.can_read(current) and (not own or current["project"] == self.store.project),
                f"knowledge {subject} is unavailable")
        selected = current if rev is None or rev == current["version"] else load(asset, rev)
        require(selected is not None and self.continuous(subject, current, selected) and
                (not active or current["status"] != "deleted" and selected["status"] != "deleted") and
                (subject != "edge" or self.endpoints_visible(current) and
                 (selected is current or self.endpoints_visible(selected))), f"knowledge {subject} is unavailable")
        return selected

    def expected(self, subject, data, *, own=True, active=False):
        expected = version(data.get("expected"), "expected revision")
        row = self.subject(subject, data.get("id"), own=own, active=active)
        require(row["version"] == expected, f"stale knowledge {subject} revision")
        return row

    def summary(self, subject, row, *, detail=False, assess=True):
        result = {key: row[key] for key in (
            "id", "version", "kind", "project", "visibility", "status", "created_by", "origin_session", "created_at", "updated_at"
        )}
        if row["visibility"] == "shared":
            result["audience"] = json.loads(row["audience"]) if row["project"] == self.store.project else [self.store.project]
        else:
            result["audience"] = []
        if subject == "node":
            result.update(title=row["title"], summary=row["summary"], category=json.loads(row["category"]),
                          domains=json.loads(row["domains"]), tags=json.loads(row["tags"]), importance=row["importance"])
            if detail:
                result.update(body=row["body"], fields=json.loads(row["fields"]), applicability=row["applicability"], reason=row["reason"])
        else:
            result.update({key: row[key] for key in ("source", "target", "source_version", "target_version", "reason")})
        if assess:
            validation, review_state = self.assessment(subject, row)
            result.update(validation=validation, review_state=review_state)
            if validation == "verified" and result["status"] in VERIFIED_LIFECYCLES:
                result["status"] = "verified"
        return result

    def node_values(self, data, old=None):
        kind = choice(data.get("kind", old["kind"] if old is not None else None), KINDS, "knowledge kind")
        values = {"kind": kind}
        for name, maximum in (("title", 200), ("summary", 1200), ("body", 32768), ("applicability", 2000)):
            values[name] = text(data.get(name, old[name] if old is not None else ""), maximum, name, required=name == "title")
        values["importance"] = bounded_int(data.get("importance", old["importance"] if old is not None else 0), 0, 100, "importance")
        for name, bound in (("category", 6), ("domains", 16), ("tags", 24)):
            raw = data.get(name, json.loads(old[name]) if old is not None else [])
            if name == "category" and isinstance(raw, str):
                raw = [raw]
            values[name] = json_text(terms(raw, name, limit=bound))
        raw_fields = data.get("fields", json.loads(old["fields"]) if old is not None else {})
        keys(raw_fields, KINDS[kind][1], f"{kind} fields")
        values["fields"] = json_text({name: text(value, 8000, name) for name, value in raw_fields.items()})
        require(len(values["fields"]) <= 65536, "typed fields are too large")
        values["visibility"], values["audience"], values["grant_epoch"] = self.scope(data, old)
        return values

    def record_node(self, asset, revision, values, status, reason, action, *, detail=None, pins=()):
        now = self.now
        columns = ("kind", "title", "summary", "body", "category", "fields", "domains", "tags", "applicability", "importance",
                   "visibility", "audience", "grant_epoch")
        self.db.execute(f"""INSERT INTO rkg_node_versions(id,version,{','.join(columns)},status,actor,actor_root,updated_at,reason)
            VALUES({placeholders(range(len(columns) + 7))})""",
            (asset, revision, *(values[key] for key in columns), status, self.store.actor, self.store.root_session or "", now, reason))
        self.db.execute("UPDATE rkg_nodes SET version=? WHERE id=?", (revision, asset))
        seq = self.db.execute("SELECT seq FROM rkg_nodes WHERE id=?", (asset,)).fetchone()[0]
        self.db.execute("DELETE FROM rkg_search WHERE rowid=?", (seq,))
        if status != "deleted":
            metadata = " ".join((values["kind"], values["applicability"], *json.loads(values["category"]),
                                 *json.loads(values["domains"]), *json.loads(values["tags"]), *json.loads(values["fields"]).values()))
            self.db.execute("INSERT INTO rkg_search(rowid,id,title,summary,body,metadata) VALUES(?,?,?,?,?,?)",
                            (seq, asset, fold(values["title"]), fold(values["summary"]), fold(values["body"]), fold(metadata)))
        self.record_pins("node", asset, revision, pins)
        self.store.audit("rkg", action, asset, revision - 1 or None, revision, detail)
        return self._node(asset)

    def new_node(self, asset, values, pins, action, reason=""):
        require(self._node(asset) is None, "knowledge ID unavailable")
        self.db.execute("""INSERT INTO rkg_nodes(id,project,version,created_by,origin_session,origin_root,created_at)
            VALUES(?,?,?,?,?,?,?)""", (asset, self.store.project, 1, self.store.actor, self.store.session or "", self.store.root_session or "", self.now))
        return self.record_node(asset, 1, values, "draft", reason, action, pins=pins)

    def create(self, data):
        keys(data, f"id {NODE_FIELDS}", "create knowledge")
        values = self.node_values(data)
        asset = ident(data["id"]) if "id" in data else "kg-" + uuid4().hex
        return self.detail("node", self.new_node(asset, values, self.parse_pins(data.get("evidence", [])), "create"))

    def revise(self, data):
        keys(data, f"id expected reason {NODE_FIELDS}", "revise knowledge")
        old = self.expected("node", data, active=True)
        values = self.node_values(data, old)
        pins = self.next_pins("node", old, data)
        require(any(values[key] != old[key] for key in values) or pins != self.pins("node", old["id"], old["version"]),
                "knowledge revision has no changes")
        status = old["status"]
        if status not in COMMON_STATES and status not in KINDS[values["kind"]][2].split():
            status = "corrected"
        reason = text(data.get("reason", ""), 1200, "revision reason")
        return self.detail("node", self.record_node(old["id"], version(old["version"] + 1), values, status, reason, "revise", pins=pins))

    def state(self, data):
        keys(data, "id expected status reason", "knowledge lifecycle")
        old = self.expected("node", data)
        require(data.get("status") != "verified", "verification requires an independent review of this revision")
        requested = choice(data.get("status"), (*COMMON_STATES, *KINDS[old["kind"]][2].split()), "lifecycle state")
        reason = text(data.get("reason", ""), 1200, "state change reason", required=True)
        require(requested != old["status"], "knowledge already has this lifecycle state")
        require(old["status"] != "deleted" or requested == "reactivated", "restore deleted knowledge before changing its state")
        require(old["status"] != "archived" or requested in ("reactivated", "deleted"), "reactivate archived knowledge before changing its state")
        return self.detail("node", self.record_node(old["id"], version(old["version"] + 1), old, requested, reason, "state",
                                                    pins=self.pins("node", old["id"], old["version"])))

    def rollback(self, data):
        keys(data, "id expected version reason", "rollback knowledge")
        current = self.expected("node", data)
        prior = self.subject("node", current["id"], version(data.get("version")), own=True)
        require(prior["version"] < current["version"], "choose an earlier knowledge revision")
        require(prior["status"] != "deleted", "choose a non-deleted knowledge revision")
        values = dict(prior)
        values["visibility"], values["audience"], values["grant_epoch"] = self.narrow_scope(current, prior)
        reason = text(data.get("reason", ""), 1200, "rollback reason")
        result = self.record_node(current["id"], version(current["version"] + 1), values, prior["status"], reason, "rollback",
                                  detail={"restored_version": prior["version"]}, pins=self.pins("node", prior["id"], prior["version"]))
        return self.detail("node", result)

    def edge_values(self, data, endpoints, old=None):
        kind = choice(data.get("kind", old["kind"] if old is not None else None), EDGE_KINDS, "relation kind")
        require(old is not None or kind not in ("merged_from", "split_from"), "use merge or split to create provenance relations")
        if old is not None:
            require(kind == old["kind"] or not {kind, old["kind"]} & {"merged_from", "split_from"}, "cannot change provenance relation kind")
        values = {"kind": kind}
        for side in ("source", "target"):
            key = f"{side}_version"
            values[key] = version(data.get(key, old[key] if old is not None else endpoints[side]["version"]))
            self.subject("node", endpoints[side]["id"], values[key], active=True)
        values["visibility"], values["audience"], values["grant_epoch"] = self.scope(data, old)
        return values

    def linkable(self, source, target):
        owners = {source["project"], target["project"]}
        require(self.store.project in owners, "a relation must link at least one owned knowledge node")
        require(all(self.grant(owner, self.store.project, "knowledge_contribute") for owner in owners),
                "cross-project relation requires knowledge contribution scope")

    def check_relation(self, asset, source, target, kind):
        require(source != target, "a relation requires distinct endpoint nodes")
        duplicate = self.db.execute("""SELECT 1 FROM rkg_edges e JOIN rkg_edge_versions v ON v.id=e.id AND v.version=e.version
            WHERE e.source=? AND e.target=? AND v.kind=? AND v.status='proposed' AND e.id<>? AND e.project=? LIMIT 1""",
            (source, target, kind, asset, self.store.project)).fetchone()
        require(duplicate is None, "an active relation of this kind already exists between these nodes")
        if kind in LINEAGE:
            # UNION visits each ID once, including when a node has multiple parents.
            cycle = self.db.execute(f"""WITH RECURSIVE ancestors(id) AS (
                VALUES(?) UNION SELECT e.target FROM ancestors a JOIN rkg_edges e ON e.source=a.id
                JOIN rkg_edge_versions v ON v.id=e.id AND v.version=e.version
                WHERE v.kind IN ({placeholders(LINEAGE)}) AND v.status='proposed' AND e.id<>?)
                SELECT 1 FROM ancestors WHERE id=? LIMIT 1""", (target, *LINEAGE, asset, source)).fetchone()
            require(cycle is None, "relation would create a lineage cycle")

    def record_edge(self, asset, revision, values, status, reason, action, *, detail=None, pins=()):
        columns = ("kind", "source_version", "target_version", "visibility", "audience", "grant_epoch")
        self.db.execute(f"""INSERT INTO rkg_edge_versions(id,version,{','.join(columns)},status,actor,actor_root,updated_at,reason)
            VALUES({placeholders(range(len(columns) + 7))})""",
            (asset, revision, *(values[key] for key in columns), status, self.store.actor, self.store.root_session or "", self.now, reason))
        self.db.execute("UPDATE rkg_edges SET version=? WHERE id=?", (revision, asset))
        self.record_pins("edge", asset, revision, pins)
        self.store.audit("rkg", action, asset, revision - 1 or None, revision, detail)
        return self._edge(asset)

    def new_edge(self, asset, source, target, values, reason, *, pins=(), action="edge_create"):
        require(self._edge(asset) is None, "relation ID unavailable")
        self.check_relation(asset, source, target, values["kind"])
        self.db.execute("""INSERT INTO rkg_edges(id,project,version,source,target,created_by,origin_session,origin_root,created_at)
            VALUES(?,?,?,?,?,?,?,?,?)""",
            (asset, self.store.project, 1, source, target, self.store.actor, self.store.session or "", self.store.root_session or "", self.now))
        return self.record_edge(asset, 1, values, "proposed", reason, action, pins=pins)

    def edge(self, data):
        action = choice(data.get("action"), ("get", "create", "revise", "delete", "rollback"), "relation action")
        if action == "get":
            keys(data, "action id version", "get relation")
            return self.detail("edge", self.subject("edge", data.get("id"), data.get("version")))
        if action == "create":
            keys(data, "action id source target source_version target_version kind reason visibility audience evidence", "create relation")
            endpoints = {side: self.subject("node", data.get(side), active=True) for side in ("source", "target")}
            self.linkable(endpoints["source"], endpoints["target"])
            values = self.edge_values(data, endpoints)
            asset = ident(data["id"]) if "id" in data else "rel-" + uuid4().hex
            why = text(data.get("reason"), 2000, "relation reason", required=True)
            row = self.new_edge(asset, endpoints["source"]["id"], endpoints["target"]["id"], values, why,
                                pins=self.parse_pins(data.get("evidence", [])))
            return self.detail("edge", row)

        asset = ident(data.get("id"))
        old = self._edge(asset)
        require(old is not None and old["project"] == self.store.project, "knowledge edge is unavailable")
        require(old["version"] == version(data.get("expected"), "expected revision"), "stale knowledge edge revision")
        next_version = version(old["version"] + 1)
        if action == "delete":
            # An owner can withdraw a link after a remote endpoint has been revoked.
            keys(data, "action id expected reason", "delete relation")
            require(old["status"] != "deleted", "relation is already deleted")
            why = text(data.get("reason"), 2000, "deletion reason", required=True)
            row = self.record_edge(asset, next_version, old, "deleted", why, "edge_delete",
                                   pins=self.pins("edge", asset, old["version"]))
            return self.detail("edge", row) if self.endpoints_visible(row) else {"id": asset, "version": next_version, "status": "deleted"}

        endpoints = {side: self.subject("node", old[side], active=True) for side in ("source", "target")}
        self.linkable(endpoints["source"], endpoints["target"])
        if action == "rollback":
            keys(data, "action id expected version reason", "rollback relation")
            selected = self.subject("edge", asset, version(data.get("version")), own=True)
            require(selected["version"] < old["version"] and selected["status"] != "deleted", "choose an earlier non-deleted relation revision")
            values = dict(selected)
            values["visibility"], values["audience"], values["grant_epoch"] = self.narrow_scope(old, selected)
            status = selected["status"]
            detail = {"restored_version": selected["version"]}
            pins = self.pins("edge", asset, selected["version"])
        else:
            keys(data, "action id expected kind source_version target_version reason status visibility audience evidence", "revise relation")
            require(old["status"] != "deleted", "roll back a deleted relation to restore it")
            values = self.edge_values(data, endpoints, old)
            status = choice(data.get("status", old["status"]), EDGE_STATES[:2], "relation state")
            detail = None
            pins = self.next_pins("edge", old, data)
        why = text(data.get("reason", old["reason"]), 2000, "relation reason", required=True)
        if action == "revise":
            require(why != old["reason"] or status != old["status"] or any(value != old[key] for key, value in values.items()) or
                    pins != self.pins("edge", asset, old["version"]), "relation revision has no changes")
        if status == "proposed":
            self.check_relation(asset, old["source"], old["target"], values["kind"])
        row = self.record_edge(asset, next_version, values, status, why, "edge_" + action, detail=detail, pins=pins)
        return self.detail("edge", row)

    def provenance_edge(self, source, target, kind, reason):
        return self.new_edge("rel-" + uuid4().hex, source["id"], target["id"],
                             {"kind": kind, "source_version": source["version"], "target_version": target["version"],
                              "visibility": "global", "audience": "[]", "grant_epoch": self.epoch()},
                             reason, action=kind)

    def merge(self, data):
        keys(data, f"id expected sources reason {NODE_FIELDS}", "merge knowledge")
        target = self.expected("node", data, active=True)
        raw = data.get("sources")
        require(isinstance(raw, list) and 1 <= len(raw) <= 16, "choose 1–16 source revisions to merge")
        reason = text(data.get("reason"), 1200, "merge reason", required=True)
        sources = []
        for source in raw:
            keys(source, "id expected", "merge source")
            sources.append(self.expected("node", source, active=True))
        require(len({target["id"], *(source["id"] for source in sources)}) == len(sources) + 1, "merge source IDs must be distinct from the target")
        require(all(source["status"] != "superseded" for source in sources) and target["status"] != "superseded",
                "reactivate superseded knowledge before merging")
        values = self.node_values(data, target)
        result = self.record_node(target["id"], version(target["version"] + 1), values, target["status"], reason, "merge",
                                  detail={"sources": [[source["id"], source["version"]] for source in sources]},
                                  pins=self.next_pins("node", target, data))
        superseded, edges = [], []
        for source in sources:
            changed = self.record_node(source["id"], version(source["version"] + 1), source, "superseded", reason,
                                       "merge_source", detail={"target": [result["id"], result["version"]]},
                                       pins=self.pins("node", source["id"], source["version"]))
            superseded.append(self.summary("node", changed))
            edges.append(self.summary("edge", self.provenance_edge(result, source, "merged_from", reason)))
        return {"record": self.detail("node", result), "sources": superseded, "edges": edges}

    def split(self, data):
        keys(data, "id expected parts reason", "split knowledge")
        source = self.expected("node", data, active=True)
        raw = data.get("parts")
        require(isinstance(raw, list) and 2 <= len(raw) <= 16, "provide 2–16 split parts")
        reason = text(data.get("reason"), 1200, "split reason", required=True)
        parts, edges = [], []
        original_scope = {"visibility": source["visibility"], "audience": source["audience"], "grant_epoch": source["grant_epoch"]}
        for part in raw:
            keys(part, f"id {NODE_FIELDS}", "split part")
            values = self.node_values({"kind": source["kind"], **part})
            if "visibility" not in part and "audience" not in part:
                values.update(original_scope)
            asset = ident(part["id"]) if "id" in part else "kg-" + uuid4().hex
            row = self.new_node(asset, values, self.parse_pins(part.get("evidence", [])), "split_part", reason)
            parts.append(self.summary("node", row))
            edges.append(self.summary("edge", self.provenance_edge(row, source, "split_from", reason)))
        current = self.record_node(source["id"], version(source["version"] + 1), source, source["status"], reason, "split",
                                   detail={"parts": [[part["id"], part["version"]] for part in parts]},
                                   pins=self.pins("node", source["id"], source["version"]))
        return {"record": self.detail("node", current), "parts": parts, "edges": edges}

    def evidence(self, asset, revision):
        from research_graph_evidence import open_evidence

        key = asset, revision
        if key not in self.evidence_cache:
            self.evidence_cache[key] = open_evidence(self.store, asset, revision)
        return self.evidence_cache[key]

    def parse_pins(self, raw):
        require(isinstance(raw, list) and len(raw) <= 16, "select up to 16 exact evidence revisions")
        pins = []
        for item in raw:
            if isinstance(item, list):
                require(len(item) == 2, "expected [evidence ID, version]")
                asset, revision = item
                stance = "supports"
            else:
                keys(item, "id version stance", "evidence link")
                asset, revision = item.get("id"), item.get("version")
                stance = choice(item.get("stance", "supports"), ("supports", "contradicts", "context"), "evidence stance")
            asset, revision = ident(asset), version(revision)
            require(self.evidence(asset, revision)["status"] != "unavailable", "evidence revision is unavailable")
            pins.append((asset, revision, stance))
        require(len({asset for asset, _, _ in pins}) == len(pins), "select one revision per evidence record")
        return sorted(pins)

    def pins(self, subject, asset, revision):
        return [tuple(row) for row in self.db.execute("""SELECT evidence_id,evidence_version,stance FROM rkg_source_links
            WHERE subject=? AND id=? AND version=? ORDER BY evidence_id""", (subject, asset, revision))]

    def next_pins(self, subject, current, data):
        if "evidence" in data:
            return self.parse_pins(data["evidence"])
        return self.pins(subject, current["id"], current["version"])

    def record_pins(self, subject, asset, revision, pins):
        if pins:
            self.db.executemany("INSERT INTO rkg_source_links VALUES(?,?,?,?,?,?)",
                                ((subject, asset, revision, *pin) for pin in pins))

    def live_pins(self, subject, row):
        result = []
        for asset, revision, stance in self.pins(subject, row["id"], row["version"]):
            evidence = self.evidence(asset, revision)
            if evidence["status"] != "unavailable":
                result.append({**evidence, "stance": stance})
        return result

    def has_evidence(self, subject, asset, revision, kind):
        return any(self.evidence(ref, rev).get("kind") == kind for ref, rev, _ in self.pins(subject, asset, revision))

    def approved_pins(self, subject, row):
        approved = []
        for asset, revision, stance in self.pins(subject, row["id"], row["version"]):
            evidence = self.evidence(asset, revision)
            check = evidence.get("verification", {})
            if (stance == "supports" and evidence["status"] == "verified" and check.get("integrity") == "verified" and
                    check.get("review") == "accepted"):
                approved.append((asset, revision))
        return approved

    def sufficient(self, subject, row, approved):
        if subject == "edge" and row["kind"] == "reproduces":
            from research_graph_evidence import independent_replication

            # At least two separately sourced acquisitions, each pinned to the
            # endpoint version it substantiates and included in this edge review.
            approved = set(approved)
            left = approved.intersection((asset, rev) for asset, rev, stance in
                                         self.pins("node", row["source"], row["source_version"]) if stance == "supports")
            right = approved.intersection((asset, rev) for asset, rev, stance in
                                          self.pins("node", row["target"], row["target_version"]) if stance == "supports")
            return any(independent_replication(self.store, list(a), list(b)) for a in sorted(left) for b in sorted(right) if a != b)
        return bool(approved)

    def qualified_reviews(self, subject, row):
        for review in self.db.execute("""SELECT * FROM rkg_reviews WHERE subject=? AND id=? AND version=? AND at<=?
                                      ORDER BY at,actor""", (subject, row["id"], row["version"], self.view_time)):
            if (self.grant(row["project"], review["project"], "knowledge_review", review["grant_epoch"]) and
                    self.grant(row["project"], review["project"], "knowledge", review["grant_epoch"])):
                yield review

    def assessment(self, subject, row):
        key = subject, row["id"], row["version"]
        if key not in self.assessments:
            approved_reviews = []
            for review in self.qualified_reviews(subject, row):
                if review["decision"] == "reject":
                    self.assessments[key] = "rejected", "rejected"
                    return self.assessments[key]
                approved_reviews.append(review)
            if approved_reviews:
                current = set(self.approved_pins(subject, row))
                verified = False
                if subject == "node" or self.endpoints_current(row):
                    for review in approved_reviews:
                        reviewed = set(map(tuple, json.loads(review["evidence"])))
                        if reviewed <= current and self.sufficient(subject, row, reviewed):
                            verified = True
                            break
                value = ("verified" if verified else "unavailable"), "approved"
            else:
                value = "unverified", "pending"
            self.assessments[key] = value
        return self.assessments[key]

    def validation(self, subject, asset, revision):
        stored = self.assessments.get((subject, asset, revision))
        if stored is not None:
            return stored[0]
        row = self._node(asset, revision) if subject == "node" else self._edge(asset, revision)
        return self.assessment(subject, row)[0]

    def review(self, data):
        keys(data, "id expected edge decision reason", "review knowledge")
        require(self.store.operator, "formal knowledge review requires operator authorization")
        subject = subject_kind(data)
        row = self.expected(subject, data, own=False, active=True)
        require(row["status"] != "withdrawn", "a withdrawn relation cannot be reviewed")
        if subject == "edge":
            require(self.endpoints_current(row), "update the relation to the current endpoint revisions before reviewing it")
        require(self.grant(row["project"], self.store.project, "knowledge_review"), "knowledge review scope is required")
        require(self.store.actor not in (row["created_by"], row["actor"]) and
                (not self.store.root_session or self.store.root_session not in (row["origin_root"], row["actor_root"])),
                "review must be independent of the authors of this revision")
        decision = choice(data.get("decision"), ("approve", "reject"), "review decision")
        reason = text(data.get("reason"), 2000, "review reason", required=True)
        require(self.db.execute("SELECT 1 FROM rkg_reviews WHERE subject=? AND id=? AND version=? AND actor=?",
                                (subject, row["id"], row["version"], self.store.actor)).fetchone() is None,
                "this reviewer has already adjudicated this revision")
        approved = self.approved_pins(subject, row) if decision == "approve" else []
        if decision == "approve":
            require(self.sufficient(subject, row, approved), "approval requires currently approved scientific evidence for this exact revision")
            from research_graph_evidence import evidence_authored_by

            require(not any(evidence_authored_by(self.store, asset, revision, self.store.actor) for asset, revision in approved),
                    "review must be independent of the supporting evidence authors")
        self.db.execute("INSERT INTO rkg_reviews VALUES(?,?,?,?,?,?,?,?,?,?)",
                        (subject, row["id"], row["version"], self.store.actor, self.store.project, self.epoch(),
                         json_text(approved), decision, reason, self.now))
        self.assessments.pop((subject, row["id"], row["version"]), None)
        self.store.audit("rkg", "review", row["id"], row["version"], row["version"], {"subject": subject, "decision": decision})
        return self.detail(subject, row)

    def contribute(self, data):
        keys(data, "id expected kind body evidence", "append knowledge contribution")
        row = self.expected("node", data, own=False, active=True)
        require(self.grant(row["project"], self.store.project, "knowledge_contribute"), "knowledge contribution scope is required")
        kind = choice(data.get("kind"), CONTRIBUTIONS, "contribution kind")
        body = text(data.get("body"), 12000, "contribution", required=True)
        pins = self.parse_pins(data.get("evidence", []))
        if pins and row["project"] != self.store.project:
            from research_graph_evidence import evidence_visible_to

            require(all(evidence_visible_to(self.store, asset, revision, row["project"]) for asset, revision, _ in pins),
                    "share the pinned evidence revisions with the destination project first")
        item = "note-" + uuid4().hex
        self.db.execute("""INSERT INTO rkg_contributions(id,target,version,actor,project,grant_epoch,kind,body,at)
            VALUES(?,?,?,?,?,?,?,?,?)""", (item, row["id"], row["version"], self.store.actor, self.store.project, self.epoch(), kind, body, wall()))
        self.record_pins("contribution", item, 1, pins)
        self.store.audit("rkg", "contribute", row["id"], row["version"], row["version"], {"contribution": item, "kind": kind})
        return self.contribution(self.db.execute("SELECT * FROM rkg_contributions WHERE id=?", (item,)).fetchone())

    def contribution(self, row):
        result = {key: row[key] for key in ("id", "target", "version", "project", "actor", "kind", "body", "at")}
        result["evidence"] = self.live_pins("contribution", {"id": row["id"], "version": 1})
        return result

    def contribution_visible(self, owner, contributor, epoch):
        return (self.grant(owner, contributor, "knowledge_contribute", epoch) and
                self.grant(owner, contributor, "knowledge", epoch))

    def contribution_page(self, row, *, after=None, limit=16):
        owner = row["project"]
        reader = self.store.project
        rows = []
        if after is None:
            after = 2**63 - 1
        for note in self.db.execute("""SELECT * FROM rkg_contributions WHERE target=? AND version=? AND seq<?
            AND (?=? OR project=?) ORDER BY seq DESC""", (row["id"], row["version"], after, owner, reader, reader)):
            if self.contribution_visible(owner, note["project"], note["grant_epoch"]):
                rows.append(note)
                if len(rows) > limit:
                    break
        return [self.contribution(note) for note in rows[:limit]], rows[limit - 1]["seq"] if len(rows) > limit else None

    def detail(self, subject, row):
        result = self.summary(subject, row, detail=True)
        result["evidence"] = self.live_pins(subject, row)
        result["reviews"] = []
        for review in self.qualified_reviews(subject, row):
            if self.store.project in (row["project"], review["project"]) or review["project"] == row["project"]:
                result["reviews"].append({key: review[key] for key in ("project", "actor", "decision", "reason", "at")})
                result["reviews"][-1]["version"] = review["version"]
            if len(result["reviews"]) == 24:
                break
        if subject == "node":
            result["contributions"], result["contributions_before"] = self.contribution_page(row)
        return result

    def get(self, data):
        keys(data, "id version contributions_before", "get knowledge")
        row = self.subject("node", data.get("id"), data.get("version"))
        result = self.detail("node", row)
        if "contributions_before" in data:
            before = bounded_int(data["contributions_before"], 1, 2**63 - 1, "contributions cursor")
            result["contributions"], result["contributions_before"] = self.contribution_page(row, after=before)
        return result

    def revision_acl(self, table, head, exact, current):
        return f"""({self.acl(head, exact)} AND ({head}.project=:viewer OR NOT EXISTS(
            SELECT 1 FROM {table} hidden WHERE hidden.id={head}.id
            AND hidden.version>{exact}.version AND hidden.version<{current}.version
            AND NOT {self.acl(head, 'hidden')})))"""

    def taxonomy(self):
        if not self.db.execute("SELECT 1 FROM sqlite_schema WHERE name='asset_categories'").fetchone():
            return []
        return [dict(row) for row in self.db.execute(
            "SELECT id,version,label,parent,redirect FROM asset_categories WHERE domain='rkg' ORDER BY id")]

    def category_aliases(self, category):
        wanted = fold(category)
        rows = {row["id"]: row for row in self.taxonomy()}
        if not rows:
            return [wanted]

        def resolve(asset):
            visited = set()
            while asset in rows and rows[asset]["redirect"] and asset not in visited:
                visited.add(asset)
                asset = rows[asset]["redirect"]
            return asset

        selected = {resolve(key) for key, row in rows.items() if wanted in (fold(key), fold(row["label"]))}
        children = {}
        for key, row in rows.items():
            if row["parent"]:
                children.setdefault(resolve(row["parent"]), set()).add(resolve(key))
        queue = list(selected)
        while queue:
            found = children.get(queue.pop(), set()) - selected
            selected.update(found)
            queue.extend(found)
        aliases = {wanted}
        for key, row in rows.items():
            if resolve(key) in selected:
                aliases.update((fold(key), fold(row["label"])))
        return sorted(aliases)

    def node_status(self):
        verified = ",".join(f"'{status}'" for status in VERIFIED_LIFECYCLES)
        return f"""CASE WHEN v.status IN ({verified}) AND
            EXISTS(SELECT 1 FROM rkg_reviews r WHERE r.subject='node' AND r.id=v.id AND r.version=v.version) AND
            rkg_validation('node',v.id,v.version)='verified' THEN 'verified' ELSE v.status END"""

    def node_query(self, data, *, at=None):
        params = {"viewer": self.store.project}
        condition = [self.acl("n", "v")]
        table = "rkg_node_versions"
        if at is not None:
            params["at"] = at
            condition = [self.acl("n", "current_node"), self.revision_acl(table, "n", "v", "current_node")]
        selected = _historical(table, "n", "at" if at is not None else None)
        source = f"FROM rkg_nodes n JOIN {table} v ON v.id=n.id AND v.version={selected}"
        if at is not None:
            source += f" JOIN {table} current_node ON current_node.id=n.id AND current_node.version=n.version"

        def restrict(name, value, expression):
            params[name] = value
            condition.append(expression)

        if "id" in data:
            restrict("node_id", ident(data["id"]), "v.id=:node_id")
        if "kind" in data:
            restrict("kind", choice(data["kind"], KINDS, "knowledge kind"), "v.kind=:kind")
        require(not {"project", "projects"} <= data.keys(), "select project or projects")
        if "project" in data or "projects" in data:
            projects = [data["project"]] if "project" in data else data["projects"]
            require(isinstance(projects, list) and 1 <= len(projects) <= 16, "choose 1–16 projects")
            restrict("projects", json_text(sorted({self.store.project_id(ident(value)) for value in projects})),
                     "n.project IN (SELECT value FROM json_each(:projects))")
        if "status" in data:
            statuses = set(COMMON_STATES) | {state for spec in KINDS.values() for state in spec[2].split()} | {"verified"}
            restrict("status", choice(data["status"], statuses, "lifecycle state"), self.node_status() + "=:status")
        else:
            condition.append("v.status<>'deleted'")
        if "validation" in data:
            restrict("validation", choice(data["validation"], ("unverified", "verified", "rejected", "unavailable"), "validation state"),
                     "rkg_validation('node',v.id,v.version)=:validation")
        if "evidence_kind" in data:
            restrict("evidence_kind", text(data["evidence_kind"], 80, "evidence type", required=True),
                     "EXISTS(SELECT 1 FROM rkg_source_links p WHERE p.subject='node' AND p.id=v.id AND p.version=v.version) "
                     "AND rkg_has_evidence('node',v.id,v.version,:evidence_kind)")
        if "importance" in data:
            restrict("importance", bounded_int(data["importance"], 0, 100, "minimum importance"), "v.importance>=:importance")
        if "cross_project_contributions" in data:
            require(type(data["cross_project_contributions"]) is bool, "cross-project contributions filter must be boolean")
            if data["cross_project_contributions"]:
                condition.append("""EXISTS(SELECT 1 FROM rkg_contributions c
                    WHERE c.target=v.id AND c.version=v.version AND c.project<>n.project
                    AND (n.project=:viewer OR c.project=:viewer)
                    AND rkg_contribution_visible(n.project,c.project,c.grant_epoch))""")
        for name, column in (("domain", "domains"), ("tag", "tags")):
            if name in data:
                restrict(name, fold(text(data[name], 80, name, required=True)),
                         f"EXISTS(SELECT 1 FROM json_each(v.{column}) WHERE rkg_fold(value)=:{name})")
        if "category" in data:
            aliases = self.category_aliases(text(data["category"], 80, "category", required=True))
            restrict("categories", json_text(aliases), "EXISTS(SELECT 1 FROM json_each(v.category) WHERE "
                     "rkg_fold(value) IN (SELECT value FROM json_each(:categories)))")
        if "since" in data:
            restrict("since", stamp(data["since"], "since"), "v.updated_at>=:since")
        if "until" in data:
            restrict("until", stamp(data["until"], "until"), "v.updated_at<=:until")
        require(params.get("since", 0) <= params.get("until", math.inf), "invalid time range")

        query = fold(text(data.get("query", ""), 240, "search query"))
        score = "0"
        if query:
            tokens = list(dict.fromkeys(query.split()))
            require(len(tokens) <= 12, "search up to 12 terms")
            params["query"] = query
            if at is None and data.get("status") != "deleted":
                source += " JOIN rkg_search f ON f.rowid=n.seq"
                searchable = [f"f.{column}" for column in ("id", "title", "summary", "body", "metadata")]
                indexed = [token for token in tokens if len(token) >= 3]
                if indexed:
                    restrict("match", " AND ".join('"' + token.replace('"', '""') + '"' for token in indexed), "rkg_search MATCH :match")
            else:
                searchable = ["v.id", "rkg_fold(v.title)", "rkg_fold(v.summary)", "rkg_fold(v.body)",
                              "rkg_fold(v.kind || ' ' || v.applicability || ' ' || COALESCE((SELECT group_concat(value,' ') "
                              "FROM json_each(v.fields)),'') || ' ' || COALESCE((SELECT group_concat(value,' ') "
                              "FROM json_each(v.category)),'') || ' ' || COALESCE((SELECT group_concat(value,' ') "
                              "FROM json_each(v.domains)),'') || ' ' || COALESCE((SELECT group_concat(value,' ') "
                              "FROM json_each(v.tags)),''))"]
                indexed = []
            score_parts = ["140*(v.id=:query)", f"36*({searchable[1]}=:query)"]
            for index, token in enumerate(tokens):
                name = f"term{index}"
                params[name] = token
                matches = [f"(instr({column},:{name})>0)" for column in searchable]
                if token not in indexed:
                    condition.append("(" + " OR ".join(matches) + ")")
                score_parts.extend(f"{weight}*{match}" for weight, match in zip((20, 12, 7, 3, 2), matches))
            score = " + ".join(score_parts)
        return source, condition, params, score

    def search(self, data):
        keys(data, FILTERS, "search knowledge")
        sort = choice(data.get("sort", "rank" if data.get("query") else "recent"),
                      ("rank", "relevance", "recent", "oldest", "title", "importance"), "search sort")
        source, conditions, params, lexical = self.node_query(data)
        limit, binding, cursor = page_args(data, "search")
        if sort in ("rank", "relevance"):
            saved = anchor(cursor, (int,), (int, float), (str,))
            candidates = self.db.execute(f"""SELECT {NODE_SUMMARY_COLUMNS},({lexical}) AS lexical {source}
                WHERE {' AND '.join(conditions)} ORDER BY lexical DESC,v.updated_at DESC,v.id LIMIT {MAX_RANKED + 1}""", params).fetchall()
            ranked = []
            for row in candidates[:MAX_RANKED]:
                state, _ = self.assessment("node", row)
                boost = 8 if state == "verified" else -4 if state == "rejected" else 0
                metric = row["lexical"] + boost
                key = -metric, -row["updated_at"], row["id"]
                if saved is None or key > tuple(saved):
                    ranked.append((key, metric, row))
            ranked.sort(key=lambda item: item[0])
            return {"records": [{**self.summary("node", row), "rank": metric} for _, metric, row in ranked[:limit]],
                    "next_cursor": encode_cursor(binding, ranked[limit - 1][0]) if len(ranked) > limit else None,
                    "ranked_capped": len(candidates) > MAX_RANKED}

        order = {"recent": "-v.updated_at", "oldest": "v.updated_at", "title": "rkg_fold(v.title)", "importance": "-v.importance"}[sort]
        saved = anchor(cursor, (str,) if sort == "title" else (int, float), (str,))
        if saved is not None:
            params["order_key"], params["order_id"] = saved
            conditions.append(f"(({order}),v.id)>(:order_key,:order_id)")
        params["limit"] = limit + 1
        rows = self.db.execute(f"""SELECT {NODE_SUMMARY_COLUMNS},({order}) AS order_key {source}
            WHERE {' AND '.join(conditions)} ORDER BY order_key,v.id LIMIT :limit""", params).fetchall()
        return {"records": [self.summary("node", row) for row in rows[:limit]], "ranked_capped": False,
                "next_cursor": encode_cursor(binding, [rows[limit - 1]["order_key"], rows[limit - 1]["id"]]) if len(rows) > limit else None}

    def edge_query(self, *, historical=False, all_versions=False):
        nodes, versions = "rkg_node_versions", "rkg_edge_versions"
        selected = "" if all_versions else f" AND v.version={_historical(versions, 'e', 'at' if historical else None)}"
        source = f"FROM rkg_edges e JOIN {versions} v ON v.id=e.id{selected}"
        conditions = [self.acl("e", "v")]
        if historical or all_versions:
            source += f" JOIN {versions} cur ON cur.id=e.id AND cur.version=e.version"
            conditions = [self.acl("e", "cur"), self.revision_acl(versions, "e", "v", "cur")]
        for side, prefix in (("source", "s"), ("target", "t")):
            endpoint, current, pinned = prefix + "n", prefix + "now", prefix + "pin"
            source += f""" JOIN rkg_nodes {endpoint} ON {endpoint}.id=e.{side}
                JOIN {nodes} {current} ON {current}.id={endpoint}.id AND {current}.version={endpoint}.version
                JOIN {nodes} {pinned} ON {pinned}.id={endpoint}.id AND {pinned}.version=v.{side}_version"""
            conditions.extend((self.acl(endpoint, current), self.revision_acl(nodes, endpoint, pinned, current)))
            if historical or all_versions:
                current_pin = prefix + "current_pin"
                source += f" JOIN {nodes} {current_pin} ON {current_pin}.id={endpoint}.id AND {current_pin}.version=cur.{side}_version"
                conditions.append(self.revision_acl(nodes, endpoint, current_pin, current))
            if historical:
                at_node = prefix + "at"
                source += f" JOIN {nodes} {at_node} ON {at_node}.id={endpoint}.id AND {at_node}.version={_historical(nodes, endpoint, 'at')}"
                conditions.extend((f"{at_node}.status<>'deleted'", self.revision_acl(nodes, endpoint, at_node, current)))
            elif not all_versions:
                conditions.append(f"{current}.status<>'deleted'")
        return source, conditions

    def edge_rows(self, source, conditions, params, *, order="e.id", limit=MAX_PAGE):
        return self.db.execute(f"""SELECT {_snapshot_columns('e', 'v')},e.source,e.target {source}
            WHERE {' AND '.join(conditions)} ORDER BY {order} LIMIT :edge_limit""", {**params, "edge_limit": limit}).fetchall()

    def endpoint_nodes(self, edges, *, at=None):
        ids = sorted({row[side] for row in edges for side in ("source", "target")})
        if not ids:
            return []
        source, conditions, params, _ = self.node_query({}, at=at)
        conditions.append("n.id IN (SELECT value FROM json_each(:ids))")
        params["ids"] = json_text(ids)
        return [self.summary("node", row) for row in self.db.execute(f"""SELECT {NODE_SUMMARY_COLUMNS} {source}
            WHERE {' AND '.join(conditions)} ORDER BY n.id""", params)]

    def time_bounds(self, data, params, conditions):
        for bound, comparator in (("since", ">="), ("until", "<=")):
            if bound in data:
                params[bound] = stamp(data[bound], bound)
                conditions.append(f"v.updated_at{comparator}:{bound}")
        require(params.get("since", 0) <= params.get("until", math.inf), "invalid time range")

    def edges(self, data):
        keys(data, "id source target kind status since until at limit cursor", "find relations")
        limit, binding, cursor = page_args(data, "edges")
        saved = anchor(cursor, (str,))
        at = stamp(data["at"], "at") if "at" in data else None
        if at is not None:
            self.view_time = min(at, self.now)
        params = {"viewer": self.store.project, "at": at}
        source, conditions = self.edge_query(historical=at is not None)
        if "id" in data:
            params["node"] = self.subject("node", data["id"], active=at is None)["id"]
            conditions.append("(e.source=:node OR e.target=:node)")
        for direction in ("source", "target"):
            if direction in data:
                params[direction] = self.subject("node", data[direction], active=at is None)["id"]
                conditions.append(f"e.{direction}=:{direction}")
        if "kind" in data:
            params["kind"] = choice(data["kind"], EDGE_KINDS, "relation kind")
            conditions.append("v.kind=:kind")
        params["status"] = choice(data.get("status", "proposed"), (*EDGE_STATES, "verified"), "relation state")
        if params["status"] == "verified":
            conditions.extend(("v.status='proposed'", "rkg_validation('edge',v.id,v.version)='verified'"))
        else:
            conditions.append("v.status=:status")
        self.time_bounds(data, params, conditions)
        if saved:
            params["after"] = saved[0]
            conditions.append("e.id>:after")
        rows = self.edge_rows(source, conditions, params, limit=limit + 1)
        return {"nodes": self.endpoint_nodes(rows[:limit], at=at), "edges": [self.summary("edge", row) for row in rows[:limit]],
                "next_cursor": encode_cursor(binding, [rows[limit - 1]["id"]]) if len(rows) > limit else None}

    def history(self, data):
        keys(data, "id edge since until limit cursor", "knowledge history")
        subject = subject_kind(data)
        head = self.subject(subject, data.get("id"))
        limit, binding, cursor = page_args(data, "history")
        saved = anchor(cursor, (int,))
        params = {"viewer": self.store.project, "id": head["id"], "before": saved[0] if saved else MAX_VERSION + 1}
        if subject == "node":
            source = """FROM rkg_nodes n JOIN rkg_node_versions v ON v.id=n.id
                JOIN rkg_node_versions c ON c.id=n.id AND c.version=n.version"""
            conditions = [self.revision_acl("rkg_node_versions", "n", "v", "c")]
        else:
            source, conditions = self.edge_query(all_versions=True)
        conditions.extend(("v.id=:id", "v.version<:before"))
        self.time_bounds(data, params, conditions)
        if subject == "node":
            rows = self.db.execute(f"""SELECT {NODE_SUMMARY_COLUMNS} {source} WHERE {' AND '.join(conditions)}
                ORDER BY v.version DESC LIMIT :limit""", {**params, "limit": limit + 1}).fetchall()
        else:
            rows = self.edge_rows(source, conditions, params, order="v.version DESC", limit=limit + 1)
        return {"id": head["id"], "subject": subject, "versions": [
            {**self.summary(subject, row), "reason": row["reason"], "actor": row["actor"]} for row in rows[:limit]],
            "next_cursor": encode_cursor(binding, [rows[limit - 1]["version"]]) if len(rows) > limit else None}

    def walk(self, root, depth, mode, source, conditions, params):
        distance = {root: 0}
        frontier = [root]
        parents = "e.source IN (SELECT value FROM json_each(:frontier)) AND e.target NOT IN (SELECT key FROM json_each(:seen))"
        children = "e.target IN (SELECT value FROM json_each(:frontier)) AND e.source NOT IN (SELECT key FROM json_each(:seen))"
        if mode == "ancestors":
            step, neighbor = parents, "e.target"
        elif mode == "descendants":
            step, neighbor = children, "e.source"
        else:
            step, neighbor = f"(({parents}) OR ({children}))", f"CASE WHEN {parents} THEN e.target ELSE e.source END"
        where = " AND ".join((*conditions, "(" + step + ")"))
        for hops in range(1, depth + 1):
            remaining = MAX_GRAPH - len(distance)
            rows = self.db.execute(f"""SELECT DISTINCT {neighbor} AS neighbor {source} WHERE {where}
                ORDER BY neighbor LIMIT :step_limit""", {**params, "frontier": json_text(frontier), "seen": json_text(distance),
                                                            "step_limit": remaining + 1}).fetchall()
            frontier = [row[0] for row in rows[:remaining]]
            distance.update(dict.fromkeys(frontier, hops))
            if len(rows) > remaining:
                return distance, True
            if not frontier:
                break
        return distance, False

    def graph(self, data):
        keys(data, FILTERS + " at depth mode edge_kind", "knowledge graph")
        depth = bounded_int(data.get("depth", 1), 0, 8, "graph depth")
        mode = choice(data.get("mode", "neighborhood"), ("neighborhood", "ancestors", "descendants"), "traversal mode")
        at = stamp(data["at"], "at") if "at" in data else None
        if at is not None:
            self.view_time = min(at, self.now)
        limit, binding, cursor = page_args(data, "graph", default=32)
        edge_source, edge_conditions = self.edge_query(historical=at is not None)
        edge_params = {"viewer": self.store.project, "at": at}
        edge_conditions.append("v.status='proposed'")
        if "edge_kind" in data:
            kind = choice(data["edge_kind"], EDGE_KINDS, "relation kind")
            require(mode == "neighborhood" or kind in LINEAGE, "ancestor and descendant views use lineage relations")
            edge_params["edge_kind"] = kind
            edge_conditions.append("v.kind=:edge_kind")
        elif mode != "neighborhood":
            edge_params["lineage"] = json_text(LINEAGE)
            edge_conditions.append("v.kind IN (SELECT value FROM json_each(:lineage))")

        filters = {key: value for key, value in data.items() if key in FILTERS.split() and key != "id"}
        node_source, node_conditions, node_params, lexical = self.node_query(filters, at=at)
        node_params["limit"] = limit + 1
        root = None
        truncated = False
        if "id" in data:
            asset = self.subject("node", data["id"], active=at is None)["id"]
            root_source, root_conditions, root_params, _ = self.node_query({"id": asset}, at=at)
            root = self.db.execute(f"SELECT {NODE_SUMMARY_COLUMNS} {root_source} WHERE {' AND '.join(root_conditions)}", root_params).fetchone()
            require(root is not None, "knowledge node is unavailable at this time")
            distance, truncated = self.walk(asset, depth, mode, edge_source, edge_conditions, edge_params)
            distance.pop(asset)
            node_params["distance"] = json_text(distance)
            node_source += " JOIN json_each(:distance) walk ON walk.key=v.id"
            order = "walk.value"
            saved = anchor(cursor, (int,), (str,))
        else:
            require(mode == "neighborhood", "choose a root node to traverse lineage")
            sort = choice(data.get("sort", "recent"), ("recent", "oldest", "title", "importance", "rank", "relevance"), "graph sort")
            order = {"recent": "-v.updated_at", "oldest": "v.updated_at", "title": "rkg_fold(v.title)",
                     "importance": "-v.importance", "rank": f"-({lexical})", "relevance": f"-({lexical})"}[sort]
            saved = anchor(cursor, (str,) if sort == "title" else (int, float), (str,))
        if saved:
            node_params["after"], node_params["after_id"] = saved
            node_conditions.append(f"(({order}),v.id)>(:after,:after_id)")
        rows = self.db.execute(f"""SELECT {NODE_SUMMARY_COLUMNS},({order}) AS order_key {node_source}
            WHERE {' AND '.join(node_conditions)} ORDER BY order_key,v.id LIMIT :limit""", node_params).fetchall()
        nodes = [{**self.summary("node", root), "distance": 0}] if root else []
        for row in rows[:limit]:
            item = self.summary("node", row)
            if root:
                item["distance"] = row["order_key"]
            nodes.append(item)
        edge_page = []
        max_edges = min(240, max(64, limit * 4))
        if nodes:
            edge_params["shown"] = json_text([node["id"] for node in nodes])
            edge_conditions.extend(("e.source IN (SELECT value FROM json_each(:shown))", "e.target IN (SELECT value FROM json_each(:shown))"))
            edge_page = self.edge_rows(edge_source, edge_conditions, edge_params, limit=max_edges + 1)
        return {"nodes": nodes, "edges": [self.summary("edge", row) for row in edge_page[:max_edges]], "mode": mode,
                "depth": depth, "at": at, "truncated": truncated, "edges_truncated": len(edge_page) > max_edges,
                "next_cursor": encode_cursor(binding, [rows[limit - 1]["order_key"], rows[limit - 1]["id"]]) if len(rows) > limit else None}

    def duplicate_candidates(self, row):
        title = fold(row["title"])
        tokens = sorted(words(title), key=lambda term: (-len(term), term))
        indexed = [token for token in tokens if len(token) >= 3][:6]
        terms = ["rkg_fold(v.title)=:title"]
        source, conditions, params, _ = self.node_query({})
        params.update(id=row["id"], title=title)
        if indexed:
            params["matches"] = "title : (" + " OR ".join('"' + token.replace('"', '""') + '"' for token in indexed) + ")"
            terms.append("n.seq IN (SELECT rowid FROM rkg_search WHERE rkg_search MATCH :matches)")
        terms.append("""EXISTS(SELECT 1 FROM rkg_source_links a JOIN rkg_source_links b
            ON a.evidence_id=b.evidence_id AND a.evidence_version=b.evidence_version
            WHERE a.subject='node' AND a.id=:id AND a.version=:revision AND b.subject='node' AND b.id=v.id AND b.version=v.version)""")
        params["revision"] = row["version"]
        conditions.extend(("v.id<>:id", "(" + " OR ".join(terms) + ")"))
        return self.db.execute(f"""SELECT {NODE_SUMMARY_COLUMNS} {source} WHERE {' AND '.join(conditions)}
            ORDER BY (rkg_fold(v.title)=:title) DESC,v.updated_at DESC,v.id LIMIT {MAX_RANKED + 1}""", params).fetchall()

    def live_identity_pins(self, row):
        return {(asset, revision) for asset, revision, _ in self.pins("node", row["id"], row["version"])
                if self.evidence(asset, revision)["status"] == "verified"}

    def duplicates(self, data):
        keys(data, "id limit cursor", "knowledge duplicates")
        row = self.subject("node", data.get("id"), active=True)
        limit, binding, cursor = page_args(data, "duplicates", default=12)
        saved = anchor(cursor, (int,), (str,))
        candidates = self.duplicate_candidates(row)
        title, labels = fold(row["title"]), words(row["title"])
        pins = self.live_identity_pins(row)
        matches = []
        for peer in candidates[:MAX_RANKED]:
            same_title = fold(peer["title"]) == title
            peer_labels = words(peer["title"])
            overlap = len(labels & peer_labels) / max(1, len(labels | peer_labels))
            peer_pins = self.live_identity_pins(peer) if pins else set()
            same_source = bool(pins & peer_pins)
            if not same_source and (same_title or overlap >= .5) and pins and peer_pins:
                from research_graph_evidence import same_acquisition

                same_source = any(same_acquisition(self.store, list(a), list(b)) for a in sorted(pins)[:4] for b in sorted(peer_pins)[:4])
            similarity = int(overlap * 40)
            if not (same_source or same_title or (row["kind"] == peer["kind"] and overlap >= .75)):
                continue
            score = 45 * same_title + 55 * same_source + similarity + 10 * (row["kind"] == peer["kind"])
            key = -score, peer["id"]
            if saved is None or key > tuple(saved):
                signals = [label for label, enabled in (("same_title", same_title), ("similar_title", not same_title and overlap >= .75),
                         ("same_evidence_acquisition", same_source)) if enabled]
                matches.append((key, score, peer, signals))
        matches.sort(key=lambda item: item[0])
        return {"id": row["id"], "version": row["version"], "ranked_capped": len(candidates) > MAX_RANKED,
                "records": [{**self.summary("node", peer), "rank": score, "signals": signals}
                            for _, score, peer, signals in matches[:limit]],
                "next_cursor": encode_cursor(binding, matches[limit - 1][0]) if len(matches) > limit else None}

    def combinations(self, limit):
        source, conditions = self.edge_query()
        params = {"viewer": self.store.project}
        conditions.extend(("v.status='proposed'", "v.kind IN ('complements','combines_with','conflicts_with','contradicts','refutes')"))
        candidates = self.edge_rows(source, conditions, params, order="v.updated_at DESC,e.id", limit=128)
        relationships = {}
        for relation in candidates:
            pair = tuple(sorted((relation["source"], relation["target"])))
            relationships.setdefault(pair, []).append(relation)
        suggestions = []
        for pair, relations in relationships.items():
            positive = [row for row in relations if row["kind"] in ("complements", "combines_with")]
            negative = [row for row in relations if row["kind"] in ("conflicts_with", "contradicts", "refutes")]
            for relation in positive:
                result = self.summary("edge", relation)
                if result["validation"] == "rejected":
                    continue
                result["basis"] = ["recorded_relation"]
                result["conflicts"] = [self.summary("edge", row) for row in negative[:4]]
                score = 30 + 20 * (result["validation"] == "verified") - 15 * bool(negative)
                suggestions.append((score, pair, result))

        # Discovery uses explicit scientific descriptors. Shared words alone
        # are insufficient: the pair must contribute two described functions.
        node_source, node_conditions, node_params, _ = self.node_query({})
        node_conditions.extend(("v.kind IN ('idea','learning_mechanism','mathematics','architecture','success_experience','failure_experience')",
                                "v.status<>'superseded'", "v.fields<>'{}'"))
        metadata = []
        for row in self.db.execute(f"""SELECT {NODE_SUMMARY_COLUMNS},v.fields {node_source}
            WHERE {' AND '.join(node_conditions)} ORDER BY v.importance DESC,v.updated_at DESC,v.id LIMIT 48""", node_params):
            fields = json.loads(row["fields"])
            role = next((fold(fields[name]) for name in ("function", "mechanism", "effective_design", "retained_mechanisms", "potential_value")
                         if fields.get(name)), "")
            if role:
                metadata.append((row, role, set(map(fold, json.loads(row["domains"]))), set(map(fold, json.loads(row["tags"])))))
        for (left, left_role, left_domains, left_tags), (right, right_role, right_domains, right_tags) in combinations(metadata, 2):
            pair = tuple(sorted((left["id"], right["id"])))
            overlap = sorted(left_tags & right_tags)
            shared_domains = sorted(left_domains & right_domains)
            if pair in relationships or not overlap or not shared_domains or left_role == right_role:
                continue
            left_validation, _ = self.assessment("node", left)
            right_validation, _ = self.assessment("node", right)
            if "rejected" in (left_validation, right_validation):
                continue
            points = len(overlap) + len(shared_domains) + 2 * (left_validation == "verified") + 2 * (right_validation == "verified")
            suggestions.append((min(19, points), pair, {"source": pair[0], "target": pair[1],
                               "kind": "complements", "status": "proposed", "validation": "unverified", "basis": ["declared_functions", "shared_tags_and_domains"],
                               "shared_tags": overlap, "shared_domains": shared_domains}))
        suggestions.sort(key=lambda entry: (-entry[0], entry[1], entry[2].get("id", "")))
        return [{**result, "rank": score} for score, _, result in suggestions[:limit]]

    def overview(self, data):
        keys(data, "limit", "knowledge overview")
        limit = bounded_int(data.get("limit", 10), 1, 50, "overview limit")
        source, conditions, params, _ = self.node_query({})
        where = " AND ".join(conditions)
        projects, kinds, statuses = Counter(), Counter(), Counter()
        for row in self.db.execute(f"""SELECT n.project,v.kind,({self.node_status()}) AS lifecycle,count(*) AS total
            {source} WHERE {where} GROUP BY n.project,v.kind,lifecycle""", params):
            projects[row["project"]] += row["total"]
            kinds[row["kind"]] += row["total"]
            statuses[row["lifecycle"]] += row["total"]
        categories = self.db.execute(f"""SELECT c.value,count(*) AS total {source} JOIN json_each(v.category) c
            WHERE {where} GROUP BY c.value ORDER BY total DESC,c.value LIMIT 64""", params)
        domains = self.db.execute(f"""SELECT d.value,count(*) AS total {source} JOIN json_each(v.domains) d
            WHERE {where} GROUP BY d.value ORDER BY total DESC,d.value LIMIT 24""", params)
        return {"total": sum(kinds.values()), "projects": [{"id": asset, "count": count} for asset, count in sorted(projects.items())[:64]],
                "kinds": [{"id": kind, "label": kind.replace("_", " ").title(), "categories": spec[0].split(), "fields": spec[1].split(),
                           "states": [*COMMON_STATES, *spec[2].split()], "count": kinds[kind]} for kind, spec in KINDS.items()],
                "statuses": sorted(set(COMMON_STATES) | {state for spec in KINDS.values() for state in spec[2].split()} | {"verified"}),
                "status_counts": dict(statuses), "category_counts": [{"id": row[0], "count": row[1]} for row in categories],
                "domain_counts": [{"id": row[0], "count": row[1]} for row in domains],
                "validations": ["unverified", "verified", "rejected", "unavailable"], "edge_kinds": list(EDGE_KINDS),
                "edge_states": list(EDGE_STATES), "contribution_kinds": list(CONTRIBUTIONS), "visibilities": list(VISIBILITIES),
                "categories": self.taxonomy(), "recent": self.search({"limit": limit})["records"], "suggestions": self.combinations(limit)}


def words(value):
    return set("".join(char if unicode_category(char)[0] in "LMN" else " " for char in fold(value)).split())


OPERATIONS = {name: getattr(Graph, name) for name in (
    "search", "get", "create", "revise", "state", "history", "rollback", "edge", "edges", "graph",
    "review", "contribute", "overview", "duplicates", "merge", "split",
)}


def dispatch(store, op, data):
    require(isinstance(op, str) and op in OPERATIONS, "unknown knowledge graph operation")
    require(isinstance(data, dict), "knowledge graph input must be an object")
    graph = Graph(store)
    try:
        return OPERATIONS[op](graph, data)
    finally:
        graph.close()
