"""RU-SKB releases reviewed, audience-scoped knowledge between trusted local projects."""

from contextlib import ExitStack, closing, contextmanager
from dataclasses import dataclass
from pathlib import Path
import json
import os
import sqlite3
from uuid import uuid4

from research_evidence import Evidence, label
from task_protocol import (COLLAB_SCOPE, TaskError, bindings, bounded_int, fingerprint, gate_reason,
                           ident, json_text, keys, require, sqlite_busy, wall)
from experiment_design import identifiers

KINDS = ("finding", "theorem", "failure", "hypothesis", "mechanism", "diagnostic", "transfer", "literature",
         "open-question", "experiment", "evidence", "counterexample", "design-principle", "method", "opportunity")
COLLECTION_BINDING = "ru_skb_collection"
CATALOG_ERRORS = (OSError, ValueError, KeyError, TypeError, sqlite3.Error)
SCHEMA = (
    "CREATE TABLE collection(id TEXT NOT NULL)",
    "CREATE TABLE projects(id TEXT PRIMARY KEY, scope TEXT NOT NULL UNIQUE, path TEXT NOT NULL UNIQUE)",
    """CREATE TABLE revisions(id TEXT NOT NULL, version INTEGER NOT NULL, digest TEXT NOT NULL, owner TEXT NOT NULL REFERENCES projects(id),
       kind TEXT NOT NULL, body TEXT NOT NULL, search TEXT NOT NULL, current INTEGER NOT NULL, at REAL NOT NULL,
       PRIMARY KEY(id,version))""",
    "CREATE UNIQUE INDEX current_revision ON revisions(id) WHERE current=1",
    """CREATE TABLE audience(project TEXT NOT NULL REFERENCES projects(id), item TEXT NOT NULL, version INTEGER NOT NULL,
       PRIMARY KEY(project,item,version), FOREIGN KEY(item,version) REFERENCES revisions(id,version))""",
)


@dataclass(frozen=True, slots=True)
class _Revision:
    private_digest: str
    card: dict
    method: dict | None


def revision_id(collection, item, version):
    # Identifies a released version without committing to any undisclosed input.
    return fingerprint(["ru-skb-revision/v1", collection, item, version])


def public_pin(pin):
    collection, item, version, _ = pin
    return [collection, item, version, revision_id(collection, item, version)]


def checked_path(path):
    require(path.is_absolute() and path.resolve() == path and not path.is_junction(), "knowledge bank path is redirected")
    return path


def connection(path, *, write=False):
    db = sqlite3.connect(checked_path(path).as_uri() + ("?mode=rw" if write else "?mode=ro"),
                         uri=True, timeout=4, isolation_level=None)
    db.row_factory = sqlite3.Row
    db.execute("PRAGMA foreign_keys=ON")
    return db


@contextmanager
def source_snapshots(store, *, locked):
    with ExitStack() as stack:
        store.knowledge_sources = (stack, {}, locked)
        try:
            yield
        finally:
            store.knowledge_sources = None


@contextmanager
def locked_bank(store):
    """Order local project writes after the shared authority. Only the project transaction writes."""
    path = store.knowledge_path
    with ExitStack() as stack:
        db = None
        try:
            if path is not None and path.is_file() and store.setting(COLLAB_SCOPE) is not None:
                candidate = stack.enter_context(closing(connection(path, write=True)))
                if participant(candidate, store):
                    candidate.execute("BEGIN IMMEDIATE")
                    if catalog_member(candidate, store, store.project)[1]:
                        stack.enter_context(source_snapshots(store, locked=True))
                        db = candidate
        except CATALOG_ERRORS as error:
            if sqlite_busy(error):
                raise
        if db is None:
            # The project can still write unbound work. Bound tasks cannot obtain a permit.
            stack.close()
        yield db


def participant(db, store):
    scope = store.setting(COLLAB_SCOPE)
    member = db.execute("SELECT id,path FROM projects WHERE scope=?", (scope,)).fetchone() if scope else None
    return member if member is not None and os.path.normcase(member["path"]) == os.path.normcase(str(store.project)) else None


def collection_id(db):
    require(db.execute("PRAGMA user_version").fetchone()[0] == 1, "unsupported RU-SKB bank")
    row = db.execute("SELECT id FROM collection LIMIT 1").fetchone()
    require(row is not None, "RU-SKB bank identity is unavailable")
    return row[0]


def retained_collection(store):
    binding = store.setting(COLLECTION_BINDING)
    if binding is not None or not store.collaboration:
        return binding
    # Older ledgers can prove an enrollment with a link alone, before any task binds it.
    linked = store.db.execute("""SELECT DISTINCT json_extract(body,'$.shared[0]') FROM ru_evidence
        WHERE json_type(body,'$.shared')='array' LIMIT 2""").fetchall()
    require(len(linked) <= 1, "project evidence refers to multiple RU-SKB banks")
    return linked[0][0] if linked else None


def catalog_bound(store):
    return store is not None and (retained_collection(store) is not None or
                                  store.shared_tasks and store.db.execute("SELECT 1 FROM ru_skb_tasks LIMIT 1").fetchone() is not None)


def missing_catalog(path, store):
    return "unavailable" if path is None or catalog_bound(store) else "uninitialized"


def catalog_member(db, store, project):
    collection = collection_id(db)
    member = participant(db, store) if store is not None else None
    if member:
        binding = retained_collection(store)
        require(binding is None or binding == collection, "RU-SKB bank identity changed")
    else:
        expected = db.execute("SELECT 1 FROM projects WHERE path=? OR scope=?",
                              (str(project), store.setting(COLLAB_SCOPE) if store is not None else None)).fetchone()
        require(expected is None and not catalog_bound(store), "RU-SKB checkout binding is unavailable")
    return collection, member


def catalog_terms(query):
    return label(query, 140, "knowledge search").casefold().split()


def scope_tags(value, *, required=False):
    require(isinstance(value, list) and int(required) <= len(value) <= 12, "expected up to twelve canonical scope terms")
    tags = {ident(term) for term in value}
    require(len(tags) == len(value), "scope terms must be distinct")
    return sorted(tags)


def references(value):
    require(isinstance(value, list) and len(value) <= 12, "select up to 12 knowledge version pairs")
    for ref in value:
        require(isinstance(ref, list) and len(ref) == 2, "knowledge reference must be [id, version]")
    refs = [(ident(item), bounded_int(version, 1, 2**31 - 1, "knowledge version")) for item, version in value]
    require(len({item for item, _ in refs}) == len(refs), "select one version per knowledge item")
    return refs


def local_scope(store):
    scope = store.setting(COLLAB_SCOPE)
    require(scope is not None, "initialize the trusted project before using RU-SKB")
    return scope


class Knowledge:
    def __init__(self, store):
        self.store = store
        self.path = store.knowledge_path

    @contextmanager
    def bank(self, *, write=False):
        if self.store.knowledge_handle is not None:
            require(not write, "publish knowledge through the operator CLI")
            yield self.store.knowledge_handle
            return
        require(self.path is not None and self.path.is_file(), "RU-SKB bank is unavailable")
        with closing(connection(self.path, write=write)) as db, source_snapshots(self.store, locked=write):
            try:
                db.execute("BEGIN IMMEDIATE" if write else "BEGIN")
                collection_id(db)
            except sqlite3.DatabaseError as error:
                raise TaskError("RU-SKB bank is unavailable") from error
            try:
                yield db
                if write:
                    db.commit()
            finally:
                if db.in_transaction:
                    db.rollback()

    def source_store(self, path, scope):
        from task_protocol import Store
        if path == str(self.store.project) and self.store.db.in_transaction:
            require(local_scope(self.store) == scope, "source project identity changed")
            return self.store
        stack, sources, locked = self.store.knowledge_sources
        if path not in sources:
            source = stack.enter_context(Store(Path(path), read_only=not locked))
            source.knowledge_path = self.path
            source.network_path = self.store.network_path
            require(local_scope(source) == scope, "source project identity changed")
            # Older drivers may write a source ledger without selecting the bank.
            source.db.execute("BEGIN IMMEDIATE" if locked else "BEGIN")
            sources[path] = source
        return sources[path]

    def enroll(self, project_id, *, initialize=False):
        project_id = ident(project_id)
        scope = local_scope(self.store)
        require(self.path is not None and not self.path.is_relative_to(self.store.project),
                "launch RU-SKB from an installation outside the research project")
        path = checked_path(self.path)
        if not path.exists():
            require(not catalog_bound(self.store), "the project's bound RU-SKB bank is missing")
            require(initialize, "RU-SKB bank is missing; restore it or use --initialize only for a new bank")
            require(not any(os.path.lexists(path.with_name(path.name + suffix)) for suffix in ("-wal", "-shm", "-journal")),
                    "RU-SKB bank recovery is required while SQLite sidecars exist")
            with closing(sqlite3.connect(path, timeout=4, isolation_level=None)) as db:
                db.execute("PRAGMA journal_mode=WAL")
                db.execute("BEGIN IMMEDIATE")
                if db.execute("PRAGMA user_version").fetchone()[0] == 0:
                    for sql in SCHEMA:
                        db.execute(sql)
                    db.execute("INSERT INTO collection VALUES(?)", (uuid4().hex,))
                    db.execute("PRAGMA user_version=1")
                db.commit()
        with self.bank(write=True) as db:
            collection, member = catalog_member(db, self.store, self.store.project)
            if member is None:
                require(db.execute("SELECT 1 FROM projects WHERE id=?", (project_id,)).fetchone() is None,
                        "project name or enrollment already bound")
                db.execute("INSERT INTO projects VALUES(?,?,?)", (project_id, scope, str(self.store.project)))
            else:
                require(member["id"] == project_id, "project name or enrollment already bound")
        if self.store.setting(COLLECTION_BINDING) is None:
            with self.store.tx():
                bank = self.store.knowledge_handle
                require(bank is not None, "RU-SKB enrollment changed before recording its binding")
                current, member = catalog_member(bank, self.store, self.store.project)
                require(current == collection and member is not None and member["id"] == project_id,
                        "RU-SKB enrollment changed before recording its binding")
                self.store.set(COLLECTION_BINDING, collection)
        return {"project": project_id, "collection": collection}

    @staticmethod
    def owner(db, store):
        _, who = catalog_member(db, store, store.project)
        require(who is not None, "project is not enrolled in RU-SKB")
        return who["id"]

    def source_proof(self, store, evidence_refs, task, gate, kind, *, verify, method_episode=None, rkg=None):
        evidence = Evidence(store)
        shared, entries = {}, {}
        from scientific_discovery import Discovery
        discovery = Discovery(store)
        has_science = discovery.ready()
        inventory = discovery.sealed_inventory()
        _, paths, digests = inventory

        def bind(refs):
            for name, (version, body) in evidence.resolve(refs).items():
                require(not discovery.protects(body.get("path"), body.get("sha256"), paths, digests),
                        "sealed evaluation materials cannot be released to RU-SKB")
                prior = entries.setdefault(name, [version, fingerprint(body)])
                require(prior[0] == version, "source proof uses multiple versions of one record")
                if "shared" in body:
                    pin = body["shared"]
                    previous = shared.setdefault(pin[1], pin[2:])
                    require(previous == pin[2:], "source proof uses multiple versions of shared knowledge")
                elif verify:
                    evidence.source(body)

        bind(evidence_refs)
        result, method = None, None
        if task is not None or method_episode is not None:
            rows, gates = store.tasks(), store.gates()
            sealed = discovery.development_exclusions(rows, inventory=inventory)
            pending, seen = ([task] if task is not None else []), set()
            if method_episode is not None:
                from harness_trials import Trials
                trials = Trials(store)
                require(trials.available(), "unknown Harness development episode")
                arms = trials.arm_results(method_episode, rows, gates, verify=verify, check_evidence=False)
                require(trials.outcome(arms) == "both_reference_and_composition_accepted" and
                        arms["composition"]["operation"] != arms["reference"]["operation"],
                        "method requires a current accepted executable contrast with qualified probe dependencies")
                declaration = store.db.execute("SELECT cue,context FROM ru_harness_episodes WHERE id=?", (method_episode,)).fetchone()
                _, ids = trials.acquisitions(trials.refs(method_episode), verify=verify)
                require(ids, "method release requires registered acquisition identities")
                method = {"episode": method_episode, "cue": declaration["cue"], "context": declaration["context"],
                          "operation": arms["composition"]["operation"], "component": arms["composition"]["component"],
                          "acquisitions": sorted(fingerprint(item) for item in ids)}
                pending.extend(arm["task"] for arm in arms.values())
                result = [[key, row["spec"], fingerprint(rows[row["task"]]["result"]),
                           fingerprint(gates.get((row["task"], "acceptance")))] for key, row in sorted(arms.items())]
            while pending:
                name = pending.pop()
                if name in seen:
                    continue
                seen.add(name)
                require(name not in sealed, "sealed evaluation and its descendants cannot be released to RU-SKB")
                row = rows.get(name)
                require(row is not None and row["state"] == "succeeded", "release requires completed source work")
                bind(evidence.required(name))
                pending.extend(dep["task"] for dep in row["spec"]["deps"])
            if task is not None:
                row = rows[task]
                require(gate_reason(store.project, row, {"task": task, "require": gate}, gates, verify=verify) is None,
                        "source task has no current independent review")
                bound, error = bindings(store, row, rows, gates, verify=verify, check_evidence=False)
                require(not error and bound == row["result"]["bindings"], "source task lineage changed")
                if gate == "evidence" or (has_science and kind in ("finding", "transfer")):
                    node = store.db.execute("SELECT * FROM ru_experiments WHERE task=?", (task,)).fetchone() if has_science else None
                    if gate == "evidence" or (node is not None and node["alpha"]):
                        require(node is not None, "a failure requires a witnessed scientific rejection")
                        review = discovery.parse_review(node, json.loads(node["body"]), gates[(task, gate)], row["result"])
                        if gate == "evidence":
                            require(review["state"] == "rejected", "a failure requires a witnessed scientific rejection")
                        else:
                            require(review["state"] == "paired_reviewed" and review["statistics"]["first_crossing"] is not None,
                                    "a finding or transfer requires a crossed preregistered paired test")
                result = [row["digest"], fingerprint(row["result"]), fingerprint(gates[(task, gate)])]
                if rkg is not None:
                    from research_assets import reviewed_release_proof

                    result.append(reviewed_release_proof(store, rkg, task, gates[(task, gate)]["revision"]))
        require(entries or result, "release requires versioned project evidence or an independently reviewed task")
        return fingerprint([entries, result]), shared, method

    def _current(self, db, audience, collection, item, version, *, verify, found):
        if item in found:
            release = found[item]
            require(release is not None and release.card["version"] == version, "cyclic or conflicting knowledge dependencies")
            return release
        require(len(found) < 24, "knowledge dependency closure exceeds 24 items")
        found[item] = None
        row = db.execute("""SELECT r.* FROM revisions r JOIN audience a ON a.item=r.id AND a.version=r.version
                            WHERE r.id=? AND r.version=? AND r.current=1 AND a.project=?""", (item, version, audience)).fetchone()
        require(row is not None, "shared knowledge version is unavailable or withdrawn")
        body = json.loads(row["body"])
        require(audience in body["audience"], "shared knowledge version is unavailable or withdrawn")
        require(fingerprint([row["id"], row["version"], row["owner"], row["kind"], body]) == row["digest"], "shared knowledge digest changed")
        requires = []
        for dependency, revision, digest in body["requires"]:
            release = self._current(db, audience, collection, dependency, revision, verify=verify, found=found)
            require(release.private_digest == digest, "shared knowledge dependency identity changed")
            requires.append([dependency, revision, release.card["digest"]])
        pin = body["source"]
        owner = db.execute("SELECT scope,path FROM projects WHERE id=?", (row["owner"],)).fetchone()
        try:
            source = self.source_store(owner["path"], owner["scope"])
            proof, _, method = self.source_proof(source, pin["evidence"], pin["task"], pin["gate"], row["kind"],
                                                  verify=verify, method_episode=pin["episode"], rkg=pin.get("rkg"))
            require(proof == pin["digest"] and method == body["method"], "source proof changed or was revoked")
        except (OSError, ValueError, sqlite3.Error, KeyError, TypeError) as error:
            if owner["path"] != str(self.store.project):
                raise TaskError("shared knowledge source is no longer valid") from None
            if isinstance(error, TaskError):
                raise
            raise TaskError("source project or proof is unavailable") from None
        card = {"id": item, "version": version, "digest": revision_id(collection, item, version), "kind": row["kind"],
                "project": row["owner"], "collection": collection, "requires": requires,
                "review": "accepted-contrast" if method else pin["gate"] if pin["task"] else "source-evidence",
                **{key: body["card"][key] for key in ("title", "statement", "conditions", "falsifier", "citation") if key in body["card"]}}
        card["method"] = {key: method[key] for key in ("cue", "context", "component")} if method is not None else None
        if "application" in body:
            card["application"] = body["application"]
        if "rkg" in pin:
            card["provenance"] = "reviewed_rkg"
        release = _Revision(row["digest"], card, method)
        found[item] = release
        return release

    def publish(self, raw):
        keys(raw, "id expected kind title statement conditions falsifier citation evidence task episode audience requires application rkg",
             "knowledge release")
        name, kind = ident(raw.get("id")), raw.get("kind")
        require(kind in KINDS, "unknown knowledge kind")
        expected = bounded_int(raw.get("expected"), 0, 2**31 - 2, "expected knowledge version")
        card = {field: label(raw.get(field), limit, field) for field, limit in
                (("title", 120), ("statement", 1200), ("conditions", 520), ("falsifier", 520))}
        if "citation" in raw:
            card["citation"] = label(raw["citation"], 420, "released source locator")
        application = raw.get("application")
        if "application" in raw:
            keys(application, "topics requires excludes design", "knowledge applicability")
            proposal = application.get("design")
            application = {"topics": scope_tags(application.get("topics"), required=True),
                           "requires": scope_tags(application.get("requires", [])),
                           "excludes": scope_tags(application.get("excludes", []))}
            if proposal is not None:
                require(kind in ("experiment", "diagnostic", "counterexample", "failure"), "only a probe or counterexample can publish a design")
                keys(proposal, "intervention controls outcomes predictions", "shared experiment design")
                predictions = proposal.get("predictions")
                outcomes = identifiers(proposal.get("outcomes"))
                require(2 <= len(outcomes) <= 16 and all(ident(outcome) == outcome for outcome in outcomes), "invalid shared outcomes")
                require(isinstance(predictions, dict) and 2 <= len(predictions) <= 12 and
                        all(ident(key) == key and identifiers(values) <= outcomes for key, values in predictions.items()),
                        "invalid shared hypothesis predictions")
                controls = proposal.get("controls")
                keys(controls, "positive negative", "shared design controls")
                application["design"] = {"intervention": label(proposal.get("intervention"), 520, "shared intervention"),
                                         "controls": {key: label(controls.get(key), 420, f"{key} control") for key in ("positive", "negative")},
                                         "outcomes": sorted(outcomes), "predictions": predictions}
            require(set(application["requires"]).isdisjoint(application["excludes"]), "conflicting applicability conditions")
        targets = raw.get("audience")
        require(isinstance(targets, list) and 0 < len(targets) <= 32, "authorize 1..32 enrolled receiving projects")
        targets = set(map(ident, targets))
        refs = raw.get("evidence", [])
        task = ident(raw["task"]) if "task" in raw else None
        episode = ident(raw["episode"]) if "episode" in raw else None
        require((kind != "method" or episode is not None) and (kind not in ("finding", "failure", "transfer") or task is not None),
                "this knowledge kind requires an independently reviewed source task or method episode")
        require(episode is None or kind == "method" and task is None, "publish a method episode separately from a task finding")
        gate = "evidence" if kind == "failure" else "acceptance"
        rkg = raw.get("rkg")
        if "rkg" in raw:
            require(isinstance(rkg, dict) and task is not None and gate == "acceptance",
                    "an RKG release pin requires an independently accepted source task")
        with self.bank(write=True) as db:
            owner = self.owner(db, self.store)
            collection = db.execute("SELECT id FROM collection").fetchone()[0]
            targets.add(owner)
            require(all(db.execute("SELECT 1 FROM projects WHERE id=?", (p,)).fetchone() for p in targets), "unknown project in knowledge audience")
            last = db.execute("SELECT owner,version,digest FROM revisions WHERE id=? ORDER BY version DESC LIMIT 1", (name,)).fetchone()
            require((last is None and expected == 0) or (last and last["owner"] == owner and last["version"] == expected),
                    "knowledge version or publication authority changed")
            source = self.source_store(str(self.store.project), local_scope(self.store))
            proof, inherited, method = self.source_proof(source, refs, task, gate, kind, verify=True, method_episode=episode, rkg=rkg)
            needs = []
            dependencies = {}
            for item, revision in references(raw.get("requires", [])):
                require(item != name, "a knowledge revision cannot require itself")
                for target in sorted(targets):
                    found = dependencies.setdefault(target, {})
                    dependency = self._current(db, target, collection, item, revision, verify=True, found=found)
                    require(name not in found, "a revised item cannot depend on its own earlier version")
                    require(len(found) < 24, "knowledge dependency closure exceeds 24 items")
                needs.append([item, revision, dependency.private_digest])
            require(all([item, *identity] in needs for item, identity in inherited.items()),
                    "release must declare every inherited shared revision and preserve its audience")
            body = {"card": card, "requires": sorted(needs), "method": method, "audience": sorted(targets),
                    "prior": last["digest"] if last else None,
                    "source": {"task": task, "gate": gate, "episode": episode, "evidence": refs, "digest": proof}}
            if rkg is not None:
                body["source"]["rkg"] = rkg
            if application is not None:
                body["application"] = application
            version = expected + 1
            digest = fingerprint([name, version, owner, kind, body])
            db.execute("UPDATE revisions SET current=0 WHERE id=? AND current=1", (name,))
            db.execute("INSERT INTO revisions VALUES(?,?,?,?,?,?,?,1,?)", (name, version, digest, owner, kind, json_text(body),
                       " ".join((name, kind, card["title"], card["conditions"])).casefold(), wall()))
            db.executemany("INSERT INTO audience VALUES(?,?,?)", ((target, name, version) for target in sorted(targets)))
            return {"id": name, "version": version, "digest": revision_id(collection, name, version), "audience": sorted(targets)}

    def withdraw(self, item, version, reason):
        item, reason = ident(item), label(reason, 420, "withdrawal reason")
        version = bounded_int(version, 1, 2**31 - 2, "knowledge version to withdraw")
        with self.bank(write=True) as db:
            owner = self.owner(db, self.store)
            head = db.execute("SELECT digest FROM revisions WHERE id=? AND version=? AND owner=? AND current=1",
                              (item, version, owner)).fetchone()
            require(head is not None, "knowledge version is unavailable or publication authority changed")
            db.execute("UPDATE revisions SET current=0 WHERE id=? AND version=?", (item, version))
            tombstone = {"reason": reason, "prior": head["digest"]}
            version += 1
            digest = fingerprint([item, version, owner, "withdrawn", tombstone])
            db.execute("INSERT INTO revisions VALUES(?,?,?,?,?,?,?,0,?)",
                       (item, version, digest, owner, "withdrawn", json_text(tombstone), "", wall()))
            return {"id": item, "version": version, "withdrawn": True}

    def _query_catalog(self, gather=None):
        status = "unavailable"
        try:
            if self.path is None or not checked_path(self.path).exists():
                status = missing_catalog(self.path, self.store)
            else:
                with self.bank() as db:
                    db.execute("SELECT a.item,r.version FROM audience a JOIN revisions r ON r.id=a.item LIMIT 0")
                    collection, member = catalog_member(db, self.store, self.store.project)
                    if member:
                        return "catalog", gather(db, member["id"], collection) if gather is not None else None
                    status = "unenrolled"
        except CATALOG_ERRORS:
            status = "unavailable"
        return status, None

    def search(self, raw):
        keys(raw, "query kind", "shared knowledge search")
        terms = catalog_terms(raw.get("query"))
        kind = raw.get("kind")
        require(kind is None or kind in KINDS, "unknown knowledge kind")

        def matches(db, audience, collection):
            predicates = " AND instr(r.search,?)>0" * len(terms)
            rows = db.execute(f"""SELECT r.id,r.version FROM audience a JOIN revisions r ON r.id=a.item AND r.version=a.version
                               WHERE a.project=? AND r.current=1 AND (? IS NULL OR r.kind=?){predicates}
                               ORDER BY r.at DESC LIMIT 64""", (audience, kind, kind, *terms))
            matches = []
            for row in rows:
                try:
                    card = self._current(db, audience, collection, *row, verify=False, found={}).card
                except (OSError, ValueError, sqlite3.Error):
                    continue
                matches.append({key: card[key] for key in ("id", "version", "digest", "title", "kind", "project", "collection",
                                                          "review", "provenance") if key in card})
                if len(matches) == 8:
                    break
            return matches

        status, found = self._query_catalog(matches)
        return {"status": status, "matches": found or []}

    def discover(self, scope):
        if scope is None:
            status, _ = self._query_catalog()
            return {"status": status, "matches": []}

        def matches(db, audience, collection):
            rows = db.execute("""SELECT r.id,r.version,r.kind,json_extract(r.body,'$.application') AS application
                FROM audience a JOIN revisions r ON r.id=a.item AND r.version=a.version
                WHERE a.project=? AND r.current=1 AND EXISTS (SELECT 1 FROM json_each(r.body,'$.application.topics')
                    WHERE value IN (SELECT value FROM json_each(?))) ORDER BY r.at DESC LIMIT 64""",
                (audience, json_text(scope["topics"])))
            topics, facts = set(scope["topics"]), set(scope["facts"])
            ranked = []
            for row in rows:
                application = json.loads(row["application"])
                overlap = topics.intersection(application["topics"])
                missing = sorted(set(application["requires"]) - facts)
                conflicts = sorted(facts.intersection(application["excludes"]))
                negative = row["kind"] in ("counterexample", "failure")
                rank = (bool(conflicts), bool(missing), not negative, -len(overlap), row["id"])
                ranked.append((rank, row["id"], row["version"], missing, conflicts))
            matches = []
            for _, name, version, missing, conflicts in sorted(ranked):
                try:
                    card = self._current(db, audience, collection, name, version, verify=True, found={}).card
                except (OSError, ValueError, sqlite3.Error):
                    continue
                public = ("id", "version", "digest", "kind", "title", "project", "collection", "conditions", "falsifier", "review", "provenance")
                matches.append({**{key: card[key] for key in public if key in card}, "unconfirmed": missing, "excluded_by": conflicts,
                                "has_design": "design" in card["application"]})
                if len(matches) == 8:
                    break
            return matches

        status, found = self._query_catalog(matches)
        return {"status": status, "matches": found or []}

    def open(self, raw):
        keys(raw, "id version", "knowledge selection")
        with self.bank() as db:
            item = ident(raw.get("id"))
            version = bounded_int(raw.get("version"), 1, 2**31 - 1, "knowledge version")
            release, found = self._select(db, item, version)
            return self._display(release, found)

    def _select(self, db, item, version, *, verify=True, pin=None):
        collection, member = catalog_member(db, self.store, self.store.project)
        require(member is not None, "project is not enrolled in RU-SKB")
        audience = member["id"]
        found = {}
        if pin is not None:
            require(pin[0] == collection, "shared knowledge identity changed")
        release = self._current(db, audience, collection, item, version, verify=verify, found=found)
        if pin is not None:
            require(pin[3] == release.private_digest, "shared knowledge identity changed")
        return release, found

    @staticmethod
    def _display(release, found):
        if len(found) == 1:
            return release.card
        return {**release.card, "dependencies": [entry.card for entry in found.values() if entry is not release]}

    def resolve_pin(self, pin, *, verify=True):
        with self.bank() as db:
            release, found = self._select(db, pin[1], pin[2], verify=verify, pin=pin)
            return self._display(release, found) if verify else release.card

    def match_method(self, pin, *, cue, context, identities, operation):
        with self.bank() as db:
            release, _ = self._select(db, pin[1], pin[2], pin=pin)
            method = release.method
            require(method and method["cue"] == cue and method["context"] == context,
                    "shared method requires matching applicability conditions")
            require(identities and {fingerprint(item) for item in identities}.isdisjoint(method["acquisitions"]),
                    "shared method requires an independent acquisition")
            require(operation == method["operation"], "the next operation must be approved and match the earlier executable and implementation files")
            return {"episode": method["episode"], "component": method["component"]}

    def link(self, raw):
        keys(raw, "id version local expected", "project knowledge link")
        name = ident(raw.get("id"))
        version = bounded_int(raw.get("version"), 1, 2**31 - 1, "knowledge version")
        with self.bank() as db:
            release, _ = self._select(db, name, version)
            pin = [release.card["collection"], name, version, release.private_digest]
            return Evidence(self.store).link_shared(raw.get("local"), raw.get("expected"), release.card, pin)

    def bind_task(self, raw):
        keys(raw, "task evidence", "shared task evidence")
        name = ident(raw.get("task"))
        row = self.store.db.execute("SELECT state,approved FROM tasks WHERE id=?", (name,)).fetchone()
        require(row and row["state"] == "queued" and not row["approved"], "bind shared evidence before approving a queued task")
        evidence = Evidence(self.store)
        refs = evidence.refs(raw.get("evidence"))
        require(any("shared" in body for _, body in evidence.resolve(refs).values()), "select linked RU-SKB evidence")
        require(not evidence.required(name), "task evidence is already frozen")
        evidence.check(refs, verify=True)
        evidence.bind(name, refs)
        self.store.event(name, "knowledge_bound", {"evidence": refs})
        return {"task": name, "evidence": refs}

    def snapshot(self):
        def summary(db, audience, _):
            offered = db.execute("""SELECT count(*) FROM audience a JOIN revisions r ON a.item=r.id AND a.version=r.version
                                     WHERE a.project=? AND r.current=1""", (audience,)).fetchone()[0]
            return {"project": audience, "offered": offered}

        return self._query_catalog(summary)[1]
