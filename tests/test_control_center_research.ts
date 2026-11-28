import { Database } from "bun:sqlite";
import { afterEach, expect, test } from "bun:test";
import type { SessionEntry } from "@oh-my-pi/pi-coding-agent";
import { createHash } from "node:crypto";
import { mkdirSync, mkdtempSync, realpathSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { conversationBrowser } from "../assets/agent/research-ultra/control_center_conversations";
import { language, setLanguage } from "../assets/agent/research-ultra/control_center_i18n";
import { journalProjection } from "../assets/agent/research-ultra/control_center_journal";
import { researchEvidence, type ResearchEvidence } from "../assets/agent/research-ultra/control_center_research";
import { alias, filterEvents, taskEvents, type Observation } from "../assets/agent/research-ultra/control_center_observation";

const roots: string[] = [];
afterEach(() => { for (const root of roots.splice(0)) rmSync(root, { recursive: true, force: true }); });
const main = "a".repeat(24), peer = "b".repeat(24), nested = "c".repeat(24), other = "d".repeat(24), unrelated = "e".repeat(24);
const session = "native-root", work = "  推导 Δ 界。\nPreserve  both controls.  ";
const protectedValue = "PROTECTED-FIXTURE";
const t0 = 1_800_000_000;

interface LedgerFixture {
	db: Database;
	root: string;
	path: string;
	addEvent: (seq: number, name: string, task: string | null, data: object | null) => void;
}

function fixture(scope: "scheduler" | "old" | "new"): LedgerFixture {
	const base = mkdtempSync(join(tmpdir(), "ru-ledger-"));
	roots.push(base);
	const checkout = join(base, "研究🔍");
	mkdirSync(join(checkout, ".ru-tasks"), { recursive: true });
	const root = realpathSync(checkout), path = join(root, ".ru-tasks", "state.sqlite");
	const db = new Database(path);
	db.exec(`PRAGMA user_version=1;
		CREATE TABLE settings(key TEXT PRIMARY KEY,data TEXT NOT NULL);
		CREATE TABLE tasks(id TEXT PRIMARY KEY,spec TEXT NOT NULL,digest TEXT NOT NULL,state TEXT NOT NULL,result TEXT);
		CREATE TABLE gates(task TEXT NOT NULL,kind TEXT NOT NULL,data TEXT NOT NULL,PRIMARY KEY(task,kind));
		CREATE TABLE events(seq INTEGER PRIMARY KEY,at REAL NOT NULL,task TEXT,name TEXT NOT NULL,data TEXT NOT NULL);`);
	if (scope !== "scheduler") {
		const normalized = process.platform === "win32" ? root.toLowerCase().replace(/\//g, "\\") : root;
		const ascii = JSON.stringify(normalized).split("").map(c => c.charCodeAt(0) < 127 ? c : `\\u${c.charCodeAt(0).toString(16).padStart(4, "0")}`).join("");
		const key = createHash("sha256").update(ascii).digest("hex");
		db.run("INSERT INTO settings VALUES('collaboration_v1',?)", [JSON.stringify(key)]);
		db.exec(`CREATE TABLE ru_participants(id TEXT PRIMARY KEY,session TEXT NOT NULL,root TEXT NOT NULL,native TEXT NOT NULL,
			parent TEXT,depth INTEGER NOT NULL,role TEXT NOT NULL,UNIQUE(root,native));
			CREATE TABLE ru_assignments(task TEXT PRIMARY KEY,work TEXT NOT NULL UNIQUE,owner TEXT,fence INTEGER NOT NULL DEFAULT 0,
				bindings TEXT,result TEXT${scope === "old" ? "" : ",work_json TEXT"});
			CREATE TABLE ru_messages(id INTEGER PRIMARY KEY,sender TEXT NOT NULL,request TEXT NOT NULL,task TEXT,body TEXT NOT NULL,
				priority INTEGER NOT NULL,scope TEXT NOT NULL,reply_to INTEGER,UNIQUE(sender,request));
			CREATE TABLE ru_delivery(message INTEGER NOT NULL,recipient TEXT NOT NULL,ack REAL,PRIMARY KEY(message,recipient));
			CREATE TABLE ru_task_evidence(task TEXT NOT NULL,record TEXT NOT NULL,version INTEGER NOT NULL,PRIMARY KEY(task,record));
			CREATE TABLE ru_evidence(record TEXT NOT NULL,version INTEGER NOT NULL,body TEXT NOT NULL,current INTEGER NOT NULL,PRIMARY KEY(record,version));`);
	}
	const addEvent = (seq: number, name: string, task: string | null, data: object | null) => {
		db.run("INSERT INTO events VALUES(?,?,?,?,?)", [seq, t0 + seq, task, name, JSON.stringify(data)]);
	};
	return { db, root, path, addEvent };
}

function participants(db: Database) {
	for (const row of [[main, session, session, "Main", null, 0, "main"], [peer, "peer-session", session, "0-Rebase", main, 1, "research-challenger"],
		[nested, "nested-session", session, "0.0-Solve", peer, 2, "research-collaborator"], [other, "other", "other", "Other", null, 0, "main"],
		[unrelated, "outside", "outside", "Outside", null, 0, "main"]] as const) {
		db.run("INSERT INTO ru_participants VALUES(?,?,?,?,?,?,?)", [...row]);
	}
}

function projectMail(source: LedgerFixture, id: number, sender: string, route: string, recipients: readonly string[],
	options: { body?: string; replyTo?: number; task?: string; ack?: number; priority?: number } = {}) {
	const { db, addEvent } = source;
	const priority = options.priority ?? 0;
	db.run("INSERT INTO ru_messages VALUES(?,?,?,?,?,?,?,?)", [id, sender, `request-${id}`, options.task ?? null, options.body ?? "A recorded message.", priority, route, options.replyTo ?? null]);
	for (const recipient of recipients) db.run("INSERT INTO ru_delivery VALUES(?,?,?)", [id, recipient, options.ack ?? null]);
	addEvent(id, "message_committed", options.task ?? null, { actor: sender, message: id, priority, recipient_count: recipients.length });
}

function journalReceipt(tag: string, native: string, operation: "inbox" | "send", body: object, actor?: string): Observation {
	const name = operation === "inbox" ? "research_lookup" : "research_project";
	const timestamp = new Date((t0 + 16) * 1000).toISOString();
	const entries = [
		{ type: "message", id: "call", parentId: null, timestamp, message: { role: "assistant", content: [
			{ type: "toolCall", id: "mail", name, arguments: { operation } },
		] } },
		{ type: "message", id: "response", parentId: "call", timestamp, message: { role: "toolResult", toolName: name, toolCallId: "mail", isError: false,
			content: [{ type: "text", text: JSON.stringify(body) }] } },
	] as unknown as SessionEntry[];
	return journalProjection(entries, tag, { actor, actorSession: alias("native", native) }).events.find(event => event.kind === "communication" && event.level === "executed")!;
}

function englishBrowser(research: ResearchEvidence, events: readonly Observation[]) {
	const prior = language();
	setLanguage("en");
	try { return conversationBrowser(research, events); }
	finally { setLanguage(prior); }
}

function ready(path: string, root: string, native = session) {
	const evidence = researchEvidence(path, root, native);
	if (evidence.state !== "ready") throw new Error(`Expected readable fixture, got ${evidence.state}`);
	return evidence.value;
}

test("scheduler-only ledger never promotes collaboration events and refuses a mismatched checkout", () => {
	const { db, root, path, addEvent } = fixture("scheduler");
	addEvent(1, "registered", "scheduler-task", null);
	addEvent(2, "message_committed", "scheduler-task", { actor: main, body: protectedValue });
	db.close();
	expect(ready(path, root)).toMatchObject({ scope: "scheduler", members: [], tasks: [], messages: [], events: [{ state: "registered" }] });
	expect(researchEvidence(path, join(root, "different"), session)).toEqual({ state: "unavailable" });
	const stale = new Database(path);
	stale.run("INSERT INTO settings VALUES('collaboration_v1',?)", [JSON.stringify("0".repeat(64))]);
	stale.close();
	expect(researchEvidence(path, root, session)).toEqual({ state: "unavailable" });
	expect(taskEvents(path, root)).toEqual({ state: "unavailable" });
});

test("an older assignment without work_json remains a scoped Todo and its history is bounded", () => {
	const { db, root, path, addEvent } = fixture("old");
	db.run("INSERT INTO tasks VALUES('legacy',?,'legacy-digest','queued',NULL)", [JSON.stringify({ title: "Legacy item", kind: "research-agent", deps: [] })]);
	db.run("INSERT INTO ru_assignments(task,work) VALUES('legacy','work-hash')");
	addEvent(1, "registered", "legacy", null);
	for (let n = 2; n <= 388; n++) addEvent(n, "blocked", null, { reason: "capacity" });
	db.close();
	const output = ready(path, root);
	expect(output).toMatchObject({ scope: "project", capped: true, tasks: [{ id: "legacy", work: null, owner: null, fence: 0, history: [], historyCapped: true }] });
	expect(output.events.length).toBeLessThan(388);
});

test("same-root board preserves nested attribution and scoped mail body disclosure", () => {
	const { db, root, path, addEvent } = fixture("new");
	participants(db);
	db.run("INSERT INTO tasks VALUES('prior',?,'p','succeeded',NULL)", [JSON.stringify({ title: "Prior", kind: "external", deps: [] })]);
	db.run("INSERT INTO tasks VALUES('todo',?,'t','claimed',NULL)", [JSON.stringify({ title: "定理", kind: "research-agent", parent: "prior",
		deps: [{ task: "prior", require: "artifact", path: protectedValue }], inputs: { [protectedValue]: protectedValue } })]);
	db.run("INSERT INTO ru_assignments(task,work,owner,fence,work_json) VALUES('todo','work-hash',?,3,?)", [nested, JSON.stringify(work)]);
	addEvent(1, "registered", "todo", null);
	addEvent(2, "research_task_defined", "todo", { actor: main });
	addEvent(3, "research_task_transfer", "todo", { actor: peer, owner: nested, fence: 3, state: "claimed" });
	const mails = [
		{ id: 1, sender: peer, route: nested, body: protectedValue, to: [nested] },
		{ id: 2, sender: nested, route: main, body: "Current calibration uses millimetres.", to: [main] },
		{ id: 3, sender: peer, route: "team", body: "Main is a team recipient.", to: [main, nested] },
		{ id: 4, sender: other, route: "project", body: "Main is an authorized project recipient.", to: [main, peer, nested, unrelated] },
		{ id: 5, sender: peer, route: "subscribers", body: protectedValue, to: [nested, other] },
		{ id: 6, sender: peer, route: nested, body: "  Released counterexample.\n原文  ", to: [nested] },
		{ id: 7, sender: other, route: unrelated, body: protectedValue, to: [unrelated] },
	];
	for (const mail of mails) {
		db.run("INSERT INTO ru_messages VALUES(?,?,?,'todo',?,0,?,NULL)", [mail.id, mail.sender, `request-${mail.id}`, mail.body, mail.route]);
		for (const to of mail.to) db.run("INSERT INTO ru_delivery VALUES(?,?,?)", [mail.id, to, mail.id === 2 ? t0 + 10 : null]);
		addEvent(3 + mail.id, "message_committed", "todo", { actor: mail.sender, message: mail.id, priority: 0, recipient_count: mail.to.length });
	}
	db.exec("CREATE TABLE ru_message_meta(message INTEGER PRIMARY KEY, topic TEXT, visibility TEXT NOT NULL, at REAL NOT NULL)");
	db.run("INSERT INTO ru_message_meta VALUES(6,'falsification','operator',?),(7,'review','operator',?)", [t0 + 9, t0 + 10]);
	addEvent(11, "messages_acknowledged", null, { actor: main, messages: [2] });
	db.close();
	const output = ready(path, root);
	expect(output.team).toMatchObject({ maxDepth: 2, branches: [[main, peer, nested]] });
	expect(output.members.map(member => member.id)).toEqual([main, peer, nested]);
	expect(output.members[2]?.task).toBe("todo");
	const item = output.tasks.find(task => task.id === "todo");
	expect(item).toMatchObject({ title: "定理", work, owner: nested, fence: 3, parent: "prior", deps: [{ task: "prior", require: "artifact" }] });
	expect(item?.history[0]).toMatchObject({ actor: peer, tree: true, state: "research_task_transfer", related: [nested] });
	expect(item?.history[0]?.current).toBeUndefined();
	expect(output.messages.map(message => [message.id, message.route])).toEqual([[6, "direct"], [5, "subscribers"], [4, "project"], [3, "team"], [2, "direct"], [1, "direct"]]);
	expect(output.messages.find(message => message.id === 6)).toMatchObject({ body: "  Released counterexample.\n原文  ", topic: "falsification", sender: peer });
	expect(output.events.some(event => event.state === "message_read")).toBe(false);
	expect(output.messages.find(message => message.id === 2)).toMatchObject({ body: mails[1]!.body, committed: { seq: 5, at: (t0 + 5) * 1000 },
		deliveries: [{ recipient: main, ackAt: (t0 + 10) * 1000, ackSequence: 11 }] });
	expect(output.events.find(event => event.state === "message_committed" && event.link === "mail:2")?.raw).toEqual([mails[1]!.body]);
	expect(output.messages.find(message => message.id === 1)?.body).toBeUndefined();
	expect(output.messages.find(message => message.id === 5)?.deliveries.map(item => item.recipient)).toEqual([nested]);
	expect(JSON.stringify(output)).not.toContain(protectedValue);
	expect(ready(path, root, "Native-root")).toMatchObject({ members: [], messages: [] });
});

test("mailbox retention filters routes before its cap and retains old scoped audit events", () => {
	const fixtureDb = fixture("old");
	const { db, root, path, addEvent } = fixtureDb;
	db.transaction(() => {
		participants(db);
		projectMail(fixtureDb, 1, peer, main, [main], { ack: t0 + 2, body: "Keep millimetres." });
		addEvent(2, "messages_acknowledged", null, { actor: main, messages: [1] });
		for (let n = 3; n <= 410; n++) projectMail(fixtureDb, n, other, unrelated, [unrelated], { body: protectedValue });
	})();
	const scoped = ready(path, root);
	expect(scoped).toMatchObject({ capped: true, messagesCapped: false, messages: [{ id: 1, body: "Keep millimetres.",
		committed: { seq: 1, at: (t0 + 1) * 1000 }, deliveries: [{ recipient: main, ackAt: (t0 + 2) * 1000, ackSequence: 2 }] }] });
	expect(scoped.events.filter(event => event.kind === "communication").map(event => event.id)).toEqual(["t:2", "t:1", "mail:1:delivery"]);
	expect(JSON.stringify(scoped)).not.toContain(protectedValue);
	db.transaction(() => {
		for (let n = 411; n <= 506; n++) projectMail(fixtureDb, n, main, peer, [peer], { replyTo: n === 506 ? 1 : undefined });
	})();
	db.close();
	const capped = ready(path, root);
	expect(capped.messagesCapped).toBe(true);
	expect(capped.messages.map(message => message.id)).toEqual(Array.from({ length: 96 }, (_, i) => 506 - i));
	expect(capped.messages[0]).toMatchObject({ replyTo: 1, replyArchived: true });
	expect(englishBrowser(capped, []).rows.find(row => row.id === "message:506")?.detail?.[0]?.rows.some(row => row.text.includes("Reply to #1 · outside retained messages"))).toBe(true);
});

test("conversations group exact participants and join inbox results by exact message and recipient", () => {
	const fixtureDb = fixture("new");
	const { db, root, path, addEvent } = fixtureDb;
	participants(db);
	const glyph = "👩🏽‍🔬", original = "  " + glyph.repeat(100) + "\nKeep exact tail.  ";
	const task = "proof";
	projectMail(fixtureDb, 1, peer, main, [main], { body: original, task, ack: t0 + 15 });
	projectMail(fixtureDb, 2, main, peer, [peer], { replyTo: 1, task });
	projectMail(fixtureDb, 3, peer, "team", [main, nested], { task });
	projectMail(fixtureDb, 4, nested, "team", [main, peer], { task });
	projectMail(fixtureDb, 5, peer, "team", [main], { task });
	projectMail(fixtureDb, 6, other, main, [main]);
	projectMail(fixtureDb, 7, unrelated, main, [main]);
	projectMail(fixtureDb, 8, other, unrelated, [unrelated], { body: protectedValue });
	projectMail(fixtureDb, 9, other, main, [main], { replyTo: 8 });
	projectMail(fixtureDb, 10, peer, nested, [nested], { body: protectedValue, task });
	projectMail(fixtureDb, 11, other, nested, [nested], { body: protectedValue });
	projectMail(fixtureDb, 12, peer, "subscribers", [main, nested, other], { task });
	projectMail(fixtureDb, 13, peer, "subscribers", [main, nested, unrelated], { task });
	db.exec("CREATE TABLE ru_message_meta(message INTEGER PRIMARY KEY, topic TEXT, visibility TEXT NOT NULL, at REAL NOT NULL)");
	db.run("INSERT INTO ru_message_meta VALUES(1,'falsification','private',?)", [t0 + 1]);
	addEvent(14, "message_committed", task, { actor: main, message: 1, priority: 0, recipient_count: 1 });
	addEvent(15, "messages_acknowledged", null, { actor: main, messages: [1, 10] });
	db.close();
	const output = ready(path, root);
	expect(output.messages.find(message => message.id === 9)).toMatchObject({ replyArchived: true, replyTo: undefined });
	expect(output.events.find(event => event.id === "t:15")?.related).toEqual(["mail:1", task]);
	expect(output.events.find(event => event.link === "mail:10" && event.state === "message_committed")?.raw).toBeUndefined();
	expect(output.events.find(event => event.link === "mail:11" && event.state === "message_committed")?.actor).toBeUndefined();

	const inbox = (tag: string, native: string, ids: number[], actor?: string) => journalReceipt(tag, native, "inbox",
		{ messages: ids.map(id => {
			const item = output.messages.find(message => message.id === id);
			return { id, task: item?.task ?? null, sender: item?.sender ?? other, body: item?.body ?? protectedValue };
		}), more: false }, actor);
	const mainInbox = inbox("main-inbox", session, [1, 4, 8]);
	const wrongRecipient = inbox("wrong-recipient", "peer-session", [1, 10]);
	const nestedInbox = inbox("nested-inbox", "nested-session", [10]);
	const conflictingActor = inbox("conflicting-actor", "nested-session", [10], main);
	const wrongReference = { ...mainInbox, id: "wrong-reference", related: ["#1\n", "#01", "mail:1"] };
	const rawEvent: Observation = { ...mainInbox, id: "raw-event", source: "live", raw: [protectedValue], details: [protectedValue] };
	const view = englishBrowser(output, [...output.events, mainInbox, wrongRecipient, nestedInbox, conflictingActor, wrongReference, rawEvent]);
	const rows = new Map(view.rows.map(row => [row.id, row]));
	const first = rows.get("message:1")!;
	expect(first).toMatchObject({ task, agent: peer, timeline: "id:t:1" });
	expect(first.label).toContain("0-Rebase → Main");
	expect(first.subtitle?.endsWith("  " + glyph.repeat(94) + "…")).toBe(true);
	expect(first.subtitle).toContain("Topic falsification");
	expect(first.detail?.[1]?.rows).toEqual([{ text: original, raw: true }]);
	expect(first.detail?.[2]?.rows.some(row => row.text.includes("Mailbox acknowledgment recorded · Main") && row.text.endsWith("t:15"))).toBe(true);
	expect(first.detail?.[2]?.rows.filter(row => row.text.includes("Inbox page returned")).map(row => row.text.split(" · ").at(-1))).toEqual([mainInbox.id]);
	expect(first.detail?.[2]?.rows.at(-1)?.text).toBe("Human reading is unknown.");
	expect(rows.get("message:2")?.parent).toBe(first.parent);
	expect(rows.get("message:2")?.detail?.[0]?.rows.some(row => row.text === "Reply to #1")).toBe(true);
	expect(rows.get("message:3")?.parent).toBe(rows.get("message:4")?.parent);
	expect(rows.get("message:3")?.parent).not.toBe(rows.get("message:5")?.parent);
	expect(rows.get("message:6")?.parent).not.toBe(rows.get("message:7")?.parent);
	expect(rows.get("message:6")?.label).toContain("Unknown actor → Main");
	expect(rows.get("message:9")?.detail?.[0]?.rows.at(-1)?.text).toBe("Explicit reply target unavailable in this view");
	expect(rows.get("message:12")?.parent).not.toBe(rows.get("message:13")?.parent);
	expect(rows.get("message:10")?.detail?.[2]?.rows.filter(row => row.text.includes("Inbox page returned")).map(row => row.text.split(" · ").at(-1))).toEqual([nestedInbox.id]);
	expect(rows.get("message:11")?.parent).toBe("communication:diagnostics");
	expect(rows.get("communication:diagnostics")?.initialOpen).toBeUndefined();
	for (const id of [mainInbox.id, wrongRecipient.id, conflictingActor.id, wrongReference.id, rawEvent.id, "t:14"]) {
		expect(rows.get(`observation:${id}`)).toMatchObject({ parent: "communication:diagnostics", timeline: `id:${id}` });
	}
	expect(rows.has(`observation:${nestedInbox.id}`)).toBe(false);
	expect(rows.get(`edge:${peer}:${main}`)?.subtitle).toBe("5 recorded deliveries");
	expect(rows.get(`edge:${main}:${peer}`)?.subtitle).toBe("1 recorded deliveries");
	expect(rows.has(`pending:message:1:${main}`)).toBe(false);
	expect(rows.get(`pending:message:10:${nested}`)).toMatchObject({ task, agent: nested, parent: "communication:unacknowledged" });
	expect(rows.has("reply:1")).toBe(false);
	expect(rows.get("reply:2")?.task).toBe(task);
	expect(JSON.stringify(view)).not.toContain(protectedValue);
	const ambiguous = { ...output, members: output.members.map(member => member.id === peer ? { ...member, nativeSession: alias("native", session) } : member) };
	expect(englishBrowser(ambiguous, [mainInbox]).rows.some(row => row.id === `observation:${mainInbox.id}`)).toBe(true);
});

test("native mailbox pointer outcomes require exact sender attribution and leave mailbox receipts independent", () => {
	const fixtureDb = fixture("old");
	const { db, root, path } = fixtureDb;
	participants(db);
	projectMail(fixtureDb, 1, peer, main, [main], { priority: 2 });
	projectMail(fixtureDb, 2, peer, nested, [nested], { priority: 2, body: protectedValue });
	projectMail(fixtureDb, 3, main, peer, [peer], { priority: 2 });
	db.close();
	const output = ready(path, root);
	const legacy = journalReceipt("legacy", "peer-session", "send", { message: 1, duplicate: false, recipients: [main], live: true });
	const woken = journalReceipt("admitted", "peer-session", "send", { message: 2, duplicate: false, recipients: [nested], live: true, wake: "woken" });
	const wrongSender = journalReceipt("wrong-author", "nested-session", "send", { message: 2, duplicate: false, recipients: [nested], live: true, wake: "injected" });
	const contradiction = journalReceipt("conflicting-outcome", "peer-session", "send", { message: 2, duplicate: false, live: false, wake: "woken" });
	const duplicate = journalReceipt("duplicate-send", "peer-session", "send", { message: 2, duplicate: true, live: true, wake: "woken" });
	const failed = journalReceipt("failed-pointer", session, "send", { message: 3, duplicate: false, recipients: [peer], live: false, wake: "failed" });
	expect(legacy.wake).toBe("accepted");
	expect(woken).toMatchObject({ state: "sent", wake: "woken" });
	expect(woken.details).toContain("Native mailbox pointer accepted · woken");
	expect(contradiction.wake).toBeUndefined();
	expect(duplicate.wake).toBeUndefined();
	const view = englishBrowser(output, [...output.events, legacy, woken, wrongSender, contradiction, duplicate, failed]);
	const rows = new Map(view.rows.map(row => [row.id, row]));
	const transport = rows.get("message:2")?.detail?.[2]?.rows.filter(row => row.text.startsWith("Native mailbox pointer"));
	expect(transport?.map(row => row.text.split(" · ").at(-1))).toEqual([woken.id]);
	expect(rows.get("message:3")?.detail?.[2]?.rows.some(row => row.text.startsWith("Native mailbox pointer outcome · failed"))).toBe(true);
	expect(rows.get(`pending:message:2:${nested}`)).toBeDefined();
	expect(rows.get("reply:2")).toBeDefined();
	expect(rows.get(`observation:${wrongSender.id}`)?.parent).toBe("communication:diagnostics");
	expect(rows.get(`observation:${woken.id}`)).toBeUndefined();
	expect(JSON.stringify(view)).not.toContain(protectedValue);
});

test("mail citations require visible bodies, exact frozen references, and a public seal scope", () => {
	const fixtureDb = fixture("new");
	const { db, root, path } = fixtureDb;
	participants(db);
	db.exec(`CREATE TABLE ru_questions(id TEXT PRIMARY KEY,body TEXT NOT NULL,parent TEXT);
		CREATE TABLE ru_experiments(id TEXT PRIMARY KEY,body TEXT NOT NULL,digest TEXT NOT NULL,question TEXT NOT NULL,task TEXT NOT NULL UNIQUE,parent TEXT,alpha INTEGER NOT NULL);
		CREATE TABLE ru_message_refs(message INTEGER PRIMARY KEY,refs TEXT NOT NULL);
		CREATE TABLE ru_message_meta(message INTEGER PRIMARY KEY,topic TEXT,visibility TEXT NOT NULL,at REAL NOT NULL);`);
	const protocol = "1".repeat(64), task = "run", body = "Public measurement with exact references.";
	db.run("INSERT INTO tasks VALUES(?,?,'test-digest','queued',NULL)", [task, JSON.stringify({ title: "Run", kind: "command", deps: [] })]);
	db.run("INSERT INTO ru_questions VALUES('rank',?,NULL)", [JSON.stringify({ question: "Which rule holds?", scope: "Rank families", family: "rank", alphaPpm: 50000,
		hypotheses: { increase: { mechanism: "linear", conditions: "same support", falsifier: "rank drops", risk: "ordinary" } } })]);
	db.run("INSERT INTO ru_experiments VALUES('rank-test','{}',?,'rank',?,NULL,0)", [protocol, task]);
	db.exec("INSERT INTO ru_evidence VALUES('measurement',2,'{}',0),('measurement',3,'{}',1),('private-measurement',1,'{}',1)");
	projectMail(fixtureDb, 1, peer, main, [main], { body, task });
	projectMail(fixtureDb, 2, peer, nested, [nested], { body: protectedValue, task });
	projectMail(fixtureDb, 3, peer, main, [main], { body: protectedValue, task });
	projectMail(fixtureDb, 4, main, peer, [peer], { body: "Legacy task-scoped message.", task });
	projectMail(fixtureDb, 5, main, peer, [peer], { body: "General coordination." });
	projectMail(fixtureDb, 6, peer, nested, [nested], { body, task });
	projectMail(fixtureDb, 7, main, peer, [peer], { body: "Taskless cited message." });
	projectMail(fixtureDb, 8, peer, main, [main], { body: "Reply in a cited thread.", replyTo: 7 });
	projectMail(fixtureDb, 9, peer, main, [main], { body: "Reply in an uncited thread.", replyTo: 5 });
	projectMail(fixtureDb, 10, main, peer, [peer], { body: "Reply to the reply in a cited thread.", replyTo: 8 });
	db.run("INSERT INTO ru_message_meta VALUES(1,'evidence_request','private',?),(6,'experiment_result','operator',?)", [t0 + 1, t0 + 6]);
	const refs = { evidence: [["measurement", 2]], science: { question: "rank", hypothesis: "increase", experiment: "rank-test", protocol } };
	db.run("INSERT INTO ru_message_refs VALUES(1,?),(2,?),(3,?),(6,?),(7,?)", [JSON.stringify(refs), JSON.stringify({ evidence: [["private-measurement", 1]] }),
		JSON.stringify({ science: { experiment: "rank-test", protocol: "2".repeat(64) } }), JSON.stringify(refs), JSON.stringify({ evidence: refs.evidence })]);
	const output = ready(path, root);
	expect(output.messages.filter(message => message.topic).map(message => [message.id, message.topic]))
		.toEqual([[6, "experiment_result"], [1, "evidence_request"]]);
	expect(output.messages.find(message => message.id === 1)?.refs).toEqual({ evidence: [{ id: "measurement", version: 2 }], science: refs.science });
	expect(output.messages.find(message => message.id === 6)?.refs?.science).toEqual(refs.science);
	const view = englishBrowser(output, output.events);
	const citations = view.rows.find(row => row.id === "message:1")?.detail?.find(section => section.title === "Exact citations");
	expect(citations?.rows.map(row => row.text)).toEqual(["Evidence · measurement@2", "Question · rank", "Hypothesis · increase", "Experiment · rank-test", `Protocol digest · ${protocol}`]);
	expect(JSON.stringify(view)).not.toContain("private-measurement");
	expect(JSON.stringify(output)).not.toContain(protectedValue);
	expect(output.messages.find(message => message.id === 3)?.body).toBeUndefined();
	db.exec(`UPDATE ru_experiments SET body='{"custodian":{}}' WHERE id='rank-test'`);
	db.close();
	const sealed = ready(path, root);
	expect(sealed.messages.flatMap(message => message.body ? [message.body] : [])).toEqual(["Reply in an uncited thread.", "General coordination."]);
	expect(sealed.messages.some(message => message.refs)).toBe(false);
	expect(sealed.events.flatMap(event => event.raw ?? [])).toEqual(["Reply in an uncited thread.", "General coordination."]);
});

test("registered reviews and knowledge bind to actual task scope without review material", () => {
	const { db, root, path, addEvent } = fixture("new");
	db.exec(`CREATE TABLE ru_questions(id TEXT PRIMARY KEY,body TEXT NOT NULL,parent TEXT);
		CREATE TABLE ru_experiments(id TEXT PRIMARY KEY,body TEXT NOT NULL,digest TEXT NOT NULL,question TEXT NOT NULL,task TEXT NOT NULL UNIQUE,parent TEXT,alpha INTEGER NOT NULL);
		CREATE TABLE ru_harness_episodes(id TEXT PRIMARY KEY,family TEXT NOT NULL,cue TEXT NOT NULL,context TEXT NOT NULL,source TEXT,parent TEXT);
		CREATE TABLE ru_harness_arms(episode TEXT NOT NULL,lane TEXT NOT NULL,task TEXT NOT NULL,component TEXT NOT NULL,note TEXT NOT NULL,spec TEXT NOT NULL,PRIMARY KEY(episode,lane));
		CREATE TABLE ru_harness_acquisitions(episode TEXT PRIMARY KEY,refs TEXT NOT NULL);`);
	const digest = "1".repeat(64);
	db.run("INSERT INTO tasks VALUES('run',?,'task-digest','succeeded',NULL)", [JSON.stringify({ title: "Run", kind: "command", deps: [] })]);
	db.run("INSERT INTO tasks VALUES('baseline',?,'baseline-digest','succeeded',NULL)", [JSON.stringify({ title: "Baseline", kind: "command", deps: [] })]);
	db.run("INSERT INTO ru_questions VALUES('rank',?,NULL)", [JSON.stringify({ question: "Which rule holds?", scope: "Rank families", family: "rank", alphaPpm: 50000,
		hypotheses: { increase: { mechanism: "linear", conditions: "same support", falsifier: "rank drops", risk: "ordinary" } } })]);
	db.run("INSERT INTO ru_experiments VALUES('rank-test',?,?,'rank','run',NULL,0)", [JSON.stringify({ custodian: { path: protectedValue }, signature: protectedValue }), digest]);
	db.run("INSERT INTO gates VALUES('run','acceptance',?)", [JSON.stringify({ revision: 3, at: t0 + 3, science_protocol: digest, path: protectedValue })]);
	db.run("INSERT INTO ru_evidence VALUES('local-revision',2,?,1)", [JSON.stringify({ shared: [protectedValue, "method-card", 4, protectedValue], path: protectedValue })]);
	db.run("INSERT INTO ru_task_evidence VALUES('run','local-revision',2)");
	db.run("INSERT INTO ru_harness_episodes VALUES('round','family','cue','Fixed inputs',NULL,NULL)");
	db.run("INSERT INTO ru_harness_arms VALUES('round','reference','baseline','baseline',?,'baseline-digest')", [protectedValue]);
	db.run("INSERT INTO ru_harness_acquisitions VALUES('round',?)", [JSON.stringify([["local-revision", 2]])]);
	addEvent(1, "knowledge_linked", null, { evidence: "local-revision", version: 2, item: "method-card", source_version: 4 });
	addEvent(2, "science_experiment_registered", "run", { question: "rank", experiment: "rank-test", protocol: digest });
	addEvent(3, "gate_attested", "run", { kind: "acceptance", sha256: protectedValue });
	db.close();
	const output = ready(path, root);
	expect(output.questions).toMatchObject([{ id: "rank", hypotheses: [{ id: "increase", mechanism: "linear" }] }]);
	expect(output.experiments).toMatchObject([{ id: "rank-test", assessment: "acceptance_recorded", reviews: [{ revision: 3, protocol: true }] }]);
	expect(output.harness).toMatchObject([{ id: "round", arms: [{ lane: "reference", state: "succeeded" }], acquisitions: [{ id: "local-revision", version: 2 }] }]);
	expect(output.knowledge).toMatchObject([{ id: "local-revision", item: "method-card", sourceVersion: 4, tasks: [{ id: "run", state: "succeeded" }] }]);
	expect(JSON.stringify(output)).not.toContain(protectedValue);
});

test("a message links the same-actor decision request and checks its durable effect", () => {
	const f = fixture("new");
	const { db, addEvent, path, root } = f;
	participants(db);
	const original = "  Exact evidence.\nBoth controls matter.  ", answer = "The comparison fails.";
	projectMail(f, 1, peer, main, [main], { task: "proof", body: original });
	projectMail(f, 4, main, peer, [peer], { task: "proof", replyTo: 1, body: answer });
	projectMail(f, 6, peer, main, [main], { task: "sample", body: "Citation attached." });
	projectMail(f, 7, peer, main, [main], { task: "sample" });
	db.exec("CREATE TABLE ru_message_refs(message INTEGER PRIMARY KEY,refs TEXT NOT NULL)");
	db.run("INSERT INTO ru_evidence VALUES('control',1,'{}',0),('control',2,'{}',1)");
	db.run("INSERT INTO ru_message_refs VALUES(6,?)", [JSON.stringify({ evidence: [["control", 2]] })]);
	db.run("INSERT INTO tasks VALUES('sample',?,'sample','queued',NULL),('follow',?,'follow','queued',NULL)",
		[JSON.stringify({ kind: "research-agent" }), JSON.stringify({ kind: "research-agent", parent: "sample" })]);
	addEvent(10, "research_task_defined", "follow", { actor: main });
	db.close();
	const output = ready(path, root);
	type Step = { key: string; tool: string; operation: string; data: object; body: object; start: number; end: number; model?: string; parentId?: string };
	const lookup = "research_lookup", project = "research_project";
	const read = { key: "exact", tool: lookup, operation: "inbox", data: { message: 1 }, start: 2, end: 2.1,
		body: { message: { id: 1, sender: peer, task: "proof", event: 1, body: original } } };
	const send = { key: "reply", tool: project, operation: "send", data: { task: "proof", replyTo: 1, to: peer, text: answer },
		body: { message: 4, duplicate: false, recipients: [peer] }, start: 3, end: 4.1 };
	const summary = { key: "summary", tool: lookup, operation: "inbox", data: { mode: "summary", task: "sample" }, start: 7, end: 7.1,
		body: { messages: [{ id: 6, sender: peer, task: "sample", event: 6, preview: protectedValue }], more: false } };
	const packet = { key: "packet", tool: lookup, operation: "packet", data: { evidence: [["control", 2]] }, start: 8, end: 8.1,
		body: { status: "ready", call: "packet", records: [{ id: "control", version: 2, text: protectedValue }] } };
	const define = { key: "define", tool: project, operation: "define", data: { tasks: [{ id: "follow", parent: "sample", work: protectedValue }] },
		body: { registered: ["follow"] }, start: 9, end: 10.1, model: "gpt-6.2-astra" };
	const t = (seconds: number) => new Date((t0 + seconds) * 1000).toISOString();
	const usage = { input: 10, cacheRead: 30, cacheWrite: 2, output: 5, totalTokens: 47 };
	function journal(steps: Step[], native = session, actor?: string) {
		const entries = steps.flatMap(({ key, tool, operation, data, body, start, end, model, parentId }, i) => [
			{ id: `${key}:ask`, parentId: parentId ?? (i ? `${steps[i - 1]!.key}:result` : null), type: "message", timestamp: t(start),
				message: { role: "assistant", stopReason: "toolUse", model: model ?? "gpt-6.2-sol", provider: "pixel", usage,
					content: [{ type: "toolCall", name: tool, id: key, arguments: { operation, data } }] } },
			{ id: `${key}:tool-start`, parentId: `${key}:ask`, type: "custom", customType: "tool_execution_start",
				timestamp: t(start), data: { toolName: tool, toolCallId: key } },
			{ id: `${key}:result`, parentId: `${key}:tool-start`, type: "message", timestamp: t(end),
				message: { role: "toolResult", toolName: tool, toolCallId: key, isError: false,
					content: [{ type: "text", text: JSON.stringify(body) }] } },
		]);
		return journalProjection(entries as unknown as SessionEntry[], "journal", { actor, actorSession: alias("native", native) }).events;
	}
	const exactId = (entry: string) => `journal:${alias("e", entry)}`;
	const inline = journal([read, send]);
	const withPacket = journal([summary, packet, define]);
	const messages = (events: readonly Observation[], research = output) => new Map(englishBrowser(research, [...research.events, ...events]).rows.map(row => [row.id, row]));
	const rows = messages([...inline, ...withPacket]);
	for (const [id, key, recorded, model] of [[1, "reply", inline, "Sol"], [6, "define", withPacket, "Astra"]] as const) {
		const row = rows.get(`message:${id}`);
		const exact = exactId(`${key}:ask`);
		expect(row?.timeline).toBe(`id:${exact}`);
		expect(filterEvents(recorded, { since: 0, currentOnly: false, query: row?.timeline ?? "" })).toMatchObject([{ id: exact, kind: "model", model }]);
	}
	const inlineText = JSON.stringify(rows.get("message:1")?.detail), packetText = JSON.stringify(rows.get("message:6")?.detail);
	for (const [entry, text] of [["exact:result", inlineText], ["reply:result", inlineText], ["summary:result", packetText],
		["packet:result", packetText], ["define:result", packetText]] as const) expect(text).toContain(exactId(entry));
	expect(inlineText).toContain("t:4");
	expect(packetText).toContain("t:10");
	expect(packetText).toContain("control@2");
	expect(packetText).toContain("47");
	expect(JSON.stringify(rows.get("message:6"))).not.toContain(protectedValue);
	expect(rows.get("message:1")?.parent).toBe(rows.get("message:4")?.parent);

	const staleVersion = { ...packet, data: { evidence: [["control", 1]] }, body: { ...packet.body, records: [{ id: "control", version: 1, text: protectedValue }] } };
	const ambiguousPage = { ...summary, body: { ...summary.body, messages: [...summary.body.messages,
		{ id: 7, sender: peer, task: "sample", event: 7, preview: protectedValue }] } };
	for (const [id, steps, native] of [
		[1, [read, { ...send, body: { ...send.body, duplicate: true } }], session],
		[1, [{ ...read, data: { message: 2 } }, send], session],
		[1, [{ ...read, body: { message: { ...read.body.message, event: 2 } } }, send], session],
		[1, [read, { ...send, parentId: "another-branch" }], session],
		[1, [read, { ...send, tool: lookup }], session],
		[1, [read, { ...send, data: { ...send.data, text: protectedValue } }], session],
		[1, [read, send], "peer-session"],
		[1, [read, send], "outside"],
		[6, [summary, staleVersion, define], session],
		[6, [summary, { ...packet, body: { ...packet.body, call: "foreign-packet" } }, define], session],
		[6, [ambiguousPage, packet, define], session],
		[6, [summary, define], session],
	] as const) expect(messages(journal([...steps], native)).get(`message:${id}`)?.timeline).toBe(`id:t:${id}`);
	const staleChild = { ...output, tasks: output.tasks.map(task => task.id === "follow" ? { ...task, parent: "changed" } : task) };
	expect(messages(withPacket, staleChild).get("message:6")?.timeline).toBe("id:t:6");
	const staleCommit = { ...output, tasks: output.tasks.map(task => task.id === "follow"
		? { ...task, history: task.history.map(event => ({ ...event, at: (t0 + 8) * 1000 })) } : task) };
	expect(messages(withPacket, staleCommit).get("message:6")?.timeline).toBe("id:t:6");
	expect(messages(journal([read, send], session, peer)).get("message:1")?.timeline).toBe("id:t:1");
	const decision = inline.find(event => event.id === exactId("reply:ask"))!;
	expect(messages([...inline, { ...decision }]).get("message:1")?.timeline).toBe("id:t:1");
});
