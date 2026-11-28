import { beforeEach, expect, test } from "bun:test";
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
