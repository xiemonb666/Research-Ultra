"""Authorized research mail references and durable lifecycle notices."""

import json
from itertools import islice

from scientific_discovery import Discovery
from task_protocol import COLLAB_SCOPE, DIGEST, bindings, bounded_int, fingerprint, ident, json_text, keys, require, wall

MAX_ID = 2**53 - 1
PREVIEW_LIMIT = 160
COMMITTED_MESSAGE_ID = "json_extract(CASE WHEN json_valid(data) THEN data END,'$.message')"
MESSAGE_EVENT_INDEX = (f"CREATE INDEX IF NOT EXISTS ru_message_event ON events({COMMITTED_MESSAGE_ID}) "
                       "WHERE name='message_committed'")
# Exact lookup also works on older ledgers before any write installs the indexes.
MESSAGE_EVENT = f"""SELECT seq FROM events WHERE name='message_committed' AND {COMMITTED_MESSAGE_ID}=m.id
    AND task IS m.task AND json_extract(CASE WHEN json_valid(data) THEN data END,'$.actor')=m.sender
    ORDER BY seq LIMIT 1"""

REFERENCE_SCHEMA = """CREATE TABLE IF NOT EXISTS ru_message_refs(
    message INTEGER PRIMARY KEY REFERENCES ru_messages(id), refs TEXT NOT NULL)"""
NOTICE_SCHEMA = (
    """CREATE TABLE IF NOT EXISTS ru_mail_notices(
        id INTEGER PRIMARY KEY, event INTEGER NOT NULL REFERENCES events(seq),
        task TEXT NOT NULL REFERENCES tasks(id), recipient TEXT NOT NULL REFERENCES ru_participants(id),
        kind TEXT NOT NULL, scope TEXT NOT NULL CHECK(scope IN ('claim','offer','subscription')),
        revision INTEGER NOT NULL, fence INTEGER, detail TEXT NOT NULL, ack REAL,
        UNIQUE(event,task,kind,recipient))""",
    "CREATE INDEX IF NOT EXISTS ru_mail_notice_inbox ON ru_mail_notices(recipient,id) WHERE ack IS NULL",
    "CREATE INDEX IF NOT EXISTS ru_mail_notice_thread ON ru_mail_notices(recipient,kind,task,fence,id)",
)
TERMINAL = frozenset(("succeeded", "failed", "timeout", "interrupted", "uncertain", "invalid_evidence", "launch_failed"))
COMPLETION_NOTICES = frozenset(("task_completed", "experiment_completed"))
NOTICE_KINDS = COMPLETION_NOTICES | {"task_transferred", "dependency_released", "evidence_withdrawn", "review_failed"}


def inbox_bounds(args, before, after):
    require(before not in args or after not in args, f"select {before} or {after}, not both")
    return (bounded_int(args[before], 1, MAX_ID, before) if before in args else None,
            bounded_int(args[after], 0, MAX_ID, after) if after in args else None)


def message_refs(args):
    """Normalize exact citations for a send-key comparison without resolving mutable heads."""
    result = {}
    if "evidence" in args:
        raw = args["evidence"]
        require(isinstance(raw, list) and len(raw) <= 12, "cite up to 12 exact evidence versions")
        refs = set()
        for ref in raw:
            require(isinstance(ref, list) and len(ref) == 2, "evidence reference must be [id, version]")
            refs.add((ident(ref[0]), bounded_int(ref[1], 1, 2**31 - 1, "evidence version")))
        if refs:
            result["evidence"] = [list(ref) for ref in sorted(refs)]
    if "science" in args:
        raw = args["science"]
        keys(raw, "question hypothesis experiment protocol", "message science reference")
        require("question" in raw or "experiment" in raw, "cite a question or an exact experiment protocol")
        require(("experiment" in raw) == ("protocol" in raw), "cite the experiment and its frozen protocol together")
        science = {key: ident(value) for key, value in raw.items() if key != "protocol"}
        if "protocol" in raw:
            protocol = raw["protocol"]
            require(isinstance(protocol, str) and DIGEST.fullmatch(protocol), "expected a frozen experiment protocol digest")
            science["protocol"] = protocol
        result["science"] = science
    return result


class Mail:
    """A mailbox operation inside the caller's ledger snapshot and authenticated participant scope."""

    def __init__(self, store):
        self.store = store
        self.db = store.db
        self.discovery = Discovery(store)
        self.tables = {}
        self.evidence = {}
        self.withdrawals = {}
        self.revisions = {}
        self.rows = None
        self.excluded = None
        self.inventory = None

    def has(self, table):
        if table not in self.tables:
            self.tables[table] = self.db.execute("SELECT 1 FROM sqlite_schema WHERE type='table' AND name=?",
                                                 (table,)).fetchone() is not None
        return self.tables[table]

    def tasks(self):
        if self.rows is None:
            self.rows = self.store.tasks()
        return self.rows

    def seals(self):
        if self.inventory is None:
            self.inventory = self.discovery.sealed_inventory()
        return self.inventory

    def public_task(self, task):
        if task is None:
            return True
        if self.excluded is None:
            inventory = self.seals()
            self.excluded = self.discovery.development_exclusions(self.tasks(), inventory=inventory) if inventory[0] else set()
        return task not in self.excluded

    def public_evidence(self, record, version):
        ref = record, version
        if ref not in self.evidence:
            row = self.db.execute("SELECT body FROM ru_evidence WHERE record=? AND version=?", ref).fetchone()
            public = row is not None
            _, paths, digests = self.seals()
            if public and (paths or digests):
                body = json.loads(row[0])
                public = (not self.discovery.protects(body.get("path"), body.get("sha256"), paths, digests)
                          and all(self.public_evidence(*dep) for dep in body["requires"]))
            self.evidence[ref] = public
        return self.evidence[ref]

    def public_refs(self, refs):
        if not all(self.public_evidence(*ref) for ref in refs.get("evidence", ())):
            return False
        if not (science := refs.get("science")):
            return True
        if not self.discovery.ready():
            return False
        question = science.get("question")
        if "experiment" in science:
            node = self.db.execute("SELECT task,digest,question FROM ru_experiments WHERE id=?", (science["experiment"],)).fetchone()
            if (node is None or node["digest"] != science["protocol"] or not self.public_task(node["task"])
                    or question is not None and node["question"] != question):
                return False
            question = node["question"]
        row = self.db.execute("SELECT body FROM ru_questions WHERE id=?", (question,)).fetchone()
        return row is not None and ("hypothesis" not in science or science["hypothesis"] in json.loads(row[0])["hypotheses"])

    def validate_refs(self, task, refs):
        require(self.public_task(task), "protected research threads cannot use project mail")
        require(self.public_refs(refs), "message references are unavailable in this project mailbox")

    def refs(self, message):
        if self.has("ru_message_refs"):
            row = self.db.execute("SELECT refs FROM ru_message_refs WHERE message=?", (message,)).fetchone()
            if row:
                return json.loads(row[0])
        return {}

    def save_refs(self, message, refs):
        if refs:
            require(self.db.in_transaction, "message references require the send transaction")
            if not self.has("ru_message_refs"):
                self.db.execute(REFERENCE_SCHEMA)
                self.tables["ru_message_refs"] = True
            self.db.execute("INSERT INTO ru_message_refs VALUES(?,?)", (message, json_text(refs)))

    def _public_ancestry(self, parent):
        if parent is None or not self.seals()[0]:
            return True
        # A task or citation can become protected after a reply is sent.
        has_refs = self.has("ru_message_refs")
        refs = "r.refs" if has_refs else "NULL AS refs"
        join = " LEFT JOIN ru_message_refs r ON r.message=c.id" if has_refs else ""
        ancestors = self.db.execute(f"""WITH RECURSIVE chain(id,task,reply_to) AS (
            SELECT id,task,reply_to FROM ru_messages WHERE id=? UNION ALL
            SELECT m.id,m.task,m.reply_to FROM ru_messages m JOIN chain c ON m.id=c.reply_to AND m.id<c.id)
            SELECT c.task,{refs} FROM chain c{join}""", (parent,))
        return all(self.public_task(row["task"]) and (row["refs"] is None or self.public_refs(json.loads(row["refs"])))
                   for row in ancestors)

    def _conversation_message(self, actor, message, task):
        row = self.db.execute("""SELECT id,task,sender,reply_to FROM ru_messages m WHERE id=? AND
            (sender=? OR EXISTS(SELECT 1 FROM ru_delivery d WHERE d.message=m.id AND d.recipient=?))""",
                              (message, actor, actor)).fetchone()
        if (row is not None and (task is None or row["task"] == task) and self.public_task(row["task"])
                and self.public_refs(self.refs(message)) and self._public_ancestry(row["reply_to"])):
            return row

    def _reply_scope(self, actor, message, task):
        row = self._conversation_message(actor, message, task)
        if row is None or row["task"] != task:
            return None
        visibility = None
        if self.has("ru_message_meta"):
            visibility = self.db.execute("SELECT visibility FROM ru_message_meta WHERE message=?", (message,)).fetchone()
        audience = {item[0] for item in self.db.execute("SELECT recipient FROM ru_delivery WHERE message=?", (message,))}
        audience.add(row["sender"])
        return audience, bool(visibility and visibility[0] == "operator")

    def reply_scope(self, actor, message, task):
        scope = self._reply_scope(actor, message, task)
        require(scope is not None, "reply does not belong to this conversation")
        return scope

    @staticmethod
    def validate_reply(scope, recipients, visibility):
        if scope is not None:
            audience, operator = scope
            require(audience.issuperset(recipients), "reply recipients must belong to the original message audience")
            require(visibility != "operator" or operator, "replies cannot extend operator visibility")

    def _messages(self, actor, *, message=None, task=None, reply_to=None, before=None, after=None,
                  newest=False, view=None, event_after=None):
        params = []
        if reply_to is not None:
            anchor = self._conversation_message(actor, reply_to, task)
            if anchor is None:
                return
            task = anchor["task"]
        fields = "m.id,m.task,m.reply_to"
        meta_join = ""
        if view is not None:
            body = f"substr(m.body,1,{PREVIEW_LIMIT + 1}) AS body" if view == "summary" else "m.body"
            fields += f",m.sender,m.priority,{body}"
            if self.has("ru_message_meta"):
                meta_join = " LEFT JOIN ru_message_meta meta ON meta.message=m.id"
                fields += ",meta.topic,meta.visibility"
        if view in ("full", "summary") or event_after is not None:
            fields += f",({MESSAGE_EVENT}) AS event"
        clauses = ["d.recipient=?"]
        params.append(actor)
        if message is None:
            clauses.append("d.ack IS NULL")
        else:
            clauses.append("m.id=?")
            params.append(message)
        if task is not None or reply_to is not None:
            clauses.append("m.task IS ?")
            params.append(task)
        for value, clause in ((before, "m.id<?"), (after, "m.id>?"), (event_after, "event>?")):
            if value is not None:
                clauses.append(clause)
                params.append(value)
        if reply_to is not None:
            # Walk back only from candidate deliveries. Every link must belong to this audience and task.
            clauses.append("""m.id<>? AND EXISTS(WITH RECURSIVE parents(id,reply_to) AS (
                SELECT m.id,m.reply_to UNION ALL
                SELECT p.id,p.reply_to FROM parents a JOIN ru_messages p ON p.id=a.reply_to AND p.id<a.id
                WHERE a.id<>? AND p.task IS m.task AND (p.sender=d.recipient OR EXISTS(
                    SELECT 1 FROM ru_delivery rd WHERE rd.message=p.id AND rd.recipient=d.recipient)))
                SELECT 1 FROM parents WHERE id=?)""")
            params.extend((reply_to, reply_to, reply_to))
        if event_after is not None:
            order = "event,m.id"
        elif newest:
            order = "m.id DESC"
        else:
            order = "m.id" if after is not None else "m.priority DESC,m.id"
        where = " AND ".join(clauses)
        for row in self.db.execute(f"SELECT {fields} FROM ru_delivery d JOIN ru_messages m ON m.id=d.message"
                                   f"{meta_join} WHERE {where} ORDER BY {order}", params):
            if (self.public_task(row["task"]) and self.public_refs(refs := self.refs(row["id"]))
                    and self._public_ancestry(row["reply_to"])):
                yield row, refs

    def unread(self, actor):
        if actor is None:
            return 0
        count = self.db.execute("SELECT count(*) FROM ru_delivery WHERE recipient=? AND ack IS NULL", (actor,)).fetchone()[0]
        if count and (self.has("ru_message_refs") or self.seals()[0]):
            return sum(1 for _ in self._messages(actor))
        return count

    def tip(self, actor, *, include_subscriptions=False):
        item = next(self._messages(actor, newest=True), None)
        result = {"latest": item[0]["id"] if item else None}
        notice = next(self._notices(actor, newest=True, actionable=not include_subscriptions), None)
        if notice is not None:
            result["notice_latest"] = notice["id"]
        return result

    def _message_view(self, actor, row, refs, *, summary=False):
        item = dict(row)
        for key in ("topic", "visibility", "event"):
            if item.get(key) is None or key == "visibility" and item[key] == "private":
                item.pop(key, None)
        if item["reply_to"] is not None:
            parent = self._conversation_message(actor, item["reply_to"], item["task"])
            if parent is None or parent["task"] != item["task"]:
                item["reply_to"] = None
        if summary:
            body = item.pop("body")
            truncated = len(body) > PREVIEW_LIMIT
            preview = body[:PREVIEW_LIMIT - int(truncated)]
            item["preview"] = " ".join("".join(c if c.isprintable() else " " for c in preview).split()) + ("…" if truncated else "")
            return item
        return item | refs

    def inbox(self, actor, args):
        """List unread pages by retained IDs, or open one retained addressed item."""
        keys(args, "limit task replyTo mode before after noticeBefore noticeAfter message notice", "inbox")
        task = ident(args["task"]) if "task" in args else None
        reply_to = bounded_int(args["replyTo"], 1, MAX_ID, "message ID") if "replyTo" in args else None
        mode = args.get("mode", "full")
        require(mode in ("full", "summary"), "inbox mode must be full or summary")
        if "message" in args:
            keys(args, "message task replyTo mode", "exact inbox read")
            require(mode == "full", "exact inbox reads return the full message")
            message = bounded_int(args["message"], 1, MAX_ID, "message ID")
            item = next(self._messages(actor, message=message, task=task, reply_to=reply_to, view="full"), None)
            require(item is not None, "message is not addressed to this Agent in this scope")
            return {"message": self._message_view(actor, *item)}
        if "notice" in args:
            keys(args, "notice task mode", "exact inbox notice")
            require(mode == "full", "exact inbox reads return the full notice")
            notice = bounded_int(args["notice"], 1, MAX_ID, "notice ID")
            row = next(self._notices(actor, notice=notice, task=task), None)
            require(row is not None, "notice is not addressed to this Agent in this scope")
            return {"notice": self._notice_view(row)}

        limit = bounded_int(args.get("limit", 8), 1, 12, "inbox limit")
        legacy = args.keys() <= {"limit"}
        before, after = inbox_bounds(args, "before", "after")
        notice_before, notice_after = inbox_bounds(args, "noticeBefore", "noticeAfter")
        visible = list(islice(self._messages(actor, task=task, reply_to=reply_to, before=before, after=after,
                                             newest=not legacy and after is None, view="legacy" if legacy else mode), limit + 1))
        summary = mode == "summary"
        result = {"messages": [self._message_view(actor, row, refs, summary=summary) for row, refs in visible[:limit]],
                  "more": len(visible) > limit}
        if not legacy and result["more"]:
            result["next_before" if after is None else "next_after"] = visible[limit - 1][0]["id"]
        if reply_to is None:
            notices = list(islice(self._notices(actor, task=task, before=notice_before, after=notice_after,
                                               newest=not legacy and notice_after is None), limit + 1))
            if notices:
                more = len(notices) > limit
                result.update(notices=[self._notice_view(row, summary=summary) for row in notices[:limit]], notices_more=more)
                if not legacy and more:
                    result["notices_next_before" if notice_after is None else "notices_next_after"] = notices[limit - 1]["id"]
        return result

    def wait(self, actor, args):
        """Return the earliest matching commit, with an exclusive events.seq cursor."""
        keys(args, "task after replyTo kind", "mail wait")
        task = ident(args.get("task"))
        after = bounded_int(args.get("after", 0), 0, MAX_ID, "event sequence")
        reply_to = bounded_int(args["replyTo"], 1, MAX_ID, "message ID") if "replyTo" in args else None
        kind = args.get("kind")
        require(kind is None or isinstance(kind, str) and (kind in ("message", "notice") or kind in NOTICE_KINDS),
                "unknown mailbox event kind")
        message = None
        if kind is None or kind == "message":
            message = next(self._messages(actor, task=task, reply_to=reply_to, event_after=after), None)
        notice = None
        notice_kind = None if kind in (None, "notice") else kind
        if kind != "message" and reply_to is None:
            notice = next(self._notices(actor, task=task, event_after=after, kind=notice_kind), None)
        if message is None and notice is None:
            return {"status": "waiting"}
        message_event = message[0]["event"] if message is not None else None
        notice_event = notice["event"] if notice is not None else None
        event = min(seq for seq in (message_event, notice_event) if seq is not None)
        at = self.db.execute("SELECT at FROM events WHERE seq=?", (event,)).fetchone()[0]
        result = {"status": "ready", "task": task, "event": event, "at": at}
        if event == message_event:
            result["messages"] = [message[0]["id"]]
        if event == notice_event:
            result["notices"] = [row["id"] for row in self._notices(actor, task=task, event=event, kind=notice_kind)]
        return result

    def ack(self, actor, args):
        keys(args, "messages notices", "mailbox acknowledgment")
        require(args, "select messages or notices to acknowledge")
        require(self.db.in_transaction, "mail acknowledgments require the write transaction")
        result = {"acked": []}
        for key, table, column in (("messages", "ru_delivery", "message"), ("notices", "ru_mail_notices", "id")):
            if key not in args:
                continue
            raw = args[key]
            require(isinstance(raw, list) and 0 < len(raw) <= 24, f"acknowledge 1..24 {key}")
            changed = []
            for item in dict.fromkeys(bounded_int(value, 1, MAX_ID, "mailbox ID") for value in raw):
                visible = self._messages(actor, message=item) if key == "messages" else self._notices(actor, notice=item)
                require(next(visible, None) is not None, "message is not addressed to this Agent" if key == "messages"
                        else "notice is not addressed to this Agent")
                if self.db.execute(f"UPDATE {table} SET ack=? WHERE {column}=? AND recipient=? AND ack IS NULL",
                                   (wall(), item, actor)).rowcount:
                    changed.append(item)
            result["acked" if key == "messages" else "notices_acked"] = changed
        if result["acked"]:
            self.store.event(None, "messages_acknowledged", {"actor": actor, "messages": result["acked"]})
        return result

    def revision(self, task):
        if task not in self.revisions:
            self.revisions[task] = (self.db.execute("SELECT coalesce(max(revision),1) FROM ru_todo_revisions WHERE task=?",
                                                    (task,)).fetchone()[0] if self.has("ru_todo_revisions") else 1)
        return self.revisions[task]

    def assignment(self, task):
        offer = (" LEFT JOIN ru_todo_assignees o ON o.task=a.task" if self.has("ru_todo_assignees") else "")
        return self.db.execute("SELECT a.owner,a.fence,t.state," + ("o.assignee" if offer else "NULL AS assignee") +
                               " FROM ru_assignments a JOIN tasks t ON t.id=a.task" + offer + " WHERE a.task=?", (task,)).fetchone()

    def consumers(self, record, version):
        """Propagate an unavailable exact version through the declared dependency graph."""
        ref = record, version
        if ref not in self.withdrawals:
            self.withdrawals[ref] = dict(self.db.execute("""WITH RECURSIVE
                direct(task) AS (SELECT b.task FROM ru_task_evidence b JOIN ru_evidence e USING(record,version)
                    WHERE b.record=? AND b.version=? AND e.current=0),
                affected(task) AS (SELECT task FROM direct UNION
                    SELECT t.id FROM tasks t JOIN json_each(t.spec,'$.deps') d
                    JOIN affected a ON a.task=json_extract(d.value,'$.task'))
                SELECT task, task IN (SELECT task FROM direct) FROM affected ORDER BY task""", ref))
        return self.withdrawals[ref]

    def _ready(self, task, gates):
        rows = self.tasks()
        return bindings(self.store, rows[task], rows, gates, authorize=False)[1] is None

    def _notice_current(self, row, gates):
        task, recipient, scope = row["task"], row["recipient"], row["scope"]
        if not self.public_task(task) or self.revision(task) != row["revision"]:
            return False
        if scope != "subscription":
            assignment = self.assignment(task)
            if assignment is None or assignment["fence"] != row["fence"]:
                return False
            if scope == "claim":
                if assignment["owner"] != recipient or assignment["state"] != "claimed":
                    return False
            elif assignment["owner"] is not None or assignment["assignee"] != recipient or assignment["state"] not in ("queued", "invalid_evidence"):
                return False
        elif self.db.execute("""SELECT 1 FROM ru_subscriptions s WHERE s.actor=? AND s.task=? AND NOT EXISTS(
                SELECT 1 FROM events e WHERE e.task=s.task AND e.name='mail_unsubscribe' AND e.seq>?
                AND json_extract(e.data,'$.actor')=s.actor)""", (recipient, task, row["event"])).fetchone() is None:
            return False
        kind, detail = row["kind"], json.loads(row["detail"])
        if kind == "dependency_released":
            return (assignment["state"] == "queued" and self.public_task(detail["dependency"])
                    and self._ready(task, gates))
        if kind in COMPLETION_NOTICES or kind == "review_failed":
            current = self.tasks()[task]
            state = "succeeded" if kind == "review_failed" else detail["state"]
            if (current["state"] != state or fingerprint(current["result"]) != detail["completion"]
                    or not self.public_refs(detail)):
                return False
            if kind == "review_failed":
                mark = gates.get((task, "evidence"))
                return mark is not None and mark.get("revision") == row["event"]
            return True
        if kind == "evidence_withdrawn":
            ref = detail["evidence"][0]
            direct = self.consumers(*ref).get(task)
            return direct is not None and (scope != "subscription" or direct) and self.public_evidence(*ref)
        return kind == "task_transferred"

    def _notices(self, actor, *, notice=None, task=None, kind=None, before=None, after=None, event=None,
                 event_after=None, newest=False, actionable=False):
        if not self.has("ru_mail_notices"):
            return
        clauses, params = ["n.recipient=?"], [actor]
        if notice is None:
            # Only a newer readiness edge at the same offer fence supersedes an earlier one.
            clauses.append("""n.ack IS NULL AND (n.kind<>'dependency_released' OR NOT EXISTS(
                SELECT 1 FROM ru_mail_notices newer WHERE newer.recipient=n.recipient AND newer.kind=n.kind
                AND newer.task=n.task AND newer.fence=n.fence AND newer.id>n.id))""")
        if actionable:
            clauses.append("n.scope IN ('claim','offer')")
        for value, clause in ((notice, "n.id=?"), (task, "n.task=?"), (kind, "n.kind=?"), (before, "n.id<?"),
                              (after, "n.id>?"), (event, "n.event=?"), (event_after, "n.event>?")):
            if value is not None:
                clauses.append(clause)
                params.append(value)
        if event_after is not None:
            clauses.append("EXISTS(SELECT 1 FROM events e WHERE e.seq=n.event)")
        order = "n.event,n.id" if event_after is not None else "n.id DESC" if newest else "n.id"
        where = " AND ".join(clauses)
        gates = None
        for row in self.db.execute(f"SELECT n.* FROM ru_mail_notices n WHERE {where} ORDER BY {order}", params):
            if gates is None and row["kind"] in ("dependency_released", "review_failed"):
                gates = self.store.gates()
            if self._notice_current(row, gates):
                yield row

    @staticmethod
    def _notice_view(row, *, summary=False):
        fields = {key: row[key] for key in ("id", "event", "task", "kind", "revision")}
        if row["fence"] is not None:
            fields["fence"] = row["fence"]
        return fields if summary else fields | json.loads(row["detail"])

    def _persist(self, event, task, recipient, kind, scope, detail, *, fence=None):
        if not self.has("ru_mail_notices"):
            for ddl in NOTICE_SCHEMA:
                self.db.execute(ddl)
            self.tables["ru_mail_notices"] = True
        self.db.execute("""INSERT INTO ru_mail_notices(event,task,recipient,kind,scope,revision,fence,detail)
            SELECT ?,?,id,?,?,?,?,? FROM ru_participants WHERE id=?
            AND role IN ('main','research-collaborator','research-challenger')
            ON CONFLICT(event,task,kind,recipient) DO NOTHING""",
                        (event, task, kind, scope, self.revision(task), fence, json_text(detail), recipient))

    def _subscribers(self, task):
        return (row[0] for row in self.db.execute("SELECT actor FROM ru_subscriptions WHERE task=? ORDER BY actor", (task,)))

    def _release_dependents(self, event, source, prior_gates=None, gate=None):
        if not self.has("ru_todo_assignees"):
            return
        offers = self.db.execute("""SELECT o.task,o.assignee,a.fence FROM ru_todo_assignees o
            JOIN ru_assignments a ON a.task=o.task JOIN tasks t ON t.id=o.task
            WHERE a.owner IS NULL AND t.state='queued' AND EXISTS(
                SELECT 1 FROM json_each(t.spec,'$.deps') d WHERE json_extract(d.value,'$.task')=?)
            ORDER BY o.task""", (source,)).fetchall()
        if not offers or not self.public_task(source):
            return
        gates = self.store.gates()
        detail = {"dependency": source}
        if gate is not None:
            detail["gate"] = gate
        for offer in offers:
            task = offer["task"]
            if (self.public_task(task) and self._ready(task, gates)
                    and (prior_gates is None or not self._ready(task, prior_gates))):
                self._persist(event, task, offer["assignee"], "dependency_released", "offer", detail, fence=offer["fence"])

    def _science(self, task):
        if self.discovery.ready():
            node = self.db.execute("SELECT id,digest,question FROM ru_experiments WHERE task=?", (task,)).fetchone()
            if node is not None:
                return {"question": node["question"], "experiment": node["id"], "protocol": node["digest"]}

    def _task_terminal(self, event, task, state, author):
        recipients = [recipient for recipient in self._subscribers(task) if recipient != author]
        if not recipients or not self.public_task(task):
            return
        row = self.db.execute("SELECT state,result FROM tasks WHERE id=?", (task,)).fetchone()
        if row["state"] != state:
            return
        detail = {"state": state, "completion": fingerprint(json.loads(row["result"]) if row["result"] else None)}
        science = self._science(task)
        kind = "task_completed"
        if science is not None:
            kind = "experiment_completed"
            detail["science"] = science
        for recipient in recipients:
            self._persist(event, task, recipient, kind, "subscription", detail)

    def _review_failed(self, event, task):
        if not self.public_task(task) or (science := self._science(task)) is None:
            return
        mark = self.db.execute("SELECT data FROM gates WHERE task=? AND kind='evidence'", (task,)).fetchone()
        if mark is None:
            return
        mark = json.loads(mark[0])
        if mark.get("revision") != event or mark.get("science_protocol") != science["protocol"]:
            return
        detail = {"state": "rejected", "gate": "evidence", "completion": mark["completion"], "science": science}
        for recipient in self._subscribers(task):
            self._persist(event, task, recipient, "review_failed", "subscription", detail)

    def _evidence_retired(self, event, record, version):
        consumers = self.consumers(record, version)
        if not consumers or not self.public_evidence(record, version):
            return
        detail = {"evidence": [[record, version]]}
        for task, direct in consumers.items():
            if not self.public_task(task):
                continue
            assignment = self.assignment(task)
            scoped = None
            if assignment:
                if assignment["state"] == "claimed" and assignment["owner"] is not None:
                    scoped, scope = assignment["owner"], "claim"
                elif assignment["owner"] is None and assignment["state"] in ("queued", "invalid_evidence"):
                    scoped, scope = assignment["assignee"], "offer"
                if scoped is not None:
                    self._persist(event, task, scoped, "evidence_withdrawn", scope, detail, fence=assignment["fence"])
            if direct:
                for recipient in self._subscribers(task):
                    if recipient != scoped:
                        self._persist(event, task, recipient, "evidence_withdrawn", "subscription", detail)


def record_notice(store, event, *, prior_gates=None):
    """Record against the authoritative event before its transaction commits.

    The producer calls immediately after its latest event and resulting writes. An older
    event cannot acquire a new audience on replay. Existing ledgers remain readable
    without migration, and historical events never create notices on a read path.
    """
    if not store.collaboration and store.setting(COLLAB_SCOPE) is None:
        return
    require(store.db.in_transaction, "lifecycle notices require the event transaction")
    row = store.db.execute("SELECT seq,task,name,data FROM events ORDER BY seq DESC LIMIT 1").fetchone()
    if row is None or row["seq"] != event:
        return
    task, name, data = row["task"], row["name"], json.loads(row["data"])
    mail = Mail(store)
    if name == "research_task_transfer":
        assignment = mail.assignment(task)
        if (assignment and assignment["state"] == "claimed" and mail.public_task(task) and assignment["owner"] is not None
                and assignment["owner"] == data["owner"] and assignment["fence"] == data["fence"]):
            mail._persist(event, task, assignment["owner"], "task_transferred", "claim", {}, fence=assignment["fence"])
    elif name == "evidence_retired":
        mail._evidence_retired(event, data["evidence"], data["version"])
    elif name in ("gate_attested", "gate_revoked") and prior_gates is not None:
        mail._release_dependents(event, task, prior_gates, data["kind"])
        if name == "gate_attested" and data["kind"] == "evidence":
            mail._review_failed(event, task)
    elif name in TERMINAL or name in ("research_task_finish", "research_task_cancel", "recovered_without_replay"):
        state = {"research_task_finish": "succeeded", "research_task_cancel": "interrupted",
                 "recovered_without_replay": "interrupted"}.get(name, name)
        mail._task_terminal(event, task, state, (data or {}).get("actor"))
        if state == "succeeded":
            mail._release_dependents(event, task)
