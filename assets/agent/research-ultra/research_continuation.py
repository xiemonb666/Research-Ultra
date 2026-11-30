"""Receiver-only scheduling fences and bounded operator continuations."""

import importlib.util
import json
import os
from hashlib import sha256
from decimal import Decimal, InvalidOperation
from pathlib import Path
from queue import Empty, Queue
import re
import sqlite3
import subprocess
import sys
from threading import Thread
import time
from uuid import uuid4

from research_project import Project
from task_protocol import STATE_DIR, Store, TaskError, bounded_int, clean_label, fingerprint, json_text, keys, require

TURN_RESERVATION = 60
RESULT_PREFIX = "RU_CONTINUATION_RESULT "
TOKEN = re.compile(r"[a-f0-9]{32}\Z")
SCHEMA = (
    """CREATE TABLE IF NOT EXISTS receiver_policy(
        actor TEXT PRIMARY KEY REFERENCES actors(id), enabled INTEGER NOT NULL DEFAULT 0,
        floor INTEGER NOT NULL DEFAULT 0, runtime TEXT, source TEXT) WITHOUT ROWID""",
    """CREATE TABLE IF NOT EXISTS receiver_runs(
        id TEXT PRIMARY KEY, actor TEXT NOT NULL REFERENCES actors(id), request INTEGER NOT NULL REFERENCES requests(id),
        revision INTEGER NOT NULL, mode TEXT NOT NULL, step TEXT NOT NULL, binding TEXT NOT NULL,
        state TEXT NOT NULL, reason TEXT, created REAL NOT NULL, deadline REAL NOT NULL, max_cost TEXT,
        reply INTEGER REFERENCES messages(id)) WITHOUT ROWID""",
    """CREATE UNIQUE INDEX IF NOT EXISTS receiver_step_winner ON receiver_runs(actor,step)
        WHERE state IN ('reserved','admitted','completed','unconfirmed')""",
    """CREATE INDEX IF NOT EXISTS receiver_recent ON receiver_runs(actor,created DESC)""",
)


def cost_limit(raw):
    try:
        value = Decimal(raw)
        require(value.is_finite() and Decimal("0.01") <= value <= 100 and value == value.quantize(Decimal("0.000001")),
                "max-cost must be $0.01..$100 with at most six decimal places")
        return format(value.normalize(), "f")
    except (InvalidOperation, TypeError, ValueError) as error:
        raise TaskError("max-cost must be $0.01..$100 with at most six decimal places") from error


def token(value):
    require(isinstance(value, str) and TOKEN.fullmatch(value), "receiver capability is unavailable")
    return value


def native_source(raw):
    keys(raw, "leaf goal journal model effort", "native receiver source")
    result = {field: raw.get(field) for field in ("leaf", "journal", "model", "effort", "goal")}
    for field in ("leaf", "model", "effort"):
        value = result[field]
        require(value is None or (clean_label(value, 160) == value and value), f"invalid native receiver {field}")
    if result["journal"] is not None:
        value = result["journal"]
        require(isinstance(value, str) and len(value) <= 4096 and Path(value).is_absolute(), "invalid native journal locator")
    if result["goal"] is not None:
        goal = result["goal"]
        keys(goal, "id digest state", "native goal")
        require(clean_label(goal.get("id")) == goal.get("id") and goal["id"] and
                re.fullmatch(r"[a-f0-9]{64}", goal.get("digest", "")) and
                clean_label(goal.get("state")) == goal.get("state") and goal["state"], "invalid native goal binding")
    return result


class Continuations:
    def __init__(self, network):
        self.network = network
        self.db = network.db

    def available(self):
        return self.db.execute("SELECT 1 FROM sqlite_schema WHERE name='receiver_policy' AND type='table'").fetchone() is not None

    def ensure(self):
        if not self.available():
            for statement in SCHEMA:
                self.db.execute(statement)

    def policy(self, actor):
        return self.db.execute("SELECT * FROM receiver_policy WHERE actor=?", (actor,)).fetchone() if self.available() else None

    def panel(self, actor):
        policy = self.policy(actor)
        last = self.db.execute("""SELECT request,revision,mode,step,binding,state,reason,created,reply
            FROM receiver_runs WHERE actor=? ORDER BY created DESC LIMIT 1""", (actor,)).fetchone() if policy else None
        last = dict(last) if last else None
        if last:
            last["binding"] = json.loads(last["binding"])["step"]
        source = json.loads(policy["source"]) if policy and policy["source"] else None
        return {"enabled": bool(policy and policy["enabled"]), "online": "unproven",
                "detached_source": bool(source and source["journal"] and not policy["runtime"]), "last": last}

    def reply_visible(self, actor, message):
        if not self.available():
            return True
        receipt = self.db.execute("SELECT revision FROM receiver_runs WHERE reply=?", (message["id"],)).fetchone()
        if receipt is None:
            return True
        request = self.network.request_row(actor, message["request"])
        return request["revision"] == receipt["revision"] and self.network.active(request)

    def floor(self, actor):
        return self.db.execute("SELECT coalesce(max(event),0) FROM deliveries WHERE actor=?", (actor,)).fetchone()[0]

    def offered(self, actor, request, *, online=False, detached=False):
        row = self.network.request_row(actor, request)
        require(row["recipient"] == actor["id"], "this session is not the current exact request recipient")
        require(row["state"] in (("offered",) if online else ("offered", "accepted", "partial", "in_progress")),
                "request is no longer actionable")
        require(self.network.active(row), "request evidence or authorization was withdrawn")
        if row["team"] is not None:
            self.network.get_team(row["team"], actor)
            self.network.get_team(row["team"], self.network.actor(row["sender"]))
        _, blocked = self.network.prerequisites(row)
        require(not blocked, blocked)
        if detached:
            sender = self.network.actor(row["sender"])
            require(self.network.allowed(actor["project"], sender["project"], "message", row["id"]),
                    "an exact detached reply requires a current message grant")
        return row

    def candidates(self, actor, policy):
        if not policy["enabled"]:
            return {"status": "disabled"}
        for entry in self.db.execute("""SELECT d.event FROM deliveries d JOIN events e ON e.seq=d.event
            JOIN requests r ON r.id=d.event WHERE d.actor=? AND d.event>? AND d.ack IS NULL AND e.kind='request'
            AND r.recipient=d.actor AND r.revision=1 AND r.state='offered' ORDER BY d.event DESC LIMIT 64""",
                                     (actor["id"], policy["floor"])):
            try:
                row = self.offered(actor, entry[0], online=True)
            except TaskError:
                continue
            return {"status": "ready", "request": row["id"]}
        return {"status": "no_new_actionable_request"}

    def step(self, actor, row, source):
        goal = source["goal"]
        goal = {"id": goal["id"], "digest": goal["digest"]} if goal else None
        task = checkpoint = None
        # A receiver can have at most one current claim. A bound request takes precedence.
        if row["task"] is not None or (Path(self.network.project) / STATE_DIR / "state.sqlite").is_file():
            with Store(Path(self.network.project), read_only=True) as store:
                if store.collaboration:
                    store.db.execute("BEGIN")
                    project = Project(store)
                    participant = store.db.execute("""SELECT id FROM ru_participants
                        WHERE session=? AND root=? AND native=? AND role=? AND depth=?""",
                        (actor["session"], actor["root"], actor["native"], actor["role"], actor["depth"])).fetchone()
                    if participant:
                        assignment = (project.assignment(row["task"]) if row["task"] else store.db.execute(
                            "SELECT * FROM ru_assignments WHERE owner=?", (participant[0],)).fetchone())
                        if assignment is not None:
                            name = assignment["task"]
                            revision = project.revision(name)
                            require(not row["task"] or revision == row["task_revision"], "bound task revision changed")
                            require(assignment["owner"] in (None, participant[0]), "task belongs to another Agent")
                            task = {"id": name, "revision": revision}
                            if project.evidence.checkpoint_tip(name) is not None:
                                tip = project.evidence.restore({"task": name}, participant[0], task_revision=revision)
                                require("status" not in tip, "receiver checkpoint is stale")
                                checkpoint = {"revision": tip["revision"], "digest": fingerprint(tip)}
                    require(row["task"] is None or task is not None, "bound receiver task cannot be verified")
        require(row["task"] is None or task is not None, "bound receiver task cannot be verified")
        binding = {"goal": goal, "task": task, "checkpoint": checkpoint}
        if goal is None and task is None:
            binding["request"] = [row["id"], row["revision"]]
        return binding

    def reserve(self, actor, policy, mode, request, source, *, max_cost=None, seconds=TURN_RESERVATION, journal=None):
        online = mode == "online"
        detached = mode == "detached"
        row = self.offered(actor, request, online=online, detached=detached)
        if online:
            require(policy["enabled"] and row["revision"] == 1 and row["id"] > policy["floor"] and self.db.execute(
                "SELECT 1 FROM deliveries WHERE actor=? AND event=? AND ack IS NULL", (actor["id"], row["id"])).fetchone(),
                "online request is disabled, already notified, or acknowledged")
        now = time.time()
        self.db.execute("""UPDATE receiver_runs SET state='declined',reason='receiver reservation expired before admission'
            WHERE actor=? AND state='reserved' AND deadline<=?""", (actor["id"], now))
        step = self.step(actor, row, source)
        digest = fingerprint([actor["id"], step])
        if online:
            # Coalesce already committed offers. Inbox delivery and acknowledgment remain independent.
            self.db.execute("UPDATE receiver_policy SET floor=? WHERE actor=?", (self.floor(actor["id"]), actor["id"]))
        if self.db.execute("SELECT 1 FROM receiver_runs WHERE actor=? AND step=? AND state IN ('reserved','admitted','completed','unconfirmed')",
                           (actor["id"], digest)).fetchone():
            return {"status": "duplicate_step", "reason": "this receiver step already has a scheduler", "step": digest}
        if self.db.execute("SELECT 1 FROM receiver_runs WHERE actor=? AND deadline>? AND state IN ('reserved','admitted')",
                           (actor["id"], now)).fetchone():
            return {"status": "busy", "reason": "another receiver continuation is in progress"}
        run = uuid4().hex
        binding = {"source": source, "step": step, "runtime": policy["runtime"], "native": actor["native"], "journal": journal}
        self.db.execute("""INSERT INTO receiver_runs(id,actor,request,revision,mode,step,binding,state,created,deadline,max_cost)
            VALUES(?,?,?,?,?,?,?,'reserved',?,?,?)""", (run, actor["id"], row["id"], row["revision"], mode, digest,
            json_text(binding), now, now + seconds, max_cost))
        return {"status": "reserved", "run": run, "request": row["id"], "revision": row["revision"], "step": digest}

    def run_row(self, run, *, mode=None, actor=None):
        require(self.available(), "no receiver continuation is authorized")
        row = self.db.execute("SELECT * FROM receiver_runs WHERE id=?", (token(run),)).fetchone()
        require(row is not None and (actor is None or row["actor"] == actor) and
                (mode is None or row["mode"] == mode), "receiver continuation is unavailable")
        peer = self.network.actor(row["actor"])
        require(peer["project"] == self.network.project_id, "receiver continuation belongs to another checkout")
        return row, peer

    def recheck(self, reservation, actor, *, source=None):
        detached = reservation["mode"] == "detached"
        binding = json.loads(reservation["binding"])
        policy = self.policy(actor["id"])
        require(reservation["deadline"] > time.time(), "receiver continuation authorization expired")
        require(policy and policy["runtime"] == binding["runtime"] and actor["native"] == binding["native"],
                "receiver attachment changed")
        require(reservation["mode"] != "online" or policy["enabled"], "online wake was disabled")
        if detached:
            require(not policy["runtime"] and policy["source"] and json.loads(policy["source"]) == binding["source"],
                    "exact detached receiver source changed")
            require(journal_stamp(binding["source"], actor, self.network.project) == binding["journal"],
                    "original receiver journal changed during detached work")
        else:
            require(source == binding["source"], "native receiver branch, goal or model changed")
        row = self.offered(actor, reservation["request"], online=reservation["mode"] == "online", detached=detached)
        if reservation["mode"] == "online":
            require(self.db.execute("SELECT 1 FROM deliveries WHERE actor=? AND event=? AND ack IS NULL",
                                    (actor["id"], row["id"])).fetchone(), "network request was already acknowledged")
        require(reservation["revision"] == row["revision"] and self.step(actor, row, binding["source"]) == binding["step"],
                "request revision, receiver task or checkpoint changed")
        return row

    def settle(self, row, state, reason=None, reply=None):
        self.db.execute("UPDATE receiver_runs SET state=?,reason=?,reply=? WHERE id=?", (state, reason, reply, row["id"]))
        return {"status": state, "request": row["request"], "revision": row["revision"], "step": row["step"],
                **({"reason": reason} if reason else {}), **({"reply": reply} if reply else {})}

    def native(self, actor, action, data):
        require(actor["role"] == "main", "online wake requires the local main receiver")
        name = actor["id"]
        fields = {"attach": "source", "detach": "source", "status": "", "enable": "enabled source",
                  "candidate": "", "reserve": "mode request source", "confirm": "run source", "settle": "run reason"}
        require(action in fields, "unknown native continuation operation")
        keys(data, f"runtime {fields[action]}", "native continuation")
        runtime = fingerprint(token(data.get("runtime")))
        if action == "attach":
            self.ensure()
            self.db.execute("""INSERT INTO receiver_policy(actor,floor,runtime,source) VALUES(?,?,?,?)
                ON CONFLICT(actor) DO UPDATE SET floor=excluded.floor,runtime=excluded.runtime,source=excluded.source""",
                (name, self.floor(name), runtime, json_text(native_source(data.get("source")))))
            return self.panel(name)
        policy = self.policy(name)
        require(policy and policy["runtime"] == runtime, "receiver attachment changed")
        if action in ("detach", "enable"):
            source = json_text(native_source(data.get("source")))
            if action == "detach":
                self.db.execute("UPDATE receiver_policy SET source=?,runtime=NULL WHERE actor=?", (source, name))
            else:
                enabled = data.get("enabled")
                require(type(enabled) is bool, "choose an explicit online wake preference")
                floor = self.floor(name) if enabled and not policy["enabled"] else policy["floor"]
                self.db.execute("UPDATE receiver_policy SET enabled=?,floor=?,source=? WHERE actor=?", (enabled, floor, source, name))
            return self.panel(name)
        if action == "status":
            return self.panel(name)
        if action == "candidate":
            return self.candidates(actor, policy)
        if action == "reserve":
            mode = data.get("mode")
            require(mode in ("manual", "online"), "invalid local continuation mode")
            return self.reserve(actor, policy, mode, data.get("request"), native_source(data.get("source")))
        row, _peer = self.run_row(data.get("run"), actor=name)
        require(row["mode"] in ("online", "manual"), "continuation belongs to the detached worker")
        if action == "confirm":
            require(row["state"] == "reserved", "receiver continuation was already used")
            self.recheck(row, actor, source=native_source(data.get("source")))
            return self.settle(row, "admitted")
        if row["state"] == "reserved":
            reason = clean_label(data.get("reason"), 240) or "native prompt did not reach the model boundary"
            return self.settle(row, "declined", reason)
        if row["state"] == "admitted":
            return self.settle(row, "completed")
        return {"status": row["state"]}

    def worker(self, action, data):
        keys(data, "run", "detached worker")
        row, actor = self.run_row(data.get("run"), mode="detached")
        require(action in ("prepare", "confirm") and row["state"] == "reserved", "detached authorization was already used")
        request = self.recheck(row, actor)
        if action == "confirm":
            return self.settle(row, "admitted")
        binding = json.loads(row["binding"])
        released = {"id": request["id"], "revision": request["revision"], **json.loads(request["document"]),
                    "evidence": json.loads(request["pins"])}
        return {"status": "ready", "deadline": row["deadline"], "max_cost": row["max_cost"],
                "source": {key: binding["source"][key] for key in ("model", "effort")} | {"session": actor["session"]},
                "request": released}

    def finish_worker(self, run, answer=None, reason=None):
        with self.network.transaction(write=True):
            row, actor = self.run_row(run, mode="detached")
            if row["state"] in ("completed", "declined", "unconfirmed"):
                return {"status": row["state"], "step": row["step"], "request": row["request"],
                        "revision": row["revision"], "reason": row["reason"], "reply": row["reply"]}
            if reason:
                return self.settle(row, "unconfirmed" if row["state"] == "admitted" else "declined", reason)
            require(row["state"] == "admitted", "detached worker did not reach the model boundary")
            try:
                request = self.recheck(row, actor)
            except TaskError as error:
                return self.settle(row, "unconfirmed", str(error))
            sender = self.network.actor(request["sender"])
            reply = self.network.write_message(actor["id"], [sender["id"]], "Bounded detached response. " + answer,
                                               topic="handoff", request=request["id"], team=request["team"],
                                               pins=json.loads(request["pins"]))
            return self.settle(row, "completed", reply=reply)


def launch_environment(network):
    root = network.path.parent
    base = Path(__file__).resolve().parents[3]
    launcher = base / "research_ultra.py"
    require(base.parent == root / "versions" and launcher.is_file(),
            "detached resume requires the verified installed Research Ultra launcher")
    module = importlib.util.spec_from_file_location("research_ultra", launcher)
    driver = importlib.util.module_from_spec(module)
    module.loader.exec_module(driver)
    try:
        state = driver.state_at(root, recover=False)
        active, _manifest = driver.verified_release(root, state["active"])
        require(active == base, "installed release changed before detached resume")
        # Obtain the exact native binary and isolated profile from the verified launcher.
        argv, env = driver.invocation(root, state, ["--no-tools"], control_center=False, project_tools=False,
                                      observatory=False)
        return argv[:-1], env, driver.profile(root)
    except (driver.ReleaseError, subprocess.SubprocessError) as error:
        raise TaskError("installed launcher, exact OMP version or private profile could not be verified") from error


def journal_stamp(source, peer, project):
    journal = Path(source["journal"])
    require(journal.is_absolute() and journal == journal.resolve() and journal.is_file() and journal.suffix == ".jsonl",
            "receiver journal is unavailable or redirected")
    with journal.open("rb") as stream:
        stat = os.fstat(stream.fileno())
        require(stat.st_nlink == 1, "receiver journal has multiple paths")
        head = stream.readline(8193)
        require(len(head) <= 8192 and head.endswith(b"\n"), "receiver journal header could not be verified")
        header = json.loads(head)
        if header.get("type") == "title":
            header_line = stream.readline(8193)
            require(len(header_line) <= 8192 and header_line.endswith(b"\n"), "receiver journal header could not be verified")
            header = json.loads(header_line)
            head += header_line
        stream.seek(max(0, stat.st_size - 65_536))
        tail = stream.read(65_537)
        stream.seek(max(0, stat.st_size - 65_536))
        require(len(tail) <= 65_536 and tail.endswith(b"\n") and stream.read(len(tail)) == tail,
                "receiver journal tail could not be verified")
        require(stat.st_mtime_ns == os.fstat(stream.fileno()).st_mtime_ns, "receiver journal changed during verification")
    cwd = Path(header.get("cwd", ""))
    require(header.get("type") == "session" and header.get("id") == peer["session"] and
            cwd.is_absolute() and Path(os.path.normcase(str(cwd.resolve(strict=True)))).is_relative_to(Path(project)),
            "receiver journal identity or checkout changed")
    tip = json.loads(tail.splitlines()[-1])
    require(tip.get("id") == source["leaf"], "receiver journal is no longer at the saved branch tip")
    return [str(stat.st_size), str(stat.st_mtime_ns), sha256(head + tail).hexdigest()]


def require_unheld(peer, argv, env):
    try:
        probe = subprocess.run([argv[0], "session", "lease", "--json", "--", peer["session"]], env=env,
                               stdin=subprocess.DEVNULL, capture_output=True, timeout=5, check=True)
        leases = json.loads(probe.stdout)
    except (OSError, ValueError, subprocess.SubprocessError) as error:
        raise TaskError("native receiver ownership could not be verified") from error
    require(leases == {"held": [], "unknown": []}, "native receiver is held or its ownership could not be verified")


def verify_source(source, peer, project, profile, argv, env):
    require(source.get("journal") and source.get("leaf") and source.get("model") and source.get("effort"),
            "the exact saved receiver journal, branch or model is unavailable")
    require(Path(source["journal"]).is_relative_to(profile / "sessions"), "receiver journal is outside the selected native profile")
    require_unheld(peer, argv, env)
    return journal_stamp(source, peer, project)


def bounded_worker(command, project, env, seconds):
    deadline = time.monotonic() + seconds
    result = Queue(maxsize=1)
    prefix = RESULT_PREFIX.encode("ascii")
    with subprocess.Popen(command, cwd=project, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                          stderr=subprocess.DEVNULL) as process:
        def receive():
            frames = []
            for line in process.stdout:
                if line.startswith(prefix) and len(frames) < 2:
                    frames.append(line[len(prefix):])
                    if len(frames) == 1:
                        result.put(frames)
            if not frames:
                result.put(frames)

        reader = Thread(target=receive, daemon=True)
        reader.start()
        try:
            frames = result.get(timeout=max(0, deadline - time.monotonic()))
            process.stdin.close()
            process.wait(timeout=max(0, deadline - time.monotonic()))
            reader.join(timeout=max(0, deadline - time.monotonic()))
            require(not reader.is_alive() and len(frames) == 1, "bounded receiver did not produce a verified result")
            frame = json.loads(frames[0])
            require(type(frame) is dict, "bounded receiver returned an invalid result")
            return process.returncode, frame
        except Empty as error:
            raise subprocess.TimeoutExpired(command, seconds) from error
        finally:
            if process.poll() is None:
                process.kill()
                process.wait()
            reader.join()


def resume(network, session, request, max_cost, max_time):
    max_cost = cost_limit(max_cost)
    max_time = bounded_int(max_time, 1, 600, "detached seconds")
    require(isinstance(session, str) and re.fullmatch(r"[\w-]{1,80}", session, re.ASCII), "choose an exact native receiver session ID")
    service = Continuations(network)
    with network.transaction():
        peer = network.db.execute("SELECT * FROM actors WHERE project=? AND session=? AND role='main'",
                                  (network.project_id, session)).fetchone()
        require(peer is not None, "exact main receiver is unavailable in this checkout")
        policy = service.policy(peer["id"])
        require(policy and policy["source"] and not policy["runtime"], "receiver must have recorded a detached source at a clean session exit")
        source = json.loads(policy["source"])
        service.offered(peer, request, detached=True)
    argv, env, profile = launch_environment(network)
    stamp = verify_source(source, peer, network.project, profile, argv, env)
    with network.transaction(write=True):
        current = service.policy(peer["id"])
        require(current is not None and dict(current) == dict(policy), "receiver attachment changed")
        reserved = service.reserve(peer, current, "detached", request, source, max_cost=max_cost, seconds=max_time, journal=stamp)
    if reserved["status"] != "reserved":
        return reserved
    run = reserved["run"]
    entry = Path(__file__).with_name("research_network_runtime.ts")
    checkout = str(Path(network.project).resolve(strict=True))
    env.update(OMP_RU_CONTINUATION_RUN=run, OMP_RU_PROJECT_ROOT=checkout, OMP_RU_TASK_PYTHON=sys.executable,
               OMP_RU_TASK_DRIVER=str(Path(__file__).with_name("tasks.py")), OMP_RU_NETWORK_DB=str(network.path))
    if network.knowledge:
        env["OMP_RU_KNOWLEDGE_DB"] = str(network.knowledge)
    # The parent keeps RPC stdin open for the worker's lifetime and sends no prompt.
    command = [*argv, "--mode=rpc", "--no-ui", "--no-session", "--no-extensions", "--no-title",
               "--no-skills", "--no-rules", "--no-context-files", "--no-lsp", "--no-judge", "--no-spotlight", "--offline",
               "--model", source["model"], "--thinking", source["effort"], "--max-cost", max_cost, "--max-time", str(max_time),
               "--trusted-extension", str(entry)]
    try:
        code, frame = bounded_worker(command, checkout, env, max_time)
        require(frame.get("run") == run, "bounded receiver result did not match its authorization")
        if frame.get("status") == "declined":
            reason = frame.get("reason")
            require(isinstance(reason, str) and 0 < len(reason) <= 240, "bounded receiver declined")
            return service.finish_worker(run, reason=reason)
        answer = frame.get("answer")
        require(code == 0 and frame.get("status") == "answered" and isinstance(answer, str) and
                0 < len(answer) <= 5600 and answer.strip() and all(c.isprintable() or c in "\n\r\t" for c in answer),
                "bounded receiver answer unavailable or over its reply limit")
        require_unheld(peer, argv, env)
        return service.finish_worker(run, answer=answer)
    except subprocess.TimeoutExpired:
        return service.finish_worker(run, reason="detached time limit elapsed")
    except (OSError, sqlite3.Error, TypeError, ValueError) as error:
        reason = str(error) if isinstance(error, TaskError) else "detached receiver outcome could not be verified"
        return service.finish_worker(run, reason=reason)
