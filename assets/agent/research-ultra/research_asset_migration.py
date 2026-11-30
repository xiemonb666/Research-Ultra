"""Operator-selected imports and recoverable snapshots of the installation assets store."""

from contextlib import closing, contextmanager
from hashlib import sha256
import hmac
import json
import os
from pathlib import Path, PurePosixPath
import re
import sqlite3
import stat
from tempfile import TemporaryDirectory
from time import monotonic
from uuid import NAMESPACE_URL, uuid4, uuid5

from task_protocol import DIGEST, TaskError, bounded_int, ident, json_text, keys, relative, require

SCHEMA = (
    """CREATE TABLE asset_import_key(
        singleton INTEGER PRIMARY KEY CHECK(singleton=1), secret BLOB NOT NULL CHECK(length(secret)=32))""",
    "INSERT INTO asset_import_key VALUES(1,randomblob(32))",
    """CREATE TABLE asset_import_batches(
        id TEXT PRIMARY KEY, project TEXT NOT NULL, actor TEXT NOT NULL, digest TEXT NOT NULL,
        selection TEXT NOT NULL, event INTEGER NOT NULL REFERENCES asset_events(seq)) WITHOUT ROWID""",
    """CREATE TABLE asset_import_origins(
        domain TEXT NOT NULL, asset TEXT NOT NULL, version INTEGER NOT NULL,
        batch TEXT NOT NULL REFERENCES asset_import_batches(id), manifest TEXT NOT NULL,
        excerpts TEXT NOT NULL, archived_version INTEGER,
        archive_event INTEGER REFERENCES asset_events(seq),
        PRIMARY KEY(domain,asset)) WITHOUT ROWID""",
)

CLASSIFICATIONS = {"rpg": "proposal", "rkg": "draft"}
INITIAL_STATES = {"rpg": "proposed", "rkg": "draft"}
MAX_ITEMS = 32
MAX_RANGES = 8
MAX_SOURCE_BYTES = 1024 * 1024
MAX_BATCH_BYTES = 8 * MAX_SOURCE_BYTES
MAX_EXCERPT_BYTES = 4000
MAX_VERSION = 2**31 - 1
SENSITIVITIES = ("private", "project", "shared", "public")
PROTECTED_NAME = re.compile(
    r"(?:^|[. _-])(?:blind|sealed|holdout|falsifier|custodian|evaluator|evals?|evaluations?|private|secrets?|credentials?)(?:[. _-]|$)",
    re.I,
)
PROTECTED_HEADER = re.compile(
    rb"(?:^|[\r\n])(?:\xef\xbb\xbf)?[ \t]*(?:[#]+[ \t]*|\[|(?:sensitivity|visibility|classification)[ \t]*:[ \t]*)"
    rb"(?:sealed|private|holdout)\b", re.I,
)
STORE_SUFFIXES = {".db", ".db3", ".sqlite", ".sqlite3", ".wal", ".shm", ".jsonl", ".bak"}
SQLITE_SIDECARS = ("-wal", "-shm", "-journal")
BINARY_CONTROL = re.compile(rb"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f]")


def _operator(store):
    require(store.operator, "operator authorization required for asset migration")


def _digest(value, name):
    require(isinstance(value, str) and DIGEST.fullmatch(value), f"invalid {name} SHA-256")
    return value


def _label(value, bound, name):
    require(isinstance(value, str) and 0 < len(value) <= bound and value == value.strip() and value.isprintable(),
            f"invalid {name}")
    return value


def _labels(values, bound, name):
    from research_graph import fold

    require(isinstance(values, list) and len(values) <= bound, f"invalid {name}")
    result = [_label(value, 80, name) for value in values]
    require(len({fold(value) for value in result}) == len(result), f"duplicate {name}")
    return result


def _relative_source(value):
    name = relative(value)
    for part in PurePosixPath(name).parts:
        require(not part.startswith(".") and not PROTECTED_NAME.search(part) and
                PurePosixPath(part).suffix.casefold() not in STORE_SUFFIXES and
                not part.casefold().endswith(SQLITE_SIDECARS), "protected migration source path")
    return name


def _redirected(info):
    return stat.S_ISLNK(info.st_mode) or bool(getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT)


def _target_stat(root, name):
    target = root
    parts = PurePosixPath(name).parts
    for index, part in enumerate(parts):
        target /= part
        info = target.lstat()
        expected = stat.S_ISREG if index == len(parts) - 1 else stat.S_ISDIR
        require(expected(info.st_mode) and not _redirected(info), "migration source must be a regular file within its project")
    real = target.resolve(strict=True)
    require(real == target and info.st_nlink == 1, "migration source is redirected or hardlinked")
    canonical = _relative_source(real.relative_to(root).as_posix())
    return target, canonical, info


def _stamp(info):
    # Windows lstat and fstat report different creation/change times for the same handle.
    return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns, info.st_nlink, (None if os.name == "nt" else info.st_ctime_ns)


def _read_source(root, name, remaining):
    try:
        target, canonical, before = _target_stat(root, name)
        require(0 < before.st_size <= min(remaining, MAX_SOURCE_BYTES), "migration source exceeds its byte budget or is empty")
        flags = os.O_RDONLY | getattr(os, "O_BINARY", 0) | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
        with os.fdopen(os.open(target, flags), "rb") as stream:
            opened = os.fstat(stream.fileno())
            require(stat.S_ISREG(opened.st_mode) and _stamp(opened) == _stamp(before) == _stamp(_target_stat(root, name)[2]),
                    "migration source changed while opening")
            raw = stream.read(opened.st_size + 1)
            require(len(raw) == opened.st_size and _stamp(os.fstat(stream.fileno())) == _stamp(opened) ==
                    _stamp(_target_stat(root, name)[2]), "migration source changed while reading")
    except (OSError, RuntimeError) as exc:
        raise TaskError("registered migration source unavailable") from exc
    require(not BINARY_CONTROL.search(raw) and not PROTECTED_HEADER.search(raw), "migration source is protected or not ordinary text")
    return canonical, raw


def _ranges(value):
    require(isinstance(value, list) and 0 < len(value) <= MAX_RANGES, "select 1..8 source line ranges")
    ranges = []
    end = 0
    for row in value:
        keys(row, "start end", "source line range")
        start = bounded_int(row.get("start"), end + 1, MAX_SOURCE_BYTES, "start line")
        end = bounded_int(row.get("end"), start, MAX_SOURCE_BYTES, "end line")
        ranges.append({"start": start, "end": end})
    return ranges


def _spec(store, row):
    from research_graph import KINDS

    keys(row, "project path sha256 ranges domain anchor title kind category tags sensitivity expected scope level", "migration source")
    project = ident(row.get("project"))
    require(store.project_id(project) == project, "migration sources require a stable registered project ID")
    domain, kind = row.get("domain"), row.get("kind")
    require(isinstance(domain, str) and domain in CLASSIFICATIONS, "invalid import domain")
    require(isinstance(kind, str) and (kind == "principle" if domain == "rpg" else kind in KINDS), "invalid import kind")
    sensitivity = row.get("sensitivity")
    require(sensitivity in SENSITIVITIES, "invalid import sensitivity")
    category = row.get("category", [])
    category = [category] if isinstance(category, str) else category
    tags = row.get("tags", [])
    if domain == "rpg":
        from research_principles import LEVELS, names

        category = names(category, "principle category", limit=1)
        require(not category or store.db.execute("SELECT 1 FROM asset_categories WHERE domain='rpg' AND id=?",
                                                 (category[0],)).fetchone(), "principle category unavailable")
        tags = names(tags, "principle tags")
        require(row.get("scope", "project") in ("global", "project"), "historical principle scope must be project or global")
        require(row.get("level", "DEFAULT") in LEVELS, "invalid historical principle level")
    else:
        require("scope" not in row and "level" not in row, "only principles have a proposed scope and level")
        category = _labels(category, 6, "source category")
        tags = _labels(tags, 24, "source tag")
    source = {"project": project, "path": _relative_source(row.get("path")), "sha256": _digest(row.get("sha256"), "source"),
              "anchor": ident(row.get("anchor")), "ranges": _ranges(row.get("ranges"))}
    spec = {"source": source, "domain": domain, "kind": kind, "sensitivity": sensitivity,
            "title": _label(row.get("title"), 140 if domain == "rpg" else 200, "source title"),
            "category": category, "tags": tags}
    spec.update({key: row[key] for key in ("scope", "level") if key in row})
    expected = bounded_int(row["expected"], 0, MAX_VERSION, "expected revision") if "expected" in row else None
    return spec, expected


def _excerpt(raw, ranges):
    lines = raw.splitlines(keepends=True)
    require(ranges[-1]["end"] <= len(lines), "migration range exceeds the source line count")
    result = []
    budget = MAX_EXCERPT_BYTES
    for row in ranges:
        selected = lines[row["start"] - 1:row["end"]]
        budget -= sum(map(len, selected))
        require(budget >= 0, "selected migration excerpt exceeds its byte budget")
        try:
            text = b"".join(selected).decode("utf-8")
        except UnicodeDecodeError as exc:
            raise TaskError("migration excerpts must be UTF-8 text") from exc
        result.append(text)
    require(any(text.strip() for text in result), "migration excerpt is empty")
    return result


def _head(store, domain, asset, version=None):
    """Read ownership and revision fences independently of grant-based core projections."""
    if domain == "rpg":
        return store.db.execute("""SELECT p.owner AS project,p.current,p.pending,v.id,v.version,v.title,v.state AS status
            FROM rpg_principles p JOIN rpg_versions v ON v.id=p.id AND v.version=coalesce(?,p.head)
            WHERE p.id=?""", (version, asset)).fetchone()
    return store.db.execute("""SELECT n.project,v.id,v.version,v.title,v.status
        FROM rkg_nodes n JOIN rkg_node_versions v ON v.id=n.id AND v.version=coalesce(?,n.version)
        WHERE n.id=?""", (version, asset)).fetchone()


def _origin(store, domain, asset):
    return store.db.execute("SELECT * FROM asset_import_origins WHERE domain=? AND asset=?", (domain, asset)).fetchone()


def _plan(store, sources):
    require(isinstance(sources, list) and 0 < len(sources) <= MAX_ITEMS, "select 1..32 explicit migration sources")
    specs = [_spec(store, row) for row in sources]
    candidates, seen, roots, snapshots, remaining = [], set(), {}, {}, MAX_BATCH_BYTES
    for spec, expected in specs:
        domain, source = spec["domain"], spec["source"]
        project, path = source["project"], source["path"]
        name_key = os.path.normcase(path)
        key = project, name_key
        if key not in snapshots:
            if project not in roots:
                roots[project] = store.project_path(project)
            canonical, raw = _read_source(roots[project], path, remaining)
            remaining -= len(raw)
            snapshots[key] = canonical, raw, sha256(raw).hexdigest()
        canonical, raw, actual_digest = snapshots[key]
        require(actual_digest == source["sha256"], "migration source SHA-256 changed")
        source["path"] = canonical
        identity = json_text(["research-ultra-import-v1", domain, project, canonical, source["anchor"]])
        asset = f"{domain}-import-{uuid5(NAMESPACE_URL, identity).hex}"
        require(asset not in seen, "duplicate migration source anchor")
        seen.add(asset)
        head = _head(store, domain, asset)
        current = head["version"] if head else 0
        require(expected is None or expected == current, "migration expected revision is stale")
        action, reason = "create", None
        if head:
            origin = _origin(store, domain, asset)
            if (origin and origin["version"] == current and origin["archived_version"] is None and
                    head["project"] == project and origin["manifest"] == json_text(spec)):
                action = "unchanged"
            else:
                action, reason = "conflict", "The source anchor already has a different or revised asset."
        excerpts = _excerpt(raw, source["ranges"])
        if domain == "rpg":
            require(all(char.isprintable() or char in "\r\n\t" for excerpt in excerpts for char in excerpt),
                    "principle excerpts must be printable text")
        candidates.append(dict(spec, id=asset, classification=CLASSIFICATIONS[domain], expected=current,
                               action=action, reason=reason, excerpts=excerpts))
    key = store.db.execute("SELECT secret FROM asset_import_key WHERE singleton=1").fetchone()[0]
    mac = hmac.digest(key, json_text([store.actor, store.project, candidates]).encode("ascii"), "sha256").hex()
    return {"digest": mac, "candidates": candidates}


def preview(store, data):
    _operator(store)
    keys(data, "sources", "import preview")
    return _plan(store, data.get("sources"))


@contextmanager
def _project(store, project):
    """Select the verified source owner while retaining the authenticated operator actor."""
    previous = store.project
    store.project = project
    try:
        yield
    finally:
        store.project = previous


def _create(store, candidate):
    asset, title = candidate["id"], candidate["title"]
    owner = candidate["source"]["project"]
    body = "\n\n".join(candidate["excerpts"])
    with _project(store, owner):
        if candidate["domain"] == "rpg":
            from research_principles import dispatch

            scope = candidate.get("scope", "project")
            citation = candidate["source"]
            spans = ", ".join(f"{part['start']}–{part['end']}" for part in citation["ranges"])
            return dispatch(store, "propose", {"id": asset, "expected": 0, "title": title, "summary": title, "body": body,
                                              "reason": f"Source: {citation['path']} ({spans}), SHA-256 {citation['sha256']}.",
                                              "scope": scope, "projects": [] if scope == "global" else [owner],
                                              "level": candidate.get("level", "DEFAULT"), "tags": candidate["tags"],
                                              "category": candidate["category"][0] if candidate["category"] else None})["version"]
        from research_graph import dispatch

        return dispatch(store, "create", {"id": asset, "title": title, "body": body, "kind": candidate["kind"],
                                          "category": candidate["category"], "tags": candidate["tags"], "visibility": "private"})["version"]


def apply(store, data):
    _operator(store)
    keys(data, "sources digest", "import apply")
    approved = _digest(data.get("digest"), "preview")
    plan = _plan(store, data.get("sources"))
    require(hmac.compare_digest(approved, plan["digest"]), "migration preview is stale or belongs to a different operator project")
    candidates = plan["candidates"]
    require(all(candidate["action"] != "conflict" for candidate in candidates), "resolve migration conflicts before applying")
    results, origins = [], []
    for candidate in candidates:
        domain, asset = candidate["domain"], candidate["id"]
        created = candidate["action"] == "create"
        version = _create(store, candidate) if created else candidate["expected"]
        results.append({"domain": domain, "id": asset, "version": version, "action": "created" if created else "unchanged"})
        if created:
            spec = {key: candidate[key] for key in ("source", "domain", "kind", "sensitivity", "title", "category", "tags", "scope", "level")
                    if key in candidate}
            origins.append((domain, asset, version, json_text(spec), json_text(candidate["excerpts"])))
    if not origins:
        return {"batch": None, "state": "unchanged", "results": results}
    batch = "import-" + uuid4().hex
    event = store.audit("common", "import_apply", batch, detail={"digest": approved, "count": len(origins)})
    store.db.execute("INSERT INTO asset_import_batches VALUES(?,?,?,?,?,?)", (batch, store.project, store.actor, approved,
                                                                             json_text(results), event))
    store.db.executemany("""INSERT INTO asset_import_origins(domain,asset,version,batch,manifest,excerpts)
        VALUES(?,?,?,?,?,?)""", ((domain, asset, version, batch, manifest, excerpts)
                                for domain, asset, version, manifest, excerpts in origins))
    return {"batch": batch, "state": "applied", "event": event, "results": results}


def _batch(store, value):
    batch = ident(value)
    saved = store.db.execute("SELECT selection FROM asset_import_batches WHERE id=? AND project=? AND actor=?",
                             (batch, store.project, store.actor)).fetchone()
    require(saved is not None, "migration batch unavailable")
    return batch, json.loads(saved["selection"])


def _linked_knowledge(store, asset, version):
    return store.db.execute("""SELECT 1 FROM rkg_reviews WHERE subject='node' AND id=? AND version=?
        UNION ALL SELECT 1 FROM rkg_contributions WHERE target=? AND version=?
        UNION ALL SELECT 1 FROM rkg_source_links WHERE subject='node' AND id=? AND version=?
        UNION ALL SELECT 1 FROM rkg_edges e JOIN rkg_edge_versions v ON v.id=e.id
        WHERE (e.source=? AND v.source_version=?) OR (e.target=? AND v.target_version=?) LIMIT 1""",
        (asset, version, asset, version, asset, version, asset, version, asset, version)).fetchone() is not None


def _archive(store, domain, asset, head, batch):
    data = {"id": asset, "expected": head["version"], "reason": f"Reverted import batch {batch}"}
    with _project(store, head["project"]):
        if domain == "rpg":
            from research_principles import dispatch

            return dispatch(store, "state", dict(data, state="archived"))["version"]
        from research_graph import dispatch

        return dispatch(store, "state", dict(data, status="archived"))["version"]


def revert(store, data):
    _operator(store)
    keys(data, "batch apply", "import revert")
    batch, selection = _batch(store, data.get("batch"))
    execute = data.get("apply", False)
    require(type(execute) is bool, "revert apply must be boolean")
    results, archived = [], []
    for item in selection:
        domain, asset, version = item["domain"], item["id"], item["version"]
        origin = _origin(store, domain, asset)
        head = _head(store, domain, asset)
        result = {"domain": domain, "id": asset, "version": version, "current_version": head["version"] if head else None}
        if item["action"] != "created":
            action, reason = "skip", "reused"
        elif origin and origin["archived_version"] is not None:
            action, reason = "skip", "already_archived"
        elif (origin is None or origin["batch"] != batch or origin["version"] != version or head is None or
              head["version"] != version or head["project"] != json.loads(origin["manifest"])["source"]["project"] or
              head["status"] != INITIAL_STATES[domain] or
              domain == "rpg" and (head["pending"] != version or head["current"] is not None)):
            action, reason = "skip", "changed"
        elif domain == "rkg" and _linked_knowledge(store, asset, version):
            action, reason = "skip", "linked"
        elif execute:
            revision = _archive(store, domain, asset, head, batch)
            archived.append((revision, domain, asset, version))
            action, reason = "archived", "untouched"
            result["archived_version"] = revision
        else:
            action, reason = "archive", "untouched"
        results.append(dict(result, action=action, reason=reason))
    report = {"batch": batch, "state": "applied" if execute else "preview", "results": results}
    if archived:
        event = store.audit("common", "import_revert", batch, detail={"count": len(archived)})
        changed = store.db.executemany("""UPDATE asset_import_origins SET archived_version=?,archive_event=?
            WHERE domain=? AND asset=? AND version=? AND archived_version IS NULL""",
                                       ((revision, event, domain, asset, version) for revision, domain, asset, version in archived))
        require(changed.rowcount == len(archived), "migration archive revision changed")
        report["event"] = event
    return report


def _reference(store, item, *, batch=False):
    domain, version = item["domain"], bounded_int(item.get("version"), 1, MAX_VERSION, "export revision")
    asset = ident(item.get("id"))
    head = _head(store, domain, asset, version)
    require(head is not None and (batch or head["project"] == store.project), "asset reference unavailable")
    result = {"domain": domain, "id": asset, "version": version, "project": head["project"],
              "title": head["title"], "status": head["status"]}
    origin = _origin(store, domain, asset)
    if origin and origin["version"] == version:
        spec = json.loads(origin["manifest"])
        result.update({key: spec[key] for key in ("source", "sensitivity", "kind", "category", "tags", "scope", "level") if key in spec})
    return result


def _md_code(text):
    fence = "`" * (1 + max((len(run) for run in re.findall(r"`+", text)), default=0))
    return f"{fence} {text} {fence}"


def export(store, data):
    _operator(store)
    keys(data, "batch domain references format", "asset reference export")
    style = data.get("format")
    require(style in ("json", "markdown"), "choose JSON or Markdown reference export")
    if "batch" in data:
        require("domain" not in data and "references" not in data, "select a batch or exact asset references")
        batch, selection = _batch(store, data["batch"])
        references = [_reference(store, item, batch=True) for item in selection]
        document = {"batch": batch, "references": references}
    else:
        domain, selection = data.get("domain"), data.get("references")
        require(isinstance(domain, str) and domain in CLASSIFICATIONS, "choose an asset export domain")
        require(isinstance(selection, list) and 0 < len(selection) <= MAX_ITEMS, "select 1..32 exact asset references")
        for item in selection:
            keys(item, "id version", "asset reference")
        references = [_reference(store, dict(item, domain=domain)) for item in selection]
        document = {"references": references}
    if style == "json":
        content = json.dumps(document, ensure_ascii=False, indent=2) + "\n"
    else:
        lines = ["# Research asset references", ""]
        for ref in references:
            label = _md_code(ref["title"].replace("\r", " ").replace("\n", " "))
            lines.append(f"- {label} · {_md_code(ref['domain'] + '/' + ref['id'])} v{ref['version']}")
            if "source" in ref:
                source = ref["source"]
                spans = ", ".join(f"{row['start']}–{row['end']}" for row in source["ranges"])
                lines.append(f"  - Source {_md_code(source['project'] + '/' + source['path'])}, lines {spans}, SHA-256 {_md_code(source['sha256'])}")
        content = "\n".join(lines) + "\n"
    return {"format": style, "content": content, "references": references}


def _offline_path(value, *, existing):
    path = Path(value).absolute()
    require(path.resolve(strict=existing) == path and not path.name.casefold().endswith(SQLITE_SIDECARS),
            "choose a canonical asset database path")
    if existing:
        info = path.lstat()
        require(stat.S_ISREG(info.st_mode) and not _redirected(info) and info.st_nlink == 1,
                "asset database must be a regular file")
    else:
        require(path.parent.is_dir(), "asset database destination directory unavailable")
        require(not any(os.path.lexists(str(path) + suffix) for suffix in ("", *SQLITE_SIDECARS)),
                "asset database destination and its sidecars must be new")
    return path


def _database_version(db):
    from research_assets import APP_ID, SCHEMA_VERSION

    version = db.execute("PRAGMA user_version").fetchone()[0]
    require(db.execute("PRAGMA application_id").fetchone()[0] == APP_ID and version == SCHEMA_VERSION,
            "unsupported research asset database")
    markers = ("asset_events", "asset_import_key", "asset_import_batches", "asset_import_origins", "rpg_principles",
               "rkg_nodes", "rkg_evidence_records")
    placeholders = ",".join("?" for _ in markers)
    count = db.execute(f"SELECT count(*) FROM sqlite_schema WHERE type='table' AND name IN ({placeholders})", markers).fetchone()[0]
    require(count == len(markers), "research asset database schema is incomplete")
    require(db.execute("SELECT 1 FROM asset_import_key WHERE singleton=1 AND length(secret)=32").fetchone(),
            "asset database migration key is missing")
    return version


def _integrity(db):
    version = _database_version(db)
    require(db.execute("PRAGMA integrity_check(1)").fetchall() == [("ok",)], "asset database integrity check failed")
    require(db.execute("PRAGMA foreign_key_check").fetchone() is None, "asset database has invalid foreign keys")
    return version


@contextmanager
def _open_readonly(path):
    with closing(sqlite3.connect(path.as_uri() + "?mode=ro", uri=True, timeout=4)) as db:
        db.execute("PRAGMA query_only=ON")
        db.execute("BEGIN")
        yield db


def check(path):
    path = _offline_path(path, existing=True)
    with _open_readonly(path) as db:
        version = _integrity(db)
    return {"ok": True, "path": str(path), "schema_version": version}


def _copy(source, destination):
    source = _offline_path(source, existing=True)
    destination = _offline_path(destination, existing=False)
    with TemporaryDirectory(dir=destination.parent, prefix=".ru-assets-") as directory:
        staged = Path(directory) / "snapshot.sqlite"
        os.close(os.open(staged, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o600))
        with _open_readonly(source) as live, closing(sqlite3.connect(staged, timeout=4)) as snapshot:
            _database_version(live)
            deadline = monotonic() + 10

            def progress(status, remaining, total):
                require(status == sqlite3.SQLITE_DONE or monotonic() < deadline, "asset database snapshot timed out")

            live.backup(snapshot, pages=256, progress=progress, sleep=0.05)
            require(snapshot.execute("PRAGMA journal_mode=WAL").fetchone()[0] == "wal", "cannot prepare WAL asset snapshot")
            version = _integrity(snapshot)
        _offline_path(destination, existing=False)
        try:
            # Publishing an already checked snapshot must not overwrite a concurrently created destination.
            os.link(staged, destination)
        except FileExistsError as exc:
            raise TaskError("asset database destination already exists") from exc
    return {"ok": True, "path": str(destination), "source": str(source), "schema_version": version}


def backup(path, dest):
    return _copy(path, dest)


def restore(source, new_path):
    return _copy(source, new_path)
