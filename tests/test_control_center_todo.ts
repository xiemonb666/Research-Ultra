import { beforeEach, expect, test } from "bun:test";
import { setLanguage } from "../assets/agent/research-ultra/control_center_i18n";
import type { TaskSnapshot } from "../assets/agent/research-ultra/control_center_tasks";
import { todoFrame, todoView, type TodoNode, type TodoOwnerInfo } from "../assets/agent/research-ultra/control_center_todo";

beforeEach(() => setLanguage("en"));
const traceAgent = "a".repeat(24), studyAgent = "b".repeat(24);
const title = "独立校验  🧑‍🔬";

function task(id: string, created: number, details: Partial<TodoNode["task"]> = {}): TodoNode["task"] {
	return { id, created, title: id, kind: "research-agent", parent: null, state: "queued", started: null, stopped: null,
		ready: null, reason: null, reference: null, exit_code: null, demand: {}, allocation: null, deps: [], attestations: [],
		artifacts: [], logs: [], receipt: null, checkpoint: null, usage: null, telemetry: null, ...details };
}

function publication(tasks: TodoNode["task"][]): TaskSnapshot {
	return { schema: 1, at: 1_900_000_000, scheduler: null, counts: {}, capacity: null, observation: {}, tasks };
}

function fixture() {
	const snapshot = publication([
		task("study", 4, { parent: "replication", title, phase: "验证", owner: studyAgent, state: "running", started: 11, revision: 7 }),
		task("project", 0, { state: "group", phase: "Design", group: true }),
		task("design", 1, { parent: "project", group: true }),
		task("trace", 2, { parent: "design", state: "claimed", owner: traceAgent, started: 10 }),
		task("replication", 3, { parent: "trace", group: true }),
		task("blocked", 5, { parent: "design", assignee: studyAgent, blocked: "acceptance: approved not signed or revoked" }),
		task("offered", 6, { parent: "project", assignee: traceAgent }),
		task("delivered", 7, { parent: "project", state: "succeeded", finisher: traceAgent, review: "awaiting_review" }),
		task("approved", 8, { parent: "project", state: "succeeded", finisher: studyAgent, review: "accepted", attestations: ["acceptance"] }),
		task("cancelled", 9, { parent: "project", state: "interrupted", cancelled: true }),
		task("waiting", 10, { parent: "project" }),
	]);
	snapshot.collaboration = {
		members: [
			{ id: studyAgent, native: "1-Study", role: "research-challenger", parent: traceAgent, depth: 1 },
			{ id: traceAgent, native: "0-Trace", role: "main", parent: null, depth: 0 },
		], assignments: [], evidence: [], checkpoints: [],
	};
	const owners = new Map<string, TodoOwnerInfo>([
		[traceAgent, { model: "Astra", status: "running" }], [studyAgent, { model: "Astra", effort: "max" }],
	]);
	return { snapshot, owners };
}

test("five-level project tree counts each obligation once and reports the exact owners", () => {
	const { snapshot, owners } = fixture();
	const tree = todoView(snapshot, owners)!;
	expect(tree.roots).toEqual(["project"]);
	expect(tree.nodes.get("study")).toMatchObject({ depth: 4, parent: "replication", owner: { id: studyAgent, name: "1-Study", model: "Astra" } });
	expect(tree.nodes.get("trace")).toMatchObject({ state: "claimed", phase: "Design", total: 2, owner: { id: traceAgent, name: "0-Trace", model: "Astra" } });
	expect(tree.nodes.get("offered")?.owner).toBeUndefined();
	expect(tree.nodes.get("offered")?.assignee?.id).toBe(traceAgent);
	expect(tree.nodes.get("approved")?.owner?.id).toBe(studyAgent);
	expect(tree.active).toBe("study");
	expect(tree.summary).toEqual({ total: 8, owners: 2, counts: {
		running: 1, blocked: 1, claimed: 1, assigned: 1, waiting: 1, delivered: 1, verified: 1, cancelled: 1, other: 0,
	} });
	expect(tree.nodes.get("project")?.counts).toEqual(tree.summary.counts);
	expect(snapshot.tasks[0]?.id).toBe("study");
});

test("selection reveals collapsed branches across both groupings and keeps authored text", () => {
	const { snapshot, owners } = fixture();
	const tree = todoView(snapshot, owners)!;
	const collapsed = new Set(["project", "replication"]);
	const closed = todoFrame(tree, { collapsed });
	expect(closed.selected).toBe("project");
	expect(closed.next).toBeUndefined();
	expect(closed.lines.join("\n")).toContain("2/7 delivered · 1 verified");
	const byOwner = todoFrame(tree, { collapsed, groupBy: "agent", focusActive: true });
	expect(byOwner.selected).toBe("study");
	const ownerText = byOwner.lines.join("\n");
	expect(ownerText).toContain("Agent: 0-Trace");
	expect(ownerText).toContain("Agent: 1-Study");
	expect(ownerText).toContain(title);
	expect(ownerText).toContain("project → design → trace → replication → study");
	expect(ownerText).toContain("independently verified");
	expect(ownerText).toContain("Revision 7");
	expect(collapsed).toEqual(new Set(["project", "replication"]));

	const compact = todoFrame(tree, { selected: "study", collapsed, groupBy: "phase", mode: "compact", maxRows: 1 });
	expect(compact.selected).toBe("study");
	expect(compact.previous).toBeDefined();
	expect(compact.lines.some(line => line.includes("验证"))).toBe(true);
	setLanguage("zh-CN");
	const localized = todoFrame(tree, { selected: "study", groupBy: "phase" });
	expect(localized.sections[0]?.title).toBe("RU 共享 Todo · 按阶段");
	expect(localized.lines.join("\n")).toContain(title);
});

test("review revocation and stale upstream evidence refresh the whole branch", () => {
	const { snapshot, owners } = fixture();
	const updated = { ...snapshot, tasks: snapshot.tasks.map(row => row.id === "approved"
		? { ...row, review: "awaiting_review", attestations: [] }
		: row.id === "delivered" ? { ...row, review: "invalid_evidence" } : row) };
	const tree = todoView(updated, owners)!;
	expect(tree.nodes.get("approved")?.state).toBe("delivered");
	expect(tree.nodes.get("delivered")?.state).toBe("other");
	expect(tree.summary.counts).toMatchObject({ delivered: 1, verified: 0, other: 1, cancelled: 1 });
	expect(tree.nodes.get("project")?.counts).toEqual(tree.summary.counts);
	expect(todoFrame(tree).lines.join("\n")).toContain("invalid_evidence");
});

test("legacy claims, gate blockers and review marks remain distinct", () => {
	const legacy = publication([
		task("pending", 0, { kind: "command", state: "running" }),
		task("claim", 1, { state: "claimed", started: 3 }),
		task("blocked", 2, { reason: "acceptance: noted not signed or revoked" }),
		task("noted", 3, { state: "succeeded", attestations: ["acceptance"] }),
		task("verified", 4, { parent: "noted", state: "succeeded", attestations: ["acceptance"] }),
	]);
	legacy.collaboration = { assignments: [{ task: "claim", owner: traceAgent, fence: 2 }], members: [], evidence: [], checkpoints: [] };
	legacy.trials = [{ id: "trial", state: "complete", source: null, parent: null,
		arms: { reference: { task: "verified", state: "succeeded", independently_accepted: true } } }];
	const tree = todoView(legacy)!;
	expect(tree.active).toBeUndefined();
	expect(tree.nodes.get("pending")?.state).toBe("waiting");
	expect(tree.nodes.get("claim")?.owner?.id).toBe(traceAgent);
	expect(tree.nodes.get("blocked")?.state).toBe("blocked");
	expect(tree.nodes.get("noted")).toMatchObject({ state: "delivered", total: 2 });
	expect(tree.nodes.get("verified")?.state).toBe("verified");
});

test("cycle and orphan recovery preserve tasks while the edit surface stays bounded", () => {
	const n = 2048;
	const deep = Array.from({ length: n }, (_, i) => task(`deep-${i}`, i, { parent: i ? `deep-${i - 1}` : null, group: i < n - 1 }));
	const tree = todoView(publication([
		task("cycle-a", -3, { parent: "cycle-b" }), task("cycle-b", -2, { parent: "cycle-a" }),
		task("orphan", -1, { parent: "missing" }), ...deep,
	]))!;
	expect(tree.detached).toBe(2);
	expect(tree.roots).toEqual(["cycle-a", "orphan", "deep-0"]);
	expect(tree.order).toHaveLength(n + 3);
	expect(tree.summary.total).toBe(4);
	expect(tree.nodes.get(`deep-${n - 1}`)?.depth).toBe(n - 1);
	const selected = `deep-${n - 2}`;
	const compact = todoFrame(tree, { selected, mode: "compact", maxRows: 10_000 });
	expect(compact.selected).toBe(selected);
	expect(compact.next).toBe(`deep-${n - 1}`);
	expect(compact.lines.length).toBeLessThanOrEqual(10);
});
