"""Versioned research evidence and task work state in the existing project ledger."""

import json
import sqlite3
from hashlib import sha256

from task_protocol import (
    DIGEST, TaskError, bounded_int, clean_label, fingerprint, ident, json_text, keys, project_file, require, wall,
)

MAX_SOURCE = 4 * 1024 * 1024
CATEGORIES = ("observation", "hypothesis", "negative", "method", "result")
STRATEGIES = ("retain", "append", "refetch", "offload", "handoff", "compact")
SHARED_TASKS = (
    "CREATE TABLE IF NOT EXISTS ru_skb_tasks(task TEXT PRIMARY KEY REFERENCES tasks(id))",
    "CREATE TABLE IF NOT EXISTS ru_skb_permits(task TEXT PRIMARY KEY REFERENCES ru_skb_tasks(task))",
    """CREATE TRIGGER IF NOT EXISTS ru_skb_propagate AFTER INSERT ON tasks
       WHEN EXISTS (SELECT 1 FROM json_each(new.spec,'$.deps') d
                    JOIN ru_skb_tasks s ON s.task=json_extract(d.value,'$.task'))
       BEGIN INSERT OR IGNORE INTO ru_skb_tasks SELECT id FROM (
         WITH RECURSIVE downstream(id) AS (SELECT new.id UNION
            SELECT t.id FROM tasks t, json_each(t.spec,'$.deps') d, downstream p
            WHERE json_extract(d.value,'$.task')=p.id) SELECT id FROM downstream); END""",
    """CREATE TRIGGER IF NOT EXISTS ru_skb_admission BEFORE UPDATE OF state ON tasks
       WHEN new.state IN ('running','claimed','external','succeeded') AND new.state IS NOT old.state
         AND EXISTS (SELECT 1 FROM ru_skb_tasks WHERE task=new.id)
         AND NOT EXISTS (SELECT 1 FROM ru_skb_permits WHERE task=new.id)
       BEGIN SELECT RAISE(ABORT,'shared knowledge requires current admission checks'); END""",
    """CREATE TRIGGER IF NOT EXISTS ru_skb_attestation BEFORE INSERT ON gates
       WHEN EXISTS (SELECT 1 FROM ru_skb_tasks WHERE task=new.task)
         AND NOT EXISTS (SELECT 1 FROM ru_skb_permits WHERE task=new.task)
       BEGIN SELECT RAISE(ABORT,'shared knowledge requires current review checks'); END""",
)


def label(value, limit, name):
    require(isinstance(value, str) and bool(value) and clean_label(value, limit) == value, f"invalid {name}")
    return value


class Evidence:
    schema = (
        """CREATE TABLE ru_evidence(
            record TEXT NOT NULL, version INTEGER NOT NULL, body TEXT NOT NULL,
            current INTEGER NOT NULL CHECK(current IN (0,1)),
            PRIMARY KEY(record,version))""",
        "CREATE UNIQUE INDEX ru_one_evidence_tip ON ru_evidence(record) WHERE current=1",
        """CREATE TABLE ru_task_evidence(
            task TEXT NOT NULL REFERENCES tasks(id), record TEXT NOT NULL, version INTEGER NOT NULL,
            PRIMARY KEY(task,record), FOREIGN KEY(record,version) REFERENCES ru_evidence(record,version))""",
        "CREATE INDEX ru_evidence_consumers ON ru_task_evidence(record,version)",
        """CREATE TABLE ru_checkpoints(
            task TEXT NOT NULL REFERENCES tasks(id), revision INTEGER NOT NULL, actor TEXT NOT NULL REFERENCES ru_participants(id),
            at REAL NOT NULL, body TEXT NOT NULL, PRIMARY KEY(task,revision))""",
    )

    def __init__(self, store):
        self.store = store
        self.db = store.db

    def source(self, body):
        if "shared" in body:
            from research_knowledge import Knowledge
            card = Knowledge(self.store).resolve_pin(body["shared"])
            return json_text(card)
        file = project_file(self.store.project, body["path"])
        require(file.is_file(), "evidence source is missing")
        with file.open("rb") as stream:
            raw = stream.read(MAX_SOURCE + 1)
        require(len(raw) <= MAX_SOURCE, "evidence source exceeds 4 MiB; register a frozen excerpt")
        require(sha256(raw).hexdigest() == body["sha256"], "evidence source bytes changed")
        start, stop = body["lines"]
        lines = raw.decode("utf-8-sig").splitlines(keepends=True)
        require(0 < start <= stop <= len(lines), "evidence line range exceeds the source")
        return "".join(lines[start - 1:stop])

    def row(self, name, version):
        row = self.db.execute("SELECT body, current FROM ru_evidence WHERE record=? AND version=?", (name, version)).fetchone()
        require(row is not None and row["current"], f"evidence version is not current: {name}@{version}")
        return json.loads(row["body"])

    def resolve(self, raw, *, max_roots=32):
        require(isinstance(raw, list) and len(raw) <= max_roots, f"evidence references must contain at most {max_roots} pairs")
        resolved = {}
        visiting = set()

        def visit(ref):
            require(isinstance(ref, list) and len(ref) == 2, "evidence reference must be [id, version]")
            name, version = ident(ref[0]), bounded_int(ref[1], 1, 2**31 - 1, "evidence version")
            require(name not in visiting, "cyclic evidence closure")
            if name in resolved:
                require(resolved[name][0] == version, "two versions of one evidence record")
                return
            require(len(resolved) + len(visiting) < 32, "evidence closure exceeds 32 records")
            body = self.row(name, version)
            visiting.add(name)
            for dep in body["requires"]:
                visit(dep)
            visiting.remove(name)
            resolved[name] = (version, body)

        for ref in raw:
            visit(ref)
        return resolved

    def refs(self, raw):
        return [[name, version] for name, (version, _) in sorted(self.resolve(raw, max_roots=12).items())]

    def task_sources(self, raw, *, closed=False):
        resolved = self.resolve(raw, max_roots=32 if closed else 12)
        sources = {}
        for _, body in resolved.values():
            if "shared" in body:
                from research_knowledge import Knowledge
                Knowledge(self.store).resolve_pin(body["shared"], verify=False)
            else:
                path, digest = body["path"], body["sha256"]
                require(sources.setdefault(path, digest) == digest, "one path names two source versions")
        return [[name, version] for name, (version, _) in sorted(resolved.items())], sources

    def check(self, refs, *, verify):
        for _, body in self.resolve(refs).values():
            if verify:
                self.source(body)
            elif "shared" in body:
                from research_knowledge import Knowledge
                Knowledge(self.store).resolve_pin(body["shared"], verify=False)

    def bind(self, task, refs, *, record_todo=True):
        resolved = self.resolve(refs)
        existing = dict(self.required(task))
        require(all(name not in existing or existing[name] == version for name, (version, _) in resolved.items()),
                "task already binds a different evidence version")
        self.db.executemany("INSERT INTO ru_task_evidence VALUES(?,?,?) ON CONFLICT(task,record) DO NOTHING",
                            ((task, name, version) for name, (version, _) in resolved.items()))
        if any("shared" in body for _, body in resolved.values()):
            self.mark_shared(task)
        if record_todo and resolved.keys() - existing.keys():
            from research_project import Project
            Project(self.store).evidence_added(task, [[name, version] for name, version in existing.items()])

    def replace(self, task, refs):
        """Rebind a revised task; the caller archives its old closure in the same transaction."""
        self.db.execute("DELETE FROM ru_task_evidence WHERE task=?", (task,))
        self.bind(task, refs, record_todo=False)

    def inherit_shared(self, task, deps):
        # The compatibility trigger propagates only inserts into tasks; revisions also rewire edges.
        if self.store.shared_tasks and deps and self.db.execute(
                "SELECT 1 FROM ru_skb_tasks JOIN json_each(?) d ON task=json_extract(d.value,'$.task') LIMIT 1",
                (json_text(deps),)).fetchone() is not None:
            self.mark_shared(task)

    def mark_shared(self, task):
        if not self.store.shared_tasks:
            for statement in SHARED_TASKS:
                self.db.execute(statement)
            self.store.shared_tasks = True
        self.db.execute("""INSERT OR IGNORE INTO ru_skb_tasks WITH RECURSIVE downstream(id) AS (
            SELECT ? UNION SELECT t.id FROM tasks t, json_each(t.spec,'$.deps') d, downstream p
            WHERE json_extract(d.value,'$.task')=p.id) SELECT id FROM downstream""", (task,))

    def required(self, task):
        return [[item[0], item[1]] for item in self.db.execute("SELECT record,version FROM ru_task_evidence WHERE task=? ORDER BY record", (task,))]

    def task_error(self, task, *, verify=False):
        try:
            refs = self.required(task)
            if refs:
                self.check(refs, verify=verify)
        except TaskError as error:
            return f"project evidence changed: {error}"
        except (OSError, ValueError, sqlite3.Error):
            return "project evidence changed or is unavailable"
        return None

    def heads(self):
        return self.db.execute("SELECT record,version,body FROM ru_evidence WHERE current=1 ORDER BY rowid DESC")

    @staticmethod
    def summary(item):
        body = json.loads(item["body"])
        return {"id": item["record"], "version": item["version"], **{k: body[k] for k in ("subject", "acquisition", "unit", "category")}}

    def catalog(self, limit):
        matches = []
        for item in self.db.execute("SELECT record,version,body FROM ru_evidence WHERE current=1 ORDER BY rowid DESC LIMIT 64"):
            try:
                self.check([[item["record"], item["version"]]], verify=False)
            except (OSError, ValueError):
                continue
            matches.append(self.summary(item))
            if len(matches) == limit:
                break
        return matches

    def publish(self, raw):
        keys(raw, "id expected subject acquisition unit category path sha256 lines requires", "evidence publication")
        name = ident(raw.get("id"))
        expected = bounded_int(raw.get("expected"), 0, 2**31 - 2, "previous version")
        previous = self.db.execute("SELECT max(version) FROM ru_evidence WHERE record=?", (name,)).fetchone()[0] or 0
        require(previous == expected, "evidence version changed")
        require(raw.get("category") in CATEGORIES, "unknown evidence category")
        require(isinstance(raw.get("sha256"), str) and DIGEST.fullmatch(raw["sha256"]), "invalid source digest")
        lines = raw.get("lines")
        require(isinstance(lines, list) and len(lines) == 2, "evidence needs an inclusive line range")
        start, end = [bounded_int(i, 1, MAX_SOURCE, "line number") for i in lines]
        require(start <= end, "inverted evidence range")
        bindings = self.resolve(raw.get("requires", []))
        require(name not in bindings, "new evidence cannot require a version of itself")
        body = {"subject": label(raw.get("subject"), 120, "subject"), "acquisition": label(raw.get("acquisition"), 120, "acquisition"),
                "unit": label(raw.get("unit"), 80, "unit"), "category": raw["category"], "path": raw.get("path"),
                "sha256": raw["sha256"], "lines": [start, end], "requires": self.refs(raw.get("requires", []))}
        require(isinstance(body["path"], str), "expected a project-relative evidence path")
        self.source(body)
        if previous:
            self.retire(name, previous, "superseded")
        version = previous + 1
        self.db.execute("INSERT INTO ru_evidence VALUES(?,?,?,1)", (name, version, json_text(body)))
        self.store.event(None, "evidence_published", {"evidence": name, "version": version, "category": body["category"]})
        return {"id": name, "version": version}

    def link_shared(self, local, expected, card, pin):
        name = ident(local)
        expected = bounded_int(expected, 0, 2**31 - 2, "previous local evidence version")
        previous = self.db.execute("SELECT version,body FROM ru_evidence WHERE record=? ORDER BY version DESC LIMIT 1", (name,)).fetchone()
        require((previous["version"] if previous else 0) == expected, "local evidence version changed")
        if previous:
            old = json.loads(previous["body"]).get("shared")
            require(old and old[:2] == pin[:2] and old[2] < pin[2], "same shared item and a newer source version required")
            self.retire(name, expected, "shared revision superseded")
        version = expected + 1
        category = {"failure": "negative", "counterexample": "negative", "method": "method", "hypothesis": "hypothesis"}.get(card["kind"], "result")
        body = {"category": category, "subject": card["title"], "acquisition": f"{card['project']}:{card['id']}",
                "unit": "knowledge", "sha256": pin[3], "requires": [], "shared": pin}
        self.db.execute("INSERT INTO ru_evidence VALUES(?,?,?,1)", (name, version, json_text(body)))
        self.store.event(None, "knowledge_linked", {"evidence": name, "version": version, "item": card["id"],
                                                  "source_version": card["version"]})
        return {"id": name, "version": version, "source": [card["id"], card["version"], card["digest"]]}

    def retire(self, name, version, reason):
        updated = self.db.execute("UPDATE ru_evidence SET current=0 WHERE record=? AND version=? AND current=1", (name, version))
        if not updated.rowcount:
            return False
        consumers = [r[0] for r in self.db.execute("SELECT task FROM ru_task_evidence WHERE record=? AND version=?", (name, version))]
        for task in consumers:
            affected = self.db.execute("UPDATE tasks SET state='invalid_evidence',reason=? WHERE id=? AND state IN ('queued','succeeded')",
                                       (f"evidence retired: {name}@{version}", task))
            owner = self.db.execute("SELECT owner FROM ru_assignments WHERE task=? AND owner IS NOT NULL", (task,)).fetchone()
            if affected.rowcount or owner is not None:
                self.store.event(task, "research_result_invalidated", {"evidence": name, "version": version,
                    "owner": owner[0] if owner else None, "active_claim": owner is not None})
        event = self.store.event(None, "evidence_retired", {"evidence": name, "version": version, "reason": reason,
                                                           "affected_tasks": consumers[:64], "consumers": len(consumers)})
        from research_mail import record_notice
        record_notice(self.store, event)
        return True

    def withdraw(self, name, version, reason):
        require(self.retire(ident(name), bounded_int(version, 1, 2**31 - 1, "evidence version"), label(reason, 200, "withdrawal reason")),
                "evidence version is not current")
        return {"id": name, "version": version, "withdrawn": True}

    def packet(self, args):
        keys(args, "evidence bytes task", "evidence packet")
        budget = bounded_int(args.get("bytes"), 1, 65536, "packet headroom")
        requested = args.get("evidence", [])
        require(isinstance(requested, list) and len(requested) <= 12, "request up to 12 root records")
        refs = requested + (self.required(ident(args["task"])) if "task" in args else [])
        closure = self.resolve(refs, max_roots=44)
        require(closure, "no evidence was selected")
        from scientific_discovery import Discovery
        _, sealed_paths, sealed_digests = Discovery(self.store).sealed_inventory()
        if sealed_paths or sealed_digests:
            require(not any(Discovery.protects(body.get("path"), body.get("sha256"), sealed_paths, sealed_digests)
                            for _, body in closure.values()), "sealed evaluation materials are unavailable in evidence packets")
        records = []
        size = 2
        for name, (version, body) in closure.items():
            content = self.source(body)
            metadata = body
            if "shared" in body:
                from research_knowledge import public_pin
                public = public_pin(body["shared"])
                metadata = {key: body[key] for key in ("category", "subject", "acquisition", "unit", "requires")}
                metadata.update(shared=public, sha256=sha256(content.encode("ascii")).hexdigest())
            item = {"id": name, "version": version, **metadata, "text": content}
            size += len(json_text(item)) + 1
            require(size <= budget, "complete evidence closure exceeds packet headroom")
            records.append(item)
        return {"status": "ready", "records": records}

    def checkpoint_tip(self, task):
        return self.db.execute("SELECT * FROM ru_checkpoints WHERE task=? ORDER BY revision DESC LIMIT 1", (task,)).fetchone()

    def invalidate_checkpoint(self, task, task_revision, event, current_evidence):
        tip = self.checkpoint_tip(task)
        if tip is None:
            return
        body = json.loads(tip["body"])
        status = body.get("status")
        if status is None:
            self.db.execute("""CREATE TABLE IF NOT EXISTS ru_checkpoint_archive(
                task TEXT NOT NULL, revision INTEGER NOT NULL, actor TEXT NOT NULL REFERENCES ru_participants(id),
                at REAL NOT NULL, body TEXT NOT NULL, invalidated_by INTEGER NOT NULL REFERENCES events(seq),
                PRIMARY KEY(task,revision), FOREIGN KEY(task,revision) REFERENCES ru_checkpoints(task,revision)) WITHOUT ROWID""")
            self.db.execute("INSERT INTO ru_checkpoint_archive VALUES(?,?,?,?,?,?)",
                            (task, tip["revision"], tip["actor"], tip["at"], tip["body"], event))
            status = "checkpoint_evidence_changed" if body["evidence"] != current_evidence else "checkpoint_task_revised"
        # Older drivers read the tip directly. Preserve their CAS counter and expose only a stale receipt.
        self.db.execute("UPDATE ru_checkpoints SET body=? WHERE task=? AND revision=?", (
            json_text({"status": status, "evidence": current_evidence, "task_revision": task_revision}), task, tip["revision"]))

    def save_checkpoint(self, claim, actor, args, *, task_revision):
        keys(args, "task fence expected action focus next obligations", "context checkpoint")
        task = claim["task"]
        prior = self.checkpoint_tip(task)
        expected = bounded_int(args.get("expected"), 0, 2**31 - 2, "checkpoint revision")
        require((prior["revision"] if prior else 0) == expected, "checkpoint revision changed")
        action = args.get("action")
        require(action in STRATEGIES, "unknown context decision")
        obligations = args.get("obligations")
        require(isinstance(obligations, list) and 0 < len(obligations) <= 24, "record 1..24 scientific obligations")
        required = self.required(task)
        self.check(required, verify=True)
        body = {"action": action, "focus": label(args.get("focus"), 180, "phase focus"),
                "next": label(args.get("next"), 240, "next action"),
                "obligations": [label(item, 240, "obligation") for item in obligations], "evidence": required,
                "fence": claim["fence"], "task_revision": task_revision}
        revision = expected + 1
        self.db.execute("INSERT INTO ru_checkpoints VALUES(?,?,?,?,?)", (task, revision, actor, wall(), json_text(body)))
        self.store.event(task, "context_checkpoint", {"actor": actor, "revision": revision, "action": action, "evidence": required})
        return {"revision": revision, "digest": fingerprint(body), "effect": "checkpoint_saved"}

    def restore(self, args, actor, *, task_revision):
        keys(args, "task", "research handoff")
        task = ident(args.get("task"))
        row = self.checkpoint_tip(task)
        assignment = self.db.execute("SELECT a.owner,json_extract(t.result,'$.actor') AS finisher "
                                     "FROM ru_assignments a JOIN tasks t ON a.task=t.id WHERE a.task=?", (task,)).fetchone()
        require(row and assignment and actor in (row["actor"], assignment["owner"], assignment["finisher"]),
                "checkpoint is unavailable for this Agent")
        body = json.loads(row["body"])
        status = body.get("status")
        if status is None and body.get("task_revision", task_revision) != task_revision:
            status = "checkpoint_evidence_changed" if body["evidence"] != self.required(task) else "checkpoint_task_revised"
        if status is not None:
            return {"task": task, "revision": row["revision"], "status": status}
        self.check(body["evidence"], verify=True)
        return {"task": task, "revision": row["revision"], **body}

    def checkpoints(self, limit):
        return [dict(r) for r in self.db.execute("SELECT task,revision,at,json_extract(body,'$.action') AS action "
                                                  "FROM ru_checkpoints ORDER BY rowid DESC LIMIT ?", (limit,))]

    def search(self, args):
        keys(args, "query category", "project knowledge lookup")
        query = label(args.get("query"), 120, "search terms").casefold().split()
        category = args.get("category")
        require(category is None or category in CATEGORIES, "unknown evidence category")
        found = []
        for index, item in enumerate(self.heads()):
            if index == 512:
                break
            summary = self.summary(item)
            if category is not None and summary["category"] != category:
                continue
            haystack = " ".join(str(value).casefold() for value in summary.values())
            if all(token in haystack for token in query):
                try:
                    self.check([[summary["id"], summary["version"]]], verify=False)
                except ValueError:
                    continue
                found.append(summary)
                if len(found) == 12:
                    break
        return {"matches": found, "coverage": "12 results from up to 512 current records; open a packet to verify sources"}
