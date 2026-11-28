import { expect, test } from "bun:test";
import type { SessionEntry } from "@oh-my-pi/pi-coding-agent";
import { mkdirSync, mkdtempSync, realpathSync, rmSync, symlinkSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { journalProjection } from "../assets/agent/research-ultra/control_center_journal";
import { nativeEvidence } from "../assets/agent/research-ultra/control_center_native";
import { alias, DAY, sessionAlias } from "../assets/agent/research-ultra/control_center_observation";

const now = Date.UTC(2026, 10, 25, 12);
const timestamp = new Date(now).toISOString();
const secret = "PRIVATE-body-C:/private/source.txt";
const usage = { input: 10, output: 5, cacheRead: 30, cacheWrite: 2, totalTokens: 47, cost: { total: 0.002 } };

function call(id: string, name: string, args: object) {
	return { type: "toolCall", id, name, arguments: args };
}

function assistant(id: string, content: object[], parentId: string | null = null, at = timestamp) {
	return { type: "message", id, parentId, timestamp: at,
		message: { role: "assistant", provider: "pixel", model: "gpt-6.2-sol", stopReason: "toolUse", usage, content } };
}

function result(id: string, toolCallId: string, toolName: string, body: object, details?: object, isError = false) {
	return { type: "message", id, timestamp, message: { role: "toolResult", toolCallId, toolName, isError, details,
		content: [{ type: "text", text: JSON.stringify(body) }] } };
}

function jsonl(path: string, ...entries: object[]) {
	writeFileSync(path, [{ type: "session", id: "native-session", timestamp, cwd: secret }, ...entries].map(entry => JSON.stringify(entry)).join("\n") + "\n");
}

const branch = (entries: object[]) => entries as unknown as SessionEntry[];

test("journal binds only matching tool IDs and keeps command and mailbox bodies out", () => {
	const entries = branch([
		assistant("start", [call("opaque-inbox", "research_lookup", { operation: "inbox" }),
			call("opaque-send", "research_project", { operation: "send", data: { text: secret, key: "request" } }),
			call("opaque-ack", "research_project", { operation: "ack", data: { messages: [41, 9999] } })]),
		result("orphan", "not-the-inbox", "research_lookup", { messages: [{ id: 8888, body: secret }] }),
		result("send", "opaque-send", "research_project", { message: 42, recipients: [secret], duplicate: false }),
		result("inbox", "opaque-inbox", "research_lookup", { messages: [{ id: 41, body: secret }], more: true }),
		result("ack", "opaque-ack", "research_project", { acked: [41] }),
		{ type: "message", id: "prompt", timestamp, message: { role: "user", attribution: "user", content: `/research run ${secret}` } },
		{ type: "message", id: "command", timestamp, message: { role: "bashExecution", command: "python -B $ru tasks approve public-task", exitCode: 0 } },
	]);
	const events = journalProjection(entries, "session", { actor: "agent-example" }).events;
	expect(events.find(e => e.state === "read")).toMatchObject({ kind: "communication", actor: "agent-example", origin: "agent", level: "executed",
		link: `session:${alias("e", "start")}`, related: [alias("call", "opaque-inbox"), "#41"] });
	expect(events.find(e => e.state === "sent")?.related).toContain("#42");
	expect(events.find(e => e.state === "acknowledged")?.related).toContain("#41");
	expect(events.filter(e => e.origin === "user").map(e => e.label)).toEqual(["RU CLI · approve"]);
	expect(JSON.stringify(events)).not.toMatch(/PRIVATE|opaque-|#9999|#8888/);
});

test("a wait receipt locates the event without claiming an exact mailbox read", () => {
	const entries = branch([
		assistant("start", [call("wait", "research_lookup", { operation: "wait", data: { task: "proof" } }),
			call("exact", "research_lookup", { operation: "inbox", data: { message: 41 } })]),
		result("ready", "wait", "research_lookup", { status: "ready", task: "proof", event: 23, messages: [41] }),
		result("returned", "exact", "research_lookup", { message: { id: 41, task: "proof", body: secret } }),
	]);
	const events = journalProjection(entries, "session").events;
	expect(events.find(e => e.state === "ready")).toMatchObject({ kind: "communication", task: "proof" });
	expect(events.filter(e => e.state === "read").map(e => e.related)).toEqual([[alias("call", "exact"), "#41"]]);
	expect(JSON.stringify(events)).not.toContain(secret);
});

test("project registration, Carry, RU-SKB and native Todo preserve only returned receipt facts", () => {
	const packet = { status: "ready", records: [{ id: "control", version: 2, path: secret, text: secret }] };
	const entries = branch([
		assistant("a", [call("define", "research_project", { operation: "define", data: { tasks: [{ id: "child", parent: "phase", work: secret }] } }),
			call("claim", "research_project", { operation: "claim", data: { task: "child" } }),
			call("open", "research_lookup", { operation: "knowledge_open", data: { id: "released", version: 4 } }),
			call("todo", "todo", { op: "append", items: [secret] })]),
		result("defined", "define", "research_project", { registered: ["child"] }),
		result("claimed", "claim", "research_project", { task: "child", fence: 8, carry: packet }, { operation: "claim", status: "ready" }),
		result("opened", "open", "research_lookup", { id: "released", version: 4, statement: secret }, { operation: "knowledge_open", status: "ready" }),
		result("changed", "todo", "todo", {}, { op: "append", phases: [{ name: secret, tasks: [{ content: secret, status: "pending" }] }] }),
		assistant("b", [call("reuse", "research_lookup", { operation: "inbox" }), call("reuse", "research_lookup", { operation: "inbox" })]),
		result("ambiguous", "reuse", "research_lookup", { messages: [{ id: 8888, body: secret }] }),
	]);
	const events = journalProjection(entries, "session", { agent: "subagent", current: false, actor: "agent-example" }).events;
	expect(events.find(e => e.state === "split")).toMatchObject({ agent: "subagent", current: false, origin: "agent" });
	expect(events.find(e => e.state === "claimed")?.details).toContain("Fence: 8");
	expect(events.find(e => e.label === "Task evidence Carry")).toMatchObject({ task: "child", level: "integrity" });
	expect(events.find(e => e.label === "Task evidence Carry")?.details).toContain(`Carry receipt bytes: ${Buffer.byteLength(JSON.stringify(packet))}`);
	expect(events.filter(e => e.label === "RU-SKB · knowledge_open").map(e => e.level)).toEqual(["invoked", "integrity"]);
	expect(events.find(e => e.kind === "knowledge" && e.level === "integrity")?.related).toContain("released@4");
	expect(events.find(e => e.label === "Native todo" && e.state === "updated")?.details).toContain("1 pending · 0 in progress · 0 completed · 0 abandoned");
	expect(JSON.stringify(events)).not.toMatch(/PRIVATE|#8888/);
});

test("native scheduler receipts distinguish selection, admission and review waiting", () => {
	const jobId = "ru-wave-123456789abc";
	const jobs = [{ jobId, type: "bash", label: "Research Ultra authorized workflow", status: "completed" }];
	const rows = [
		{ research_step: { state: "selected", episode: "contrast", task: "derive" }, admitted: 0, targets: { derive: "queued" } },
		{ research_step: { state: "selected", episode: "contrast", task: "derive" }, admitted: 1, targets: { derive: "succeeded" } },
		{ research_step: { state: "awaiting_independent_review", question: "weights", experiments: ["contrast"] }, admitted: 0, targets: {} },
	];
	const events = journalProjection(branch(rows.map((row, index) => ({ type: "custom_message", customType: "async-result", id: `async-${index}`, timestamp,
		content: `<system-notice>\nResearch Ultra workflow ${jobId} (scheduler exit 0)\n${JSON.stringify({ ...row, noise: secret })}\n</system-notice>`, details: { jobs } }))), "session").events;
	expect(events.filter(e => e.kind === "harness" || e.kind === "science").map(e => [e.origin, e.level, e.state])).toEqual([
		["native", "decision", "selected"], ["native", "decision", "selected"], ["native", "executed", "admitted"], ["native", "decision", "awaiting_independent_review"],
	]);
	expect(JSON.stringify(events)).not.toContain(secret);
});

test("native messages retain the tool delivery receipt and keep the body out of history", () => {
	const entries = branch([
		assistant("source", [call("mail", "write", { path: "agent://peer", content: secret }), call("file", "write", { path: "ordinary.txt", content: secret })]),
		result("mail-result", "mail", "write", {}, { op: "send", to: "peer", receipts: [{ to: "peer", outcome: "woken" }] }),
		result("file-result", "file", "write", {}, { status: "ready" }),
	]);
	const events = journalProjection(entries, "session").events.filter(event => event.kind === "communication");
	expect(events.map(event => event.state)).toEqual(["invoked", "delivery journaled"]);
	expect(events[1]).toMatchObject({ route: "direct", recipients: [alias("agent", "peer")], source: "journal" });
	expect(JSON.stringify(events)).not.toContain(secret);
});

test("Advisor detail shows delivered text only on the current main branch", () => {
	const entry = { id: "advisor-note", timestamp, type: "custom_message", customType: "advisor", display: true,
		content: "RAW-WRAPPER", details: { notes: [{ advisor: "Research Reviewer", note: "  验证 Δ control.\nPreserve both controls.  ", severity: "blocker", turn: 3, turnsAgo: 1 }] } };
	const current = journalProjection(branch([entry]), "root");
	expect(current.events[0]).toMatchObject({ kind: "advisor", agent: "advisor", level: "executed", state: "blocker", raw: [entry.details.notes[0]!.note] });
	expect(current.events[0]?.details).toContain("Advisor note 1 · reviewer Research Reviewer · severity blocker · emitted at turn 3 · turns before delivery 1");
	for (const options of [{ current: false }, { agent: "subagent" as const }]) {
		const projected = journalProjection(branch([entry]), "root", options);
		expect(projected.events[0]).toMatchObject({ kind: "advisor", level: "executed", state: "blocker" });
		expect(JSON.stringify(projected)).not.toContain("Preserve both controls.");
	}
	const overLimit = { ...entry, details: { notes: [{ note: "LONG-NOTE".repeat(600) }, ...Array(6).fill(entry.details.notes[0])] } };
	const bounded = journalProjection(branch([overLimit]), "root");
	expect(bounded.events[0]?.raw).toEqual(Array(4).fill(entry.details.notes[0]!.note));
	expect(bounded.events[0]?.details).toContain("Additional note text is outside the current view.");
	expect(bounded.notes).toEqual({ nit: 0, concern: 0, blocker: 6 });
	expect(JSON.stringify(journalProjection(branch([{ ...entry, display: false }]), "root"))).not.toContain("Preserve both controls.");
	expect(JSON.stringify(current)).not.toContain("RAW-WRAPPER");
});

test("native evidence follows the exact persisted leaf and permitted descendants inside the last seven days", async () => {
	const dir = realpathSync(mkdtempSync(join(tmpdir(), "ru-native-fixture-")));
	try {
		const project = join(dir, "project"), artifacts = join(project, "root");
		mkdirSync(artifacts, { recursive: true });
		const root = join(project, "root.jsonl"), child = join(artifacts, "peer.jsonl"), advisor = join(artifacts, "__advisor.jsonl");
		const rootTurn = assistant("kept", [], "old");
		jsonl(root, assistant("old", [], null, new Date(now - 8 * DAY).toISOString()), rootTurn, assistant("other-leaf", [], "old"),
			{ id: "maintenance", parentId: "kept", activeLeafId: "kept", timestamp, type: "model_usage", purpose: "compaction:handoff", provider: "pixel", model: "gpt-6.2-sol", usage });
		jsonl(join(project, "sibling.jsonl"), assistant("different-root", []));
		const init = { type: "session_init", id: "init", parentId: null, timestamp, systemPrompt: secret };
		jsonl(child, { ...init, agent: "research-collaborator" }, assistant("child-run", [], "init"));
		jsonl(advisor, assistant("advisor-run", []));
		jsonl(join(artifacts, "unnamed-third.jsonl"), { ...init, agent: "research-falsifier" }, assistant("protected-turn", [], "init"));
		const outside = join(dir, "outside");
		mkdirSync(outside);
		jsonl(join(outside, "copy.jsonl"), { ...init, agent: "research-challenger" }, assistant("redirected-turn", [], "init"));
		symlinkSync(outside, join(artifacts, "peer"), "junction");
		const read = await nativeEvidence(root, dir, now);
		if (read.state !== "ready") throw new Error("native fixture unavailable");
		expect(read.value.coverage).toEqual({ scope: "root-and-descendants", from: now - 7 * DAY, to: now, journals: 3, historical: true });
		expect(read.value.capped).toBe(true);
		expect(new Set(read.value.events.map(e => e.session))).toEqual(new Set([root, child, advisor].map(sessionAlias)));
		expect(read.value.events.every(e => e.current === false && e.tree === true)).toBe(true);
		expect(read.value.events.filter(e => e.agent === "main").map(e => e.id).sort()).toEqual(["kept", "maintenance"].map(id => `${sessionAlias(root)}:${alias("e", id)}`).sort());
		expect(read.value.events.find(e => e.label === "Sol · compaction:handoff")?.details.join(" ")).toContain("cache read 30");
		expect(JSON.stringify(read.value)).not.toContain(secret);
		expect(await nativeEvidence(join(outside, "copy.jsonl"), project, now)).toEqual({ state: "unavailable" });
	} finally { rmSync(dir, { recursive: true, force: true }); }
});

test("a large historical transcript yields bounded coverage and recent complete records", async () => {
	const dir = realpathSync(mkdtempSync(join(tmpdir(), "ru-native-tail-")));
	try {
		const project = join(dir, "project");
		mkdirSync(project);
		const root = join(project, "root.jsonl");
		jsonl(root, assistant("large", [{ type: "text", text: `${secret}${"x".repeat(3 * 1024 * 1024)}` }]), assistant("last", [], "large"));
		const read = await nativeEvidence(root, dir, now);
		if (read.state !== "ready") throw new Error("native fixture unavailable");
		expect(read.value.capped).toBe(true);
		expect(read.value.events.map(e => e.id)).toEqual([`${sessionAlias(root)}:${alias("e", "last")}`]);
	} finally { rmSync(dir, { recursive: true, force: true }); }
});
