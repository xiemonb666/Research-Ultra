import { beforeEach, expect, test } from "bun:test";
import { conversationBrowser } from "../assets/agent/research-ultra/control_center_conversations";
import type { ResearchJournalEvent } from "../assets/agent/research-ultra/control_center_journal";
import { networkBrowser } from "../assets/agent/research-ultra/control_center_observatory";
import { setLanguage } from "../assets/agent/research-ultra/control_center_i18n";
import { organizationBrowser } from "../assets/agent/research-ultra/control_center_organization";
import type { ResearchEvidence } from "../assets/agent/research-ultra/control_center_research";
import type { TaskSnapshot } from "../assets/agent/research-ultra/control_center_tasks";

beforeEach(() => setLanguage("en"));
const root = "a".repeat(24), peer = "b".repeat(24), nested = "c".repeat(24), outsider = "d".repeat(24);

test("organization keeps same-name identities apart across nested native and ledger delegation", () => {
	const research: ResearchEvidence = {
		scope: "project", events: [], capped: true, team: { branches: [[root, peer, nested]], capped: false },
		members: [
			{ id: root, name: "Main", role: "main", parent: null, depth: 0, outcomes: [] },
			{ id: peer, name: "SameName", role: "research-collaborator", parent: root, depth: 1, outcomes: [] },
			{ id: nested, name: "Nested", role: "research-challenger", parent: peer, depth: 2,
				outcomes: [{ task: "completed", state: "research_task_finish" }] },
		],
		tasks: [{ id: "completed", title: "Reproduction", work: null, kind: "research-agent", state: "succeeded", parent: null, deps: [],
			owner: null, fence: 8, finisher: nested, reviews: [], evidence: [], history: [], historyCapped: false }],
		messagesCapped: true,
		messages: [{ id: 14, route: "direct", sender: peer, recipientCount: 1, deliveries: [{ recipient: nested }],
			committed: { seq: 20, at: 1_900_000_000_000 }, body: "BODY-MUST-STAY-IN-COMMUNICATION" }],
		harness: [], questions: [], knowledge: [],
		experiments: [{ id: "retest", question: "reproduce", task: "completed", parent: null, state: "succeeded", alphaPpm: 50000,
			reviews: [], assessment: "rejection_recorded" }],
	};
	const snapshot: TaskSnapshot = {
		schema: 1, at: 1_900_000_000, scheduler: null, counts: {}, capacity: null, observation: {}, tasks: [],
		collaboration: {
			members: [{ id: outsider, native: "SameName", role: "main", parent: null, depth: 0, root: "other-root", session: "other-root" }],
			assignments: [{ task: "measure", owner: peer, fence: 7 }, { task: "completed", owner: peer, fence: 6 },
				{ task: "unrelated", owner: outsider, fence: 9 }],
			evidence: [], checkpoints: [],
		},
	};
	const view = organizationBrowser(research, [
		{ id: "unbound", name: "SameName", parent: "native-root", role: "sub" },
		{ id: "bound", actor: peer, name: "research-collaborator", parent: "native-root", model: "Sol", effort: "max", status: "running", wait: "Main reply" },
		{ id: "native-root", actor: root, name: "Main", role: "main" },
	], snapshot);
	const rows = new Map(view.rows.map(item => [item.id, item]));
	expect(rows.get(`actor:${root}`)).toMatchObject({ initialOpen: true });
	expect(rows.get(`actor:${peer}`)).toMatchObject({ label: "SameName", agent: peer, parent: `actor:${root}`, task: "measure" });
	expect(rows.get("registry:unbound")).toMatchObject({ parent: `actor:${root}`, label: "SameName" });
	expect(rows.get("registry:unbound")?.agent).toBeUndefined();
	expect(rows.get(`actor:${nested}`)).toMatchObject({ agent: nested, parent: `actor:${peer}`, subtitle: "Ledger only · research-challenger" });
	expect(rows.get(`task:actor:${peer}:measure`)).toMatchObject({ task: "measure", subtitle: "Claimed · Fence 7" });
	expect(rows.get(`task:actor:${peer}:completed`)).toBeUndefined();
	expect(rows.get(`task:actor:${nested}:completed`)?.subtitle).toContain("Scientific rejection mark in ledger");
	expect(rows.get(`mail:actor:${nested}`)).toMatchObject({ agent: nested, timeline: "link:mail:14" });
	const visible = JSON.stringify(view);
	expect(visible).toContain("Native wait · Main reply");
	expect(visible).toContain("Mailbox counts cover the bounded message window");
	expect(visible).not.toContain("BODY-MUST-STAY-IN-COMMUNICATION");
	expect(visible).not.toContain("unrelated");
	expect(visible).not.toContain(outsider);
});

test("organization omits cyclic edges in conflicting native and ledger parent links", () => {
	const view = organizationBrowser({
		scope: "project", events: [], tasks: [], capped: false, team: { branches: [[root, peer]], capped: false },
		members: [
			{ id: root, name: "Main", role: "main", parent: null, depth: 0, outcomes: [] },
			{ id: peer, name: "Peer", role: "research-collaborator", parent: root, depth: 1, outcomes: [] },
		],
		messages: [], messagesCapped: false, harness: [], questions: [], experiments: [], knowledge: [],
	}, [{ id: "main", actor: root, name: "Main", parent: "peer" }, { id: "peer", actor: peer, name: "Peer" }], undefined);
	const rootRow = view.rows.find(row => row.id === `actor:${root}`);
	expect(rootRow?.parent).toBeUndefined();
	expect(view.rows.find(row => row.id === `actor:${peer}`)?.parent).toBe(rootRow?.id);
	expect(view.sections[0]?.rows.some(row => row.text.includes("1 cyclic delegation link"))).toBe(true);
});

test("mailbox graph keeps the conversation selected and opens exact recipient evidence at 64 columns", () => {
	const name = "研究者".repeat(12);
	const inbox: ResearchJournalEvent = { id: "j:inbox", at: 3500, kind: "communication", source: "journal", label: "RU project · inbox",
		state: "read", level: "executed", origin: "agent", actor: peer, actorSession: "peer-session", related: ["#21"], details: [],
		research: { operation: "inbox", invocation: "j:call", mode: "exact", items: [{ id: 21, sender: root, task: "proof", commit: 50 }] } };
	const view = conversationBrowser({
		scope: "project", events: [], tasks: [], capped: false, team: { branches: [[root, peer]], capped: false },
		members: [
			{ id: root, name, role: "main", parent: null, depth: 0, outcomes: [] },
			{ id: peer, name, nativeSession: "peer-session", role: "research-collaborator", parent: root, depth: 1, outcomes: [] },
		], harness: [], questions: [], experiments: [], knowledge: [], messagesCapped: true, messages: [
			{ id: 22, sender: peer, route: "direct", recipientCount: 1, deliveries: [{ recipient: root }], replyTo: 21, task: "proof", body: "Reply" },
			{ id: 21, sender: root, route: "team", task: "proof", recipientCount: 3, deliveries: [{ recipient: peer, ackAt: 3000 }, { recipient: nested }],
				committed: { seq: 50, at: 2000 }, body: "Scoped original" },
			{ id: 20, route: "unknown", recipientCount: 1, deliveries: [{ recipient: peer }] },
		],
	}, [inbox, inbox]);
	const rows = new Map(view.rows.map(item => [item.id, item]));
	expect(view.rows[0]).toMatchObject({ id: rows.get("message:22")?.parent, initialOpen: true });
	const graphLines = view.sections.flatMap(section => section.rows).filter(row => row.raw);
	expect(graphLines).toHaveLength(3);
	for (const line of graphLines) expect(Bun.stringWidth(line.text)).toBeLessThanOrEqual(64);
	expect(new Set(graphLines.map(line => line.text)).size).toBe(3);
	const key = `edge:${root}:${peer}`, leaf = rows.get(`${key}:message:21`);
	expect(leaf).toMatchObject({ parent: key, label: "#21", subtitle: "Mailbox ack · Inbox result", timeline: "id:t:50" });
	expect(leaf?.detail).toBe(rows.get("message:21")?.detail);
	expect(rows.get(`edge:${root}:${nested}:message:21`)?.subtitle).toBeUndefined();
	expect(rows.get(`edge:${peer}:${root}:message:22`)?.subtitle).toBe("Reply to #21");
	expect(rows.get(key)?.detail?.[0]?.rows).toContainEqual({ text: "Deliveries with matched inbox result 1/1" });
	expect(view.sections[0]?.rows).toContainEqual({ text: "Mailbox coverage is bounded.", tone: "dim" });
	expect(conversationBrowser(undefined, []).rows).toHaveLength(0);
});

test("Network graph follows granted message recipients and preserves the exact detail and reply action", () => {
	const sender = "a".repeat(32), recipient = "b".repeat(32), other = "c".repeat(32);
	const requests = [{ id: 12, sender, recipient: other, state: "accepted", target_project: "accepted-project" }];
	const coverage = { audience: "addressed", limit_per_view: 64 };
	const view = networkBrowser({ coverage, requests, messages: [
		{ id: 11, sender, sender_name: "Main", recipients: [recipient], recipient_names: ["Peer"], recipient_projects: ["granted"], reply_to: 10, body: "Response" },
		{ id: 10, sender: recipient, recipients: [sender], body: "Question" },
		{ id: 9, sender, recipient_projects: ["hidden-project"], state: "available" },
	] });
	const rows = new Map(view.rows.map(item => [item.id, item])), edge = `edge:${sender}:${recipient}`;
	expect(view.rows.slice(0, 2).map(item => item.id)).toEqual(["messages", "messages:11"]);
	expect(rows.get(edge)?.subtitle).toBe("1 addressed message");
	expect(rows.get(`${edge}:message:11`)).toMatchObject({ parent: edge, replyTo: "messages:10", subtitle: "Reply to #10" });
	expect(rows.get(`${edge}:message:11`)?.detail).toBe(rows.get("messages:11")?.detail);
	const chart = view.sections.flatMap(section => section.rows).filter(row => row.raw);
	expect(chart.map(row => row.text)).toEqual(["[1 Main] ─1→ [2 Peer]", "[2 Peer] ─1→ [1 Main]"]);
	expect(rows.has(`edge:${sender}:${other}`)).toBe(false);
	expect(networkBrowser({ coverage, requests, messages: [{ id: 9, sender, recipient_projects: ["hidden-project"] }] }).rows.some(row => row.id === "network:edges")).toBe(false);
	expect(networkBrowser({ coverage }).rows).toHaveLength(0);
});

test("network shows a native session receipt under the registered target", () => {
	const view = networkBrowser({ session_launches: [{ receipt: 42, operation: "start_session", state: "ready",
		project: "project-id", target_project: "Peer laboratory", source_project: "Source laboratory", session: "target-session" }] });
	const receipt = view.rows.find(row => row.id === "sessions:42");
	expect(receipt?.label).toBe("Peer laboratory");
	expect(receipt?.detail?.[0]?.rows.some(row => row.text.includes("target-session"))).toBe(true);
});
