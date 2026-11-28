import { Database } from "bun:sqlite";
import { afterEach, expect, test } from "bun:test";
import { createHash } from "node:crypto";
import { mkdirSync, mkdtempSync, realpathSync, rmSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { researchEvidence } from "../assets/agent/research-ultra/control_center_research";
import { taskEvents } from "../assets/agent/research-ultra/control_center_observation";

const roots: string[] = [];
afterEach(() => { for (const root of roots.splice(0)) rmSync(root, { recursive: true, force: true }); });
const main = "a".repeat(24), peer = "b".repeat(24), nested = "c".repeat(24), other = "d".repeat(24), unrelated = "e".repeat(24);
const session = "native-root", work = "  推导 Δ 界。\nPreserve  both controls.  ";
const protectedValue = "PROTECTED-FIXTURE";
const t0 = 1_800_000_000;

function fixture(scope: "scheduler" | "old" | "new") {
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

test("same-root board preserves nested attribution and only a main route supplies mail body", () => {
	const { db, root, path, addEvent } = fixture("new");
	for (const row of [[main, session, session, "Main", null, 0, "main"], [peer, "peer-session", session, "0-Rebase", main, 1, "research-challenger"],
		[nested, "nested-session", session, "0.0-Solve", peer, 2, "research-collaborator"], [other, "other", "other", "Other", null, 0, "main"],
		[unrelated, "outside", "outside", "Outside", null, 0, "main"]] as const) {
		db.run("INSERT INTO ru_participants VALUES(?,?,?,?,?,?,?)", [...row]);
	}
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
