import { beforeEach, expect, test } from "bun:test";
import { setLanguage } from "../assets/agent/research-ultra/control_center_i18n";
import type { TaskSnapshot } from "../assets/agent/research-ultra/control_center_tasks";
import { todoView, type TodoNode, type TodoOwnerInfo } from "../assets/agent/research-ultra/control_center_todo";
import { parseBranchPlan, planBrowser, planHud, unifiedPlan } from "../assets/agent/research-ultra/shared_todo_plan";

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

test("focus includes deep scoped work and exact dependency links without merging identical titles", () => {
	const { snapshot, owners } = fixture();
	snapshot.tasks.push(task("same-title", 20, { title, creator_root: "other" }));
	snapshot.tasks.push(task("previous-control", 21, { title: "Older control", state: "succeeded", review: "accepted" }));
	snapshot.tasks.find(row => row.id === "study")!.deps = [{ task: "previous-control", require: "acceptance" }];
	const tree = todoView(snapshot, owners)!;
	const local = [{ name: "Verification", tasks: [{ content: title, status: "completed" as const }] }];
	const branch = parseBranchPlan({ root: "project", placements: [{ task: "trace", phase: "Verification" }] })!;
	const plan = unifiedPlan(local, tree, "session", branch);
	const panel = planBrowser(plan, "study", [], [], (name, index) => `${index}. ${name}`);
	expect(panel.rows.filter(row => row.task === "study")).toHaveLength(1);
	expect(panel.rows.find(row => row.id === "task:study")).toMatchObject({ parent: "task:replication", agent: studyAgent });
	expect(panel.rows.find(row => row.id === "task:trace")?.parent).toBe("local-phase:0");
	expect(panel.rows.find(row => row.id === "task:same-title")?.parent).toStartWith("history:");
	expect(panel.rows.find(row => row.id.startsWith("dependency:study:previous-control"))).toMatchObject({ parent: "task:study", task: "previous-control" });
	expect(plan.historyCount).toBe(2);
	expect(panel.rows.find(row => row.id === "task:study")?.label).toContain(title);
	expect(plan.done).toBe(4);
	expect(parseBranchPlan({ root: "project", placements: [{ task: "trace" }, { task: "trace" }] })).toBeUndefined();
});

test("Todo attribution distinguishes local steps, shared roles and execution evidence", () => {
	const { snapshot, owners } = fixture();
	snapshot.tasks.push(
		task("runner", 11, { kind: "simulation", parent: "design", state: "running", started: 11 }),
		task("queue", 12, { kind: "command", parent: "design" }),
		task("adopted", 13, { kind: "simulation", parent: "design", state: "external", reference: "native-17" }),
		task("unknown", 14, { kind: "simulation", parent: "design", state: "failed", creator: traceAgent }),
		task("lost-claim", 15, { parent: "design", state: "claimed", owner: null, creator: traceAgent }),
	);
	snapshot.collaboration!.assignments.push({ task: "lost-claim", owner: studyAgent, fence: 1 });
	snapshot.tasks.find(t => t.id === "runner")!.deps = [{ task: "approved", require: "acceptance" }];
	const local = [{ name: "Local", tasks: [{ content: "Session step", status: "in_progress" as const }] }];
	const plan = unifiedPlan(local, todoView(snapshot, owners), "session", { root: "project", placements: [] });
	const rows = planBrowser(plan, undefined, [], [], name => name).rows;
	const row = (id: string) => rows.find(item => item.id === id)!;
	expect(row("local:0:0").label).toContain("[current session · no shared claim]");
	expect(row("local:0:0").agent).toBeUndefined();
	expect(row("task:trace").label).toContain("[claimed by 0-Trace]");
	expect(row("task:offered").label).toContain("[assigned to 0-Trace]");
	expect(row("task:approved").label).toContain("[finished by 1-Study]");
	expect(row("dependency:runner:approved:acceptance:").label).toContain("[finished by 1-Study]");
	expect(row("task:design").detail![0]!.rows.some(r => r.text.startsWith("Attribution"))).toBe(false);
	expect(row("task:waiting").label).toContain("[unclaimed]");
	expect(row("task:runner").label).toContain("[scheduler-managed]");
	expect(row("task:queue").label).toContain("[awaiting queue]");
	expect(row("task:adopted").label).toContain("[native adopted · native-17]");
	for (const id of ["task:unknown", "task:lost-claim"]) {
		expect(row(id).label).toContain("[attribution unavailable]");
		expect(row(id).agent).toBeUndefined();
	}
	const native = unifiedPlan(local, undefined, "session", { placements: [] });
	const layout = { measure: Bun.stringWidth, truncate: (s: string, w: number) => s.slice(0, w), wrap: (s: string) => [s] };
	expect(planHud(native, 120, 14, false, false, layout, name => name)[0]?.text).toContain("[current session · no shared claim]");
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
	const plan = unifiedPlan([], tree, "session", { root: "project", placements: [] });
	const rows = planBrowser(plan, "delivered", [], [], name => name).rows;
	expect(rows.find(row => row.id === "task:delivered")?.label).toStartWith("!");
	expect(rows.find(row => row.id === "task:approved")?.label).toStartWith("◫");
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
	const plan = unifiedPlan([], tree, "session", { root: "deep-0", placements: [] });
	const layout = { measure: Bun.stringWidth, truncate: (value: string, width: number) => value.slice(0, width), wrap: (value: string) => [value] };
	const rows = planHud(plan, 60, 20, true, false, layout, name => name);
	expect(rows.length).toBeLessThanOrEqual(14);
	expect(rows.at(-1)?.text).toContain("History and parallel work");
});
