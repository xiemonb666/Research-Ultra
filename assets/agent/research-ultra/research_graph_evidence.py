"""Evidence references with separate checks for bytes, provenance, and review."""

from contextlib import ExitStack
from dataclasses import dataclass
from hashlib import sha256
import json
import os
import re
import sqlite3
import stat
from urllib.parse import unquote, urlsplit, urlunsplit
from uuid import uuid4

from research_evidence import Evidence, MAX_SOURCE
from research_project import Project
from run import verify_receipt
from scientific_discovery import Discovery
from task_protocol import (
    ATTESTATIONS, DIGEST, SECRET, STATE_DIR, Store, TaskError, artifact_inventory, bindings, bounded_int,
    fingerprint, gate_reason, ident, input_error, json_text, keys, project_file, relative, require,
)

SCHEMA = (
    """CREATE TABLE rkg_evidence_records(
        id TEXT PRIMARY KEY, project TEXT NOT NULL, author TEXT NOT NULL, anchor TEXT NOT NULL,
        version INTEGER NOT NULL) WITHOUT ROWID""",
    """CREATE TABLE rkg_evidence_revisions(
        id TEXT NOT NULL REFERENCES rkg_evidence_records(id), version INTEGER NOT NULL,
        source TEXT NOT NULL, audience TEXT NOT NULL, signature TEXT NOT NULL, guard TEXT NOT NULL,
        share_excerpt INTEGER NOT NULL CHECK(share_excerpt IN (0,1)),
        PRIMARY KEY(id,version)) WITHOUT ROWID""",
    """CREATE TABLE rkg_evidence_identities(
        project TEXT NOT NULL, signature TEXT NOT NULL, id TEXT NOT NULL REFERENCES rkg_evidence_records(id),
        PRIMARY KEY(project,signature)) WITHOUT ROWID""",
)
WRITES = {"append"}
MAX_VERSION = 2**31 - 1
MAX_EXCERPT = 64 * 1024
MAX_LINES = 128
MAX_MANIFEST = 64 * 1024
MAX_RECEIPT = 64 * 1024 * 1024
KINDS = {
    "receipt": ("path", "sealed_receipt"), "local": ("path sha256 lines", "local_digest"),
    "task": ("id version", "task_ledger"), "evidence": ("id version", "evidence_ledger"),
    "review": ("id version review gate", "task_ledger"), "external": ("url", "external_locator"),
}
SOURCE_ERRORS = (OSError, ValueError, KeyError, TypeError, AttributeError, RuntimeError, sqlite3.Error)
SECRET_SEGMENT = re.compile(r"(?:^|[/_.;:=-])(?:api[-_]?key|access[-_]?token|token|secret|password|credential)(?:$|[/_.;:=-])", re.I)
COMMIT_ID = re.compile(r"(?:[a-f0-9]{40}|[a-f0-9]{64})\Z")


class Unavailable(TaskError):
    """An unknown, inaccessible, or protected reference."""


def unavailable_if(condition):
    if condition:
        raise Unavailable("evidence unavailable")


def digest(value):
    require(isinstance(value, str) and DIGEST.fullmatch(value), "invalid SHA-256")
    return value


def locator(value):
    error = "use a public HTTP(S) locator without credentials, query or fragment"
    require(isinstance(value, str) and 0 < len(value) <= 2048 and value.isascii()
            and all(33 <= ord(c) <= 126 for c in value) and not any(c in value for c in "\\?#"), error)
    try:
        parts = urlsplit(value)
        port = parts.port
        path = unquote(parts.path, errors="strict")
    except ValueError:
        raise TaskError(error) from None
    require(parts.scheme in ("http", "https") and parts.hostname and "@" not in parts.netloc
            and re.fullmatch(r"[a-z0-9.:-]+", parts.hostname) and all(c.isprintable() for c in path)
            and not any(c in path for c in "%\\?#") and not SECRET_SEGMENT.search(path), error)
    require(not any(secret in (parts.netloc + path) or secret in value for name, secret in os.environ.items()
                    if SECRET.search(name) and len(secret) >= 6), error)
    host = f"[{parts.hostname}]" if ":" in parts.hostname else parts.hostname
    if port is not None and (parts.scheme, port) not in (("http", 80), ("https", 443)):
        host += f":{port}"
    return urlunsplit((parts.scheme, host, parts.path or "/", "", ""))


def checked_source(store, raw):
    kind = raw.get("kind") if isinstance(raw, dict) else None
    require(isinstance(kind, str) and kind in KINDS, "unknown evidence source kind")
    keys(raw, f"kind project {KINDS[kind][0]}", "evidence source")
    project = store.project
    if "project" in raw:
        name = ident(raw["project"])
        try:
            project = store.project_id(name)
        except TaskError:
            raise Unavailable("evidence unavailable") from None
    unavailable_if(kind in ("local", "receipt", "external") and project != store.project)
    source = {"kind": kind, "project": project}
    if kind in ("receipt", "local"):
        source["path"] = relative(raw.get("path"))
    if kind == "local":
        source["sha256"] = digest(raw.get("sha256"))
        if "lines" in raw:
            lines = raw["lines"]
            require(isinstance(lines, list) and len(lines) == 2, "expected an inclusive line range")
            start, stop = [bounded_int(n, 1, MAX_SOURCE, "source line") for n in lines]
            require(start <= stop < start + MAX_LINES, "evidence range must contain 1..128 lines")
            source["lines"] = [start, stop]
    if kind in ("task", "evidence", "review"):
        source.update(id=ident(raw.get("id")), version=bounded_int(raw.get("version"), 1, MAX_VERSION, "source version"))
    if kind == "review":
        gate = raw.get("gate", "acceptance")
        require(gate in ("acceptance", "evidence"), "use an independent acceptance or evidence gate")
        source.update(gate=gate, review=bounded_int(raw.get("review"), 1, 2**53 - 1, "review revision"))
    if kind == "external":
        source["url"] = locator(raw.get("url"))
    return source


def regular(root, name):
    path = project_file(root, name)
    info = path.stat(follow_symlinks=False)
    require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1, "evidence must be a regular, unlinked file")
    return path, info


def file_stamp(info):
    # Windows path and descriptor stats use different creation/change time fields.
    return (info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_nlink,
            None if os.name == "nt" else info.st_ctime_ns)


def read_bytes(root, name, limit):
    path, before = regular(root, name)
    require(before.st_size <= limit, "evidence exceeds the byte bound")
    flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
    with os.fdopen(os.open(path, flags), "rb") as file:
        require(file_stamp(before) == file_stamp(os.fstat(file.fileno())), "source changed during opening")
        raw = file.read(limit + 1)
        require(len(raw) == before.st_size and file_stamp(before) == file_stamp(os.fstat(file.fileno())),
                "source changed during reading")
    require(file_stamp(regular(root, name)[1]) == file_stamp(before), "source changed during reading")
    return raw


def excerpt(raw, lines):
    if lines is None:
        return None
    start, stop = lines
    text = raw.decode("utf-8-sig").splitlines(keepends=True)
    require(stop <= len(text), "source line range is outside the file")
    selected = "".join(text[start - 1:stop])
    require(len(selected.encode("utf-8")) <= MAX_EXCERPT, "source excerpt exceeds 64 KiB")
    return selected


def allowed(store, viewer, project, scope="knowledge"):
    return store.allowed(project, scope) if viewer == store.project else store.network.allowed(viewer, project, scope)


@dataclass(slots=True)
class Proof:
    signature: str
    anchor: str
    guard: dict
    review: str = "unreviewed"
    excerpt: str | None = None
    acquisitions: frozenset = frozenset()
    inputs: frozenset = frozenset()
    seed: int | None = None
    contributor: str | None = None


class SourceProject:
    def __init__(self, store, project, stack):
        self.project = project
        self.network = store.network
        self.root = store.project_path(project)
        self.ledger = None
        self.inventory = (set(), set(), set())
        self.excluded = None
        self.rows = None
        self.checked = set()
        self.checked_tasks = set()
        self.inputs = set()
        base = self.root / STATE_DIR
        unavailable_if(base.is_symlink() or base.is_junction())
        state = base / "state.sqlite"
        unavailable_if(state.is_symlink() or state.is_junction())
        if state.exists():
            self.ledger = stack.enter_context(Store(self.root, read_only=True))
            self.ledger.network_path = store.network.path
            if store.network.knowledge is not None:
                self.ledger.knowledge_path = store.network.knowledge
            self.ledger.db.execute("BEGIN")
            self.discovery = Discovery(self.ledger)
            self.inventory = self.discovery.sealed_inventory()

    def protect(self, name, sha=None):
        _, paths, digests = self.inventory
        # Older ledger events can omit the digest.
        unavailable_if(Discovery.protects(name, sha, paths, digests if sha is not None else ()))
        self.checked.add((name, sha))

    def task(self, name):
        unavailable_if(self.ledger is None)
        if self.rows is None:
            self.rows = self.ledger.tasks()
            self.excluded = self.discovery.development_exclusions(self.rows, inventory=self.inventory)
        unavailable_if(name in self.excluded)
        self.checked_tasks.add(name)
        return self.rows.get(name)

    def snapshot(self):
        return {"paths": sorted(self.checked, key=lambda item: (item[0] or "", item[1] or "")),
                "tasks": sorted(self.checked_tasks)}

    def restore_guard(self, guard):
        for path, sha in guard["paths"]:
            self.protect(path, sha)
        for name in guard["tasks"]:
            self.task(name)

    def evidence(self, refs):
        evidence = Evidence(self.ledger)
        closure = evidence.resolve(refs)
        for _, body in closure.values():
            self.protect(body.get("path"), body.get("sha256"))
            if body.get("sha256") is not None:
                self.inputs.add(body["sha256"])
        for _, body in closure.values():
            if "shared" in body:
                evidence.source(body)
            else:
                data = read_bytes(self.root, body["path"], MAX_SOURCE)
                require(sha256(data).hexdigest() == body["sha256"], "evidence bytes changed")
                # Ledger ranges predate the graph's excerpt size cap.
                require(0 < body["lines"][0] <= body["lines"][1] <= len(data.decode("utf-8-sig").splitlines()),
                        "ledger evidence range changed")
        return closure

    def receipt(self, name):
        self.protect(name)
        folder = project_file(self.root, name)
        require(folder.is_dir(), "receipt directory unavailable")
        manifests = [read_bytes(folder, filename, MAX_MANIFEST) for filename in ("spec.json", "result.json")]
        spec, result = (json.loads(raw) for raw in manifests)
        require(isinstance(spec, dict) and isinstance(result, dict) and isinstance(spec.get("input_sha256"), dict),
                "invalid receipt manifests")
        hashes = [sha256(raw).hexdigest() for raw in manifests]
        for filename, sha in zip(("spec.json", "result.json"), hashes, strict=True):
            self.protect(f"{name}/{filename}", sha)
        for filename, sha in spec["input_sha256"].items():
            self.protect(relative(filename), digest(sha))
            self.inputs.add(sha)
        require(isinstance(result["artifacts"], dict) and len(result["artifacts"]) <= 64,
                "receipt artifact inventory exceeds the bound")
        files = {}
        for path, meta in result["artifacts"].items():
            path, sha = relative(path), digest(meta["sha256"])
            self.protect(path, sha)
            files[f"artifacts/{path}"] = sha
        files.update({f"{stream}.log": digest(result[f"{stream}_sha256"]) for stream in ("stdout", "stderr")})
        total, stamps = 0, {}
        for filename, sha in files.items():
            self.protect(f"{name}/{filename}", sha)
            info = regular(folder, filename)[1]
            total += info.st_size
            stamps[filename] = file_stamp(info)
        require(total <= MAX_RECEIPT, "receipt exceeds the archive byte bound")
        verdict = verify_receipt(folder)
        require(verdict["integrity_verified"] is True, "receipt is not a verified sealed execution")
        for filename, original in zip(("spec.json", "result.json"), manifests, strict=True):
            require(read_bytes(folder, filename, MAX_MANIFEST) == original, "receipt changed during verification")
        require(all(file_stamp(regular(folder, filename)[1]) == stamp for filename, stamp in stamps.items()),
                "receipt changed during verification")
        seal = fingerprint(hashes)
        workspace, started = spec.get("workspace"), spec.get("started_at_unix_ns")
        acquisition = {seal}
        origin = (isinstance(workspace, str) and type(started) is int and started > 0 and
                  isinstance(spec["head"], str) and COMMIT_ID.fullmatch(spec["head"]) and
                  type(spec["seed"]) is int and 0 <= spec["seed"] < 2**32)
        owned = bool(origin and (os.path.normcase(workspace) == os.path.normcase(str(self.root)) or
                                 self.network.historical_checkout(self.project, workspace)))
        if origin:
            acquisition.add(fingerprint(["execution", spec["id"], spec["head"], spec["seed"], started]))
        return seal, acquisition, spec["seed"] if owned else None

    def execution(self, name, version):
        row = self.task(name)
        unavailable_if(row is None)
        require(Project(self.ledger).revision(name) == version, "task revision changed")
        require(row["state"] == "succeeded", "task execution is not current")
        result = row["result"]
        require(result.get("task_revision", 1) == version, "execution revision changed")
        gates = self.ledger.gates()
        checked, origins, pending = set(), set(), [name]
        seed = None
        while pending:
            task = pending.pop()
            if task in checked:
                continue
            checked.add(task)
            item = self.task(task)
            spec, actual = item["spec"], item["result"] or {}
            for path, sha in spec["inputs"].items():
                self.protect(path, sha)
                self.inputs.add(sha)
            for path in spec["artifacts"]:
                self.protect(path, actual.get("artifacts", {}).get(path))
            for kind in ATTESTATIONS:
                if (mark := gates.get((task, kind))) is not None:
                    self.protect(mark["path"], mark["sha256"])
            if self.ledger.collaboration:
                self.evidence(Evidence(self.ledger).required(task))
            if spec["receipt"] is not None:
                seal, acquisition, owned_seed = self.receipt(spec["receipt"])
                require(seal == actual.get("receipt"), "execution receipt changed")
                origins.update(acquisition)
                if task == name:
                    seed = owned_seed
            pending.extend(dep["task"] for dep in spec["deps"])
        current, error = bindings(self.ledger, row, self.rows, gates, verify=True, check_evidence=False, authorize=False)
        require(not error and current == result["bindings"] and not input_error(self.root, row["spec"])
                and artifact_inventory(self.root, row["spec"]) == result["artifacts"], "execution evidence changed")
        if "deliverable_sha256" in result:
            assignment = Project(self.ledger).assignment(name)
            require(assignment is not None and fingerprint(assignment["result"]) == result["deliverable_sha256"],
                    "task deliverable changed")
        return row, gates, origins, seed

    def review(self, row, gates, source):
        name, kind = row["id"], source["gate"]
        mark = gates.get((name, kind))
        require(mark is not None and mark.get("revision") == source["review"]
                and gate_reason(self.root, row, {"task": name, "require": kind}, gates) is None,
                "independent review is superseded or revoked")
        event = self.ledger.db.execute("SELECT data FROM events WHERE seq=? AND task=? AND name='gate_attested'",
                                       (source["review"], name)).fetchone()
        require(event is not None and json.loads(event[0]) == {"kind": kind, "sha256": mark["sha256"]},
                "independent review origin unavailable")
        require(sha256(read_bytes(self.root, mark["path"], MAX_SOURCE)).hexdigest() == mark["sha256"], "review bytes changed")
        node = self.ledger.db.execute("SELECT * FROM ru_experiments WHERE task=?", (name,)).fetchone() if self.discovery.ready() else None
        if node is not None:
            body = json.loads(node["body"])
            require(body["task_digest"] == row["digest"] and mark.get("science_protocol") == node["digest"],
                    "review does not match the current protocol")
            self.evidence(body["evidence"])
            review = self.discovery.parse_review(node, body, mark, row["result"])
            require(review["state"] in (("accepted", "paired_reviewed") if kind == "acceptance" else ("rejected",)),
                    "review conflicts with its gate")
        else:
            require(kind == "acceptance" and not mark.get("science_protocol"), "a rejection needs a scientific review")
        return ("accepted" if kind == "acceptance" else "rejected"), fingerprint(mark)

    def contributor(self, result):
        if not self.ledger.collaboration or not result.get("actor"):
            return None
        actor = self.ledger.db.execute("SELECT session FROM ru_participants WHERE id=?", (result["actor"],)).fetchone()
        return fingerprint([self.project, actor[0]])[:32] if actor is not None else None


def resolve(store, source, *, prior=None, preview=False):
    kind, project = source["kind"], source["project"]
    anchor = [kind, project]
    if kind == "external":
        key = fingerprint([*anchor, locator(source["url"])])
        return Proof(key, key, {"paths": [], "tasks": []})
    with ExitStack() as stack:
        context = SourceProject(store, project, stack)
        if prior is not None:
            context.restore_guard(prior)
        if kind == "receipt":
            seal, acquisitions, _ = context.receipt(source["path"])
            key = fingerprint([kind, seal])
            return Proof(key, key, context.snapshot(), acquisitions=frozenset(acquisitions))
        if kind == "local":
            name, sha = source["path"], source["sha256"]
            context.protect(name, sha)
            raw = read_bytes(context.root, name, MAX_SOURCE)
            actual = sha256(raw).hexdigest()
            context.protect(name, actual)
            require(actual == sha, "local bytes changed")
            selected = excerpt(raw, source.get("lines"))
            anchor.append(name)
            return Proof(fingerprint([*anchor, sha, source.get("lines")]), fingerprint(anchor), context.snapshot(), excerpt=selected)
        unavailable_if(context.ledger is None)
        name, version = source["id"], source["version"]
        anchor.append(name)
        edition = [version]
        review, origins, seed, contributor = "unreviewed", set(), None, None
        observed = None
        if kind == "evidence":
            unavailable_if(not context.ledger.collaboration)
            closure = context.evidence([[name, version]])
            edition.append(closure)
        else:
            row, gates, origins, seed = context.execution(name, version)
            edition.extend((row["digest"], fingerprint(row["result"])))
            contributor = context.contributor(row["result"])
            if preview and kind == "task" and store.project == project:
                artifacts = row["result"]["artifacts"]
                if len(artifacts) == 1:
                    path, expected = next(iter(artifacts.items()))
                    if path.lower().endswith((".txt", ".md", ".csv", ".json")):
                        try:
                            raw = read_bytes(context.root, path, 16 * 1024)
                            if sha256(raw).hexdigest() == expected:
                                content = raw.decode("utf-8-sig")
                                if all(char.isprintable() or char in "\t\r\n" for char in content):
                                    observed = content
                        except (OSError, ValueError):
                            pass  # An optional text view does not change the execution proof.
            if kind == "review":
                review, mark = context.review(row, gates, source)
                anchor.append(source["gate"])
                edition.extend((source["review"], mark))
        return Proof(fingerprint([*anchor, edition]), fingerprint(anchor), context.snapshot(), review,
                     excerpt=observed, acquisitions=frozenset(origins), inputs=frozenset(context.inputs), seed=seed, contributor=contributor)


def reference(store, name, version, viewer):
    row = store.db.execute("""SELECT a.id,a.project,a.author,a.version AS current,v.version,v.source,v.signature,v.guard,
            v.audience,v.share_excerpt,tip.audience AS current_audience FROM rkg_evidence_records a
        JOIN rkg_evidence_revisions tip ON tip.id=a.id AND tip.version=a.version
        JOIN rkg_evidence_revisions v ON v.id=a.id AND v.version=coalesce(?,a.version) WHERE a.id=?""",
                           (version, name)).fetchone()
    unavailable_if(row is None)
    if viewer != row["project"]:
        unavailable_if(viewer not in json.loads(row["audience"]) or viewer not in json.loads(row["current_audience"]))
    source = json.loads(row["source"])
    unavailable_if(not all(allowed(store, viewer, project) for project in {row["project"], source["project"]})
                   or not allowed(store, row["project"], source["project"]))
    return row, source


def view(store, source, proof=None, *, row=None, details=False, stale=False):
    kind = source["kind"]
    status = "stale" if stale else "verified" if proof is not None and kind != "external" else "unverified"
    if kind == "review" and stale:
        review = "stale"
    else:
        review = proof.review if proof is not None else "unreviewed"
    result = {"project": row["project"] if row is not None else source["project"], "kind": kind, "status": status,
              "verification": {"integrity": "changed" if stale else status, "provenance": KINDS[kind][1],
                               "review": review,
                               "replication": "unestablished"}}
    if row is not None:
        result.update(id=row["id"], version=row["version"])
    if details and proof is not None and not stale:
        result["source"] = {key: value for key, value in source.items() if key != "sha256"
                            and (key != "path" or store.project == source["project"])}
        released = row is not None and row["share_excerpt"]
        if proof.excerpt is not None and (store.project == source["project"] or released):
            result["text"] = proof.excerpt
    return result


def opened(store, name, version, viewer, *, preview=False):
    row, source = reference(store, name, version, viewer)
    proof = None
    try:
        proof = resolve(store, source, prior=json.loads(row["guard"]), preview=preview)
    except Unavailable:
        raise
    except SOURCE_ERRORS:
        pass
    if row["version"] != row["current"] or proof is None or proof.signature != row["signature"]:
        proof = None
    return row, source, proof


def open_evidence(store, name, version=None, *, details=False):
    name = ident(name)
    if version is not None:
        version = bounded_int(version, 1, MAX_VERSION, "evidence version")
    try:
        row, source, proof = opened(store, name, version, store.project, preview=details)
    except Unavailable:
        return {"status": "unavailable"}
    return view(store, source, proof, row=row, details=details, stale=proof is None)


def evidence_visible_to(store, name, version, viewer_project):
    """Check live record and source authorization for a graph audience member."""
    try:
        _, _, proof = opened(store, ident(name), bounded_int(version, 1, MAX_VERSION, "evidence version"), viewer_project)
        return proof is not None
    except Unavailable:
        return False


def evidence_authored_by(store, name, version, actor):
    try:
        row, _, proof = opened(store, ident(name), bounded_int(version, 1, MAX_VERSION, "evidence version"), store.project)
        return row["author"] == actor or (proof is not None and proof.contributor == actor)
    except Unavailable:
        return False


def paired_proofs(store, left, right):
    try:
        return [opened(store, ident(name), bounded_int(version, 1, MAX_VERSION, "evidence version"), store.project)
                for name, version in (left, right)]
    except Unavailable:
        return []


def same_acquisition(store, left, right):
    pair = paired_proofs(store, left, right)
    if not pair or any(source["kind"] == "external" or proof is None for _, source, proof in pair):
        return False
    a, b = (proof for _, _, proof in pair)
    return a.signature == b.signature or not a.acquisitions.isdisjoint(b.acquisitions)


def independent_replication(store, left, right):
    """Check distinct accepted acquisitions with known origins and disjoint declared inputs."""
    pair = paired_proofs(store, left, right)
    if not pair:
        return False
    (_, left_source, a), (_, right_source, b) = pair
    return (left_source["project"] != right_source["project"] and
            all(proof is not None and proof.review == "accepted" and proof.seed is not None for proof in (a, b))
            and a.seed != b.seed and a.acquisitions.isdisjoint(b.acquisitions) and a.inputs.isdisjoint(b.inputs))


def audience(store, raw, project):
    require(isinstance(raw, list) and len(raw) <= 16, "evidence audience allows up to 16 projects")
    audience = set()
    for name in raw:
        target_name = ident(name)
        try:
            target = store.project_id(target_name)
        except TaskError:
            raise Unavailable("evidence unavailable") from None
        require(target != store.project and target not in audience and allowed(store, target, store.project)
                and allowed(store, target, project), "evidence audience unavailable")
        audience.add(target)
    return sorted(audience)


def append(store, data):
    keys(data, "source expected id audience share_excerpt", "evidence append")
    expected = bounded_int(data.get("expected"), 0, MAX_VERSION - 1, "expected evidence version")
    current = None
    if "id" in data:
        current = store.db.execute("SELECT * FROM rkg_evidence_records WHERE id=?", (ident(data["id"]),)).fetchone()
        unavailable_if(current is None or current["project"] != store.project or current["author"] != store.actor)
    require((current["version"] if current is not None else 0) == expected, "evidence version conflict")
    source = checked_source(store, data.get("source"))
    project, kind = source["project"], source["kind"]
    unavailable_if(not allowed(store, store.project, project) or not allowed(store, store.project, project, "knowledge_contribute"))
    previous = None
    if current is not None:
        previous, original = reference(store, current["id"], expected, store.project)
        require(original["project"] == project, "evidence append must keep the same source project")
    share_excerpt = data.get("share_excerpt", False)
    require(type(share_excerpt) is bool and (not share_excerpt or kind == "local" and "lines" in source),
            "excerpt release requires an explicit local line range")
    try:
        proof = resolve(store, source, prior=json.loads(previous["guard"]) if previous is not None else None)
    except Unavailable:
        raise
    except SOURCE_ERRORS:
        raise TaskError("evidence source did not verify") from None
    desired = audience(store, data.get("audience", json.loads(previous["audience"]) if previous is not None else []), project)
    identity = store.db.execute("SELECT id FROM rkg_evidence_identities WHERE project=? AND signature=?",
                                (store.project, proof.signature)).fetchone()
    if current is None and identity is not None:
        version = store.db.execute("SELECT max(version) FROM rkg_evidence_revisions WHERE id=? AND signature=?",
                                   (identity["id"], proof.signature)).fetchone()[0]
        found = open_evidence(store, identity["id"], version)
        return dict(found, duplicate=True) if found["status"] != "unavailable" else found
    if current is not None:
        require(proof.anchor == current["anchor"] and (identity is None or identity["id"] == current["id"]),
                "evidence append must keep the same source identity")
        name = current["id"]
        store.db.execute("UPDATE rkg_evidence_records SET version=? WHERE id=?", (expected + 1, name))
    else:
        name = f"ev-{uuid4().hex}"
        store.db.execute("INSERT INTO rkg_evidence_records VALUES(?,?,?,?,1)", (name, store.project, store.actor, proof.anchor))
    if identity is None:
        store.db.execute("INSERT INTO rkg_evidence_identities VALUES(?,?,?)", (store.project, proof.signature, name))
    store.db.execute("INSERT INTO rkg_evidence_revisions VALUES(?,?,?,?,?,?,?)",
                     (name, expected + 1, json_text(source), json_text(desired), proof.signature, json_text(proof.guard),
                      int(share_excerpt)))
    store.audit("rkg", "evidence_append", name, expected or None, expected + 1, {"kind": kind})
    return dict(view(store, source, proof), id=name, version=expected + 1, project=store.project, duplicate=False)


def dispatch(store, op, data):
    try:
        if op == "append":
            return append(store, data)
        if op == "verify":
            keys(data, "source", "evidence verify")
            source = checked_source(store, data.get("source"))
            unavailable_if(not allowed(store, store.project, source["project"]))
            try:
                proof = resolve(store, source)
            except Unavailable:
                raise
            except SOURCE_ERRORS:
                proof = None
            return view(store, source, proof, details=True)
        if op in ("open", "status"):
            keys(data, "id version", f"evidence {op}")
            return open_evidence(store, data.get("id"), data.get("version"), details=op == "open")
    except Unavailable:
        return {"status": "unavailable"}
    raise TaskError("unknown evidence operation")
