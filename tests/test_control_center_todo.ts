import { beforeEach, expect, test } from "bun:test";
import { createHash } from "node:crypto";
import { setLanguage } from "../assets/agent/research-ultra/control_center_i18n";
import type { TaskSnapshot } from "../assets/agent/research-ultra/control_center_tasks";
import { todoView, type TodoNode, type TodoOwnerInfo } from "../assets/agent/research-ultra/control_center_todo";
import { EMPTY_PLAN, explicitTodoTarget, parseBranchPlan, planBrowser, planHud, selectTodoRoot, sharedTodoTarget,
	unifiedPlan, withTodoRoot } from "../assets/agent/research-ultra/shared_todo_plan";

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
		running: 1, blocked: 1, claimed: 1, owner_unknown: 0, assigned: 1, ready: 1, parked: 0,
		waiting: 0, delivered: 1, verified: 1, cancelled: 1, other: 0,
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
	expect(panel.rows.find(row => row.id === "task:trace")?.parent).toBe("linked:Verification");
	expect(panel.rows.find(row => row.id === "local-phase:0")?.parent).toBe("legacy-checklist");
	expect(panel.rows.find(row => row.id === "legacy-checklist")).toMatchObject({ parent: "history", initialOpen: false });
	expect(panel.rows.find(row => row.id === "task:same-title")?.parent).toStartWith("history:");
	expect(panel.rows.find(row => row.id.startsWith("dependency:study:previous-control"))).toMatchObject({ parent: "task:study", task: "previous-control" });
	expect(plan.historyCount).toBe(2);
	expect(panel.rows.find(row => row.id === "task:study")?.label).toContain(title);
	expect(plan).toMatchObject({ done: 1, delivered: 1, blocked: 1, cancelled: 1, total: 8 });
	expect(parseBranchPlan({ root: "project", placements: [{ task: "trace" }, { task: "trace" }] })).toBeUndefined();
});

test("Todo attribution distinguishes local steps, shared roles and execution evidence", () => {
	const { snapshot, owners } = fixture();
	snapshot.tasks.push(
		task("runner", 11, { kind: "simulation", parent: "design", state: "running", started: 11 }),
		task("queue", 12, { kind: "command", parent: "design", ready: 12 }),
		task("adopted", 13, { kind: "simulation", parent: "design", state: "external", reference: "native-17" }),
		task("unknown", 14, { kind: "simulation", parent: "design", state: "failed", creator: traceAgent }),
		task("lost-claim", 15, { parent: "design", state: "claimed", owner: null, creator: traceAgent }),
		task("parked", 16, { parent: "design", parked: 3 }),
		task("remote-claim", 17, { parent: "design", state: "claimed", owner: studyAgent }),
		task("blocked-claim", 18, { parent: "design", state: "claimed", owner: traceAgent, blocked: "evidence: revoked" }),
	);
	snapshot.collaboration!.assignments.push({ task: "lost-claim", owner: studyAgent, fence: 1 });
	snapshot.tasks.find(t => t.id === "runner")!.deps = [{ task: "approved", require: "acceptance" }];
	const local = [{ name: "Local", tasks: [{ content: "Session step", status: "in_progress" as const }] }];
	const plan = unifiedPlan(local, todoView(snapshot, owners), "session", { root: "project", placements: [] });
	const rows = planBrowser(plan, undefined, [], [], name => name).rows;
	const row = (id: string) => rows.find(item => item.id === id)!;
	expect(row("local:0:0").label).toContain("[current session · no shared claim]");
	expect(row("local:0:0").agent).toBeUndefined();
	expect(row("task:trace").label).toContain("[claimed by 0-Trace · Claimed]");
	expect(row("task:offered").label).toContain("[assigned to 0-Trace · Offered · unclaimed]");
	expect(row("task:approved").label).toContain("[finished by 1-Study · Independently accepted]");
	expect(row("dependency:runner:approved:acceptance:").label).toContain("[finished by 1-Study · Independently accepted]");
	expect(row("task:design").detail![0]!.rows.some(r => r.text.startsWith("Attribution"))).toBe(false);
	expect(row("task:waiting").label).toContain("[Can claim]");
	expect(row("task:runner").label).toContain("[Computing · scheduler-managed]");
	expect(row("task:queue").label).toContain("[Ready for scheduler · awaiting queue]");
	expect(row("task:queue").detail?.[0]?.rows.some(r => r.text === "Scheduler ready at: 1970-01-01T00:00:12.000Z")).toBe(true);
	expect(row("task:adopted").label).toContain("[Computing · native adopted · native-17]");
	expect(row("task:parked").label).toContain("[Checkpoint parked]");
	expect(row("task:remote-claim").label).toContain("[claimed by 1-Study · Claim held · owner status unknown]");
	expect(row("task:blocked-claim")).toMatchObject({ agent: traceAgent, subtitle: "evidence: revoked" });
	expect(row("task:blocked-claim").label).toContain("[claimed by 0-Trace · Blocked]");
	expect(row("task:unknown").label).toContain("[attribution unavailable]");
	expect(row("task:lost-claim").label).toContain("[Claim held · owner status unknown]");
	expect(row("task:lost-claim").agent).toBeUndefined();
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
	const compact = planHud(plan, 120, 14, false, false, {
		measure: Bun.stringWidth, truncate: (value, width) => value.slice(0, width), wrap: value => [value],
	}, name => name);
	expect(compact[0]?.text).toContain("0/8 verified · 1 awaiting review");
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
	expect(tree.nodes.get("claim")).toMatchObject({ state: "owner_unknown", owner: { id: traceAgent }, claimFence: 2 });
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
	expect(rows.some(row => row.text.includes("History and parallel work"))).toBe(false);
	expect(planBrowser(plan, undefined, [], [], name => name).rows.find(row => row.id === "history")).toBeDefined();
});

test("auto display and append resolve the same owned plan even when the ledger default is another root", () => {
	const session = "session-a";
	const fallback = `todo-plan-${createHash("sha256").update(JSON.stringify(["default", session])).digest("hex").slice(0, 32)}`;
	const snapshot = publication([
		task("plan-a", 1, { group: true, creator_root: session }),
		task("open-claim", 2, { parent: "plan-a", state: "claimed", owner: traceAgent }),
		task(fallback, 3, { group: true, creator_root: session }),
		task("default-item", 4, { parent: fallback }),
		task("foreign-plan", 5, { group: true, creator_root: "session-b" }),
		task("foreign-claim", 6, { parent: "foreign-plan", state: "claimed", owner: studyAgent }),
		task("background-job", 7, { kind: "simulation", state: "running", started: 11 }),
	]);
	const view = todoView(snapshot)!;
	const local = [{ name: "Old work", tasks: [{ content: "Branch-only checklist", status: "in_progress" as const }] }];
	const display = unifiedPlan(local, view, session, EMPTY_PLAN);
	expect(display).toMatchObject({ root: "plan-a", total: 1, done: 0 });
	expect(selectTodoRoot(view, session, EMPTY_PLAN)).toBe(display.root!);
	expect(selectTodoRoot(view, "session-b", EMPTY_PLAN)).toBe("foreign-plan");
	expect(selectTodoRoot(view, "new-session", EMPTY_PLAN)).toBeUndefined();
	expect(selectTodoRoot(undefined, session, EMPTY_PLAN)).toBeUndefined();
	const next = todoView(publication(snapshot.tasks.map(row => row.id === "open-claim" ? { ...row, state: "succeeded" } : row)))!;
	expect(selectTodoRoot(next, session, EMPTY_PLAN)).toBe(fallback);
	expect(selectTodoRoot(next, session, withTodoRoot(EMPTY_PLAN, display.root))).toBe("plan-a");
	const layout = { measure: Bun.stringWidth, truncate: (value: string, width: number) => value.slice(0, width), wrap: (value: string) => [value] };
	const hud = planHud(display, 120, 30, true, false, layout, name => name).map(row => row.text).join("\n");
	expect(hud).toContain("open-claim");
	for (const text of ["default-item", "foreign-claim", "background-job", "Branch-only checklist"]) expect(hud).not.toContain(text);
	const rows = planBrowser(display, undefined, [], [], name => name).rows;
	expect(rows.find(row => row.id === "background")?.parent).toBe("history");
	expect(rows.find(row => row.id === "legacy-checklist")?.label).toBe("Private checklist (this branch only)");
});

test("switching plan roots retains exact explicit bindings without enrolling the old branch", () => {
	const view = todoView(publication([
		task("plan-a", 1, { group: true, creator_root: "session" }), task("plan-b", 2, { group: true, creator_root: "session" }),
		task("reference", 3, { title, creator_root: "someone-else" }),
	]))!;
	const placements = Array.from({ length: 512 }, (_, i) => ({ task: `reference-${i}` }));
	const original = parseBranchPlan({ root: "plan-a", placements: [...placements, { task: "reference", phase: "Verification" }] })!;
	const other = withTodoRoot(original, "plan-b");
	expect(unifiedPlan([], view, "session", other).stages.map(row => row.id)).toEqual(["task:plan-b"]);
	const again = unifiedPlan([], view, "session", withTodoRoot(parseBranchPlan(other)!, "plan-a"));
	expect(again.stages.map(row => row.id)).toEqual(["task:plan-a", "linked:Verification"]);
});

test("a delegated scope is visible to its exact main session separately from its executor", () => {
	const snapshot = publication([
		task("plan", 1, { group: true, creator_root: "session-a" }),
		task("delegated", 2, { group: true, parent: "plan", scope_assignee: studyAgent }),
		task("inner", 3, { group: true, parent: "delegated" }),
		task("leaf", 4, { parent: "inner", state: "claimed", owner: traceAgent }),
		task("outside", 5, { parent: "plan" }),
	]);
	snapshot.collaboration = { members: [
		{ id: traceAgent, native: "main", role: "main", parent: null, depth: 0, root: "session-a", session: "session-a" },
		{ id: studyAgent, native: "main", role: "main", parent: null, depth: 0, root: "session-b", session: "session-b" },
	], assignments: [], evidence: [], checkpoints: [] };
	const view = todoView(snapshot)!;
	expect(selectTodoRoot(view, "session-a", EMPTY_PLAN)).toBe("plan");
	expect(selectTodoRoot(view, "session-b", EMPTY_PLAN)).toBe("delegated");
	expect(view.nodes.get("leaf")).toMatchObject({ scopeRoot: "delegated", scopeOwner: { id: studyAgent }, owner: { id: traceAgent } });
	expect(view.nodes.get("outside")?.scopeOwner).toBeUndefined();
	const plan = unifiedPlan([], view, "session-b", EMPTY_PLAN);
	const rows = planBrowser(plan, "leaf", [], [], name => name).rows;
	expect(rows.find(row => row.id === "task:leaf")?.detail?.[0]?.rows.some(row => row.text.includes(`Scope owner: main [${studyAgent}]`))).toBe(true);
	expect(plan).toMatchObject({ root: "delegated", done: 0, total: 1 });
});

test("Mine and This session retain matching leaves with their ancestors in persistent sibling order", () => {
	const child = "c".repeat(24);
	const snapshot = publication([
		task("whole", 1, { group: true, creator: traceAgent }),
		task("foreign", 2, { parent: "whole", scope_assignee: studyAgent, group: true }),
		task("old", 3, { parent: "foreign", owner: child, state: "claimed" }),
		task("next", 4, { parent: "foreign", position: 1 }),
		task("only-mine", 5, { parent: "whole", creator: traceAgent }),
	]);
	snapshot.collaboration = { members: [
		{ id: traceAgent, native: "Main", role: "main", parent: null, depth: 0, root: "a", session: "a" },
		{ id: studyAgent, native: "Main", role: "main", parent: null, depth: 0, root: "b", session: "b" },
		{ id: child, native: "Child", role: "research-challenger", parent: traceAgent, depth: 1, root: "a", session: "child" },
	], assignments: [], evidence: [], checkpoints: [] };
	const tasks = (focus: "mine" | "session" | "whole", session = "a", actor = traceAgent) => {
		const branch = parseBranchPlan(JSON.parse(JSON.stringify({ root: "whole", focus, placements: [] })))!;
		const plan = unifiedPlan([], todoView(snapshot), session, branch, actor);
		const rows = planBrowser(plan, undefined, [], [], name => name).rows;
		return rows.flatMap(row => row.task ? [row.task] : []);
	};
	expect(tasks("whole")).toEqual(["whole", "foreign", "next", "old", "only-mine"]);
	expect(tasks("mine")).toEqual(["whole", "only-mine"]);
	expect(tasks("session")).toEqual(["whole", "foreign", "old", "only-mine"]);
	expect(tasks("mine", "b", studyAgent)).toEqual(["foreign", "next", "old"]);
	const source = todoView(publication([task("z", 1, { definition_seq: 10 }), task("a", 1, { definition_seq: 11 })]));
	expect(source?.order).toEqual(["z", "a"]);
});

test("one exact next action favors ready work, then review, then a concrete blocker", () => {
	const ready = task("ready", 3, { parent: "plan", revision: 2, todo: { criterion: "Repeat the control", evidence: [["control", 7]], role: studyAgent } });
	const projection = (entry: typeof ready) => unifiedPlan([], todoView(publication([
		task("plan", 1, { group: true }),
		task("running", 2, { parent: "plan", state: "claimed", owner: traceAgent, revision: 1,
			todo: { criterion: null, evidence: [], role: traceAgent } }), entry,
	])), "session", { root: "plan", placements: [] }).nextAction;
	const action = { task: "ready", revision: 2, criterion: "Repeat the control", evidence: [["control", 7]], blocker: null,
		source: { tool: "research_lookup", operation: "board", data: { task: "ready", revision: 2 } } };
	expect(projection(ready)).toEqual({ ...action, action: "claim", role: studyAgent });
	expect(projection({ ...ready, state: "succeeded", review: "awaiting_review" })).toEqual({ ...action, action: "review", role: "independent reviewer" });
	expect(projection({ ...ready, state: "invalid_evidence", blocked: "evidence retired", todo: { ...ready.todo!, evidence: null } }))
		.toEqual({ ...action, action: "unblock", role: studyAgent, blocker: "evidence retired", evidence: null });
});

test("a shared ID and local checklist item with the same selector require an explicit source", () => {
	const local = [{ name: "Legacy", tasks: [{ content: "same", status: "pending" as const }] }];
	const shared = { same: true, "only-shared": true };
	const has = (id: string) => Object.hasOwn(shared, id);
	expect(() => sharedTodoTarget(["same"], local, has, false)).toThrow("also names a local checklist item");
	expect(sharedTodoTarget(["@same"], local, has, true)).toBe("same");
	expect(sharedTodoTarget(["same"], local, () => false, false)).toBeUndefined();
	expect(sharedTodoTarget(["only-shared"], local, has, false)).toBe("only-shared");
	expect(explicitTodoTarget(["same", " '@only-shared' "])).toBe(true);
	expect(explicitTodoTarget("Review @alice's evidence")).toBe(false);
	expect(() => sharedTodoTarget(["@same", "local step"], local, has, true)).toThrow("Use one shared task ID");
});
