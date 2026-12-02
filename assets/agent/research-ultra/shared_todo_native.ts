import { AgentRegistry, type ExtensionAPI, type ExtensionContext, type SessionEntry } from "@oh-my-pi/pi-coding-agent";
import { isAgentViewSession, isLocalAgentSession } from "@oh-my-pi/pi-coding-agent/session/agent-session-handle";
import type { TodoPhase } from "@oh-my-pi/pi-coding-agent/tools/details/todo";
import { applyOpsToPhases, getLatestTodoPhasesFromEntries, getLatestTodoSnapshotIdentity, isTodoPhase, phasesToMarkdown, USER_TODO_EDIT_CUSTOM_TYPE } from "@oh-my-pi/pi-coding-agent/tools/todo";
import { createHash } from "node:crypto";
import { basename, resolve } from "node:path";
import type { TaskSnapshot } from "./control_center_tasks";
import { todoView, type TodoNode, type TodoOwnerInfo } from "./control_center_todo";
import { EMPTY_PLAN, PLAN_ENTRY, PRIVATE_TODO_ENTRY, SHARED_TASK_ID, explicitTodoTarget, parseBranchPlan, selectTodoRoot, sharedTodoTarget, todoStateLabel,
	unifiedPlan, withTodoRoot, type BranchPlan, type UnifiedPlan } from "./shared_todo_plan";
import { inProject, projectRequest, projectTodos, type ProjectActor, type ProjectDriver } from "./research_project_client";

export interface NativeTodoArgs {
	op?: "init" | "append" | "view" | "start" | "done" | "drop" | "rm" | "release" | "assign" | "import" | "publish" | "order";
	list?: { phase: string; items: string[] }[];
	phase?: string;
	items?: string[];
	task?: string | string[];
	fence?: number;
	expected?: number;
	plan?: string;
	position?: number | null;
	to?: string | null;
	result?: string;
	reason?: string;
	local?: boolean;
	replace?: boolean;
}

export function todoCheckout(root: string) {
	return createHash("sha256").update(resolve(root, ".ru-tasks", "state.sqlite")).digest("hex");
}

type Journal = Pick<ExtensionContext["sessionManager"], "getBranch" | "getLeafId" | "getSessionId">;

export function todoBindingError(project: ProjectDriver | undefined) {
	return `Shared Todo ${project ? `is unavailable from this checkout (bound to ${project.root})` : "has no bound project"}. Use Research Ultra launch --project <directory>. For a private checklist use local:true or /todo private.`;
}

type PrivateTodoOrigin = { kind: "legacy"; session: string; entry: string } | { kind: "file"; path: string; sha256: string };

export function journalPrivateSnapshot(entries: readonly SessionEntry[]) {
	for (let i = entries.length - 1; i >= 0; --i) {
		const entry = entries[i]!;
		if (entry.type === "reset_boundary") break;
		if (entry.type !== "custom" || entry.customType !== PRIVATE_TODO_ENTRY) continue;
		const data = entry.data as { phases?: unknown; source?: PrivateTodoOrigin } | undefined;
		if (Array.isArray(data?.phases) && data.phases.every(isTodoPhase)) {
			return { phases: data.phases, entry: entry.id, origin: data.source };
		}
	}
}

export function journalPrivateTodo(entries: readonly SessionEntry[]): TodoPhase[] | undefined {
	return journalPrivateSnapshot(entries)?.phases;
}

export function importLegacyTodo(entries: SessionEntry[], session: string, replace = false) {
	const start = entries.findLastIndex(entry => entry.type === "reset_boundary") + 1;
	const branch = start ? entries.slice(start) : entries;
	const phases = getLatestTodoPhasesFromEntries(branch);
	const legacy = getLatestTodoSnapshotIdentity(branch);
	if (!legacy || !phases.some(phase => phase.tasks.length)) throw new Error("No legacy checklist is recorded in this branch.");
	const origin = { kind: "legacy", session, entry: legacy.sourceEntryId } as const;
	const current = journalPrivateSnapshot(branch);
	if (current?.origin?.kind === "legacy" && current.origin.entry === origin.entry && current.origin.session === session) {
		return { phases: current.phases, origin, imported: false };
	}
	if (branch.some(entry => {
		if (entry.type !== "custom" || entry.customType !== PRIVATE_TODO_ENTRY) return false;
		const prior = (entry.data as { source?: PrivateTodoOrigin } | undefined)?.source;
		return prior?.kind === "legacy" && prior.entry === origin.entry && prior.session === session;
	})) throw new Error("This legacy checklist was already imported in this branch.");
	if (!replace && current?.phases.some(phase => phase.tasks.length)) {
		throw new Error("Export the current private checklist, then explicitly replace it when importing.");
	}
	return { phases, origin, imported: true };
}

export function updatePrivateTodo(phases: TodoPhase[], input: NativeTodoArgs) {
	const { op, phase, items, task } = input;
	if (!op || op === "view" || op === "import" || op === "assign" || op === "release" || op === "publish" || op === "order") {
		throw new Error("Use init, append, start, done, drop or rm for a private checklist.");
	}
	if (op === "init" && input.list?.length === 0) return [];
	if (explicitTodoTarget(task ?? (op !== "init" && op !== "append" ? items : undefined))) {
		throw new Error("Use a checklist item's exact text for private Todo operations.");
	}
	const list = input.list?.map(entry => {
		if (!entry.items.length) throw new Error("Each private phase needs at least one item.");
		return { phase: entry.phase, items: entry.items as [string, ...string[]] };
	});
	const result = applyOpsToPhases(phases, [{ op, list, phase, items, task }]);
	if (result.errors.length) throw new Error(result.errors.join("; "));
	return result.phases;
}

function planEntry(entry: SessionEntry, checkout: string): BranchPlan | undefined {
	if (entry.type !== "custom") return;
	const data = entry.customType === PLAN_ENTRY ? entry.data
		: entry.customType === USER_TODO_EDIT_CUSTOM_TYPE || entry.customType === PRIVATE_TODO_ENTRY
			? (entry.data as { researchPlan?: unknown } | undefined)?.researchPlan : undefined;
	const plan = parseBranchPlan(data);
	if (plan?.checkout === checkout) return plan;
}

export function journalTodoPlan(entries: readonly SessionEntry[], checkout: string, prior?: { leaf?: string | null; plan: BranchPlan }): BranchPlan {
	for (let i = entries.length - 1; i >= 0; --i) {
		const entry = entries[i]!;
		if (entry.id === prior?.leaf) return prior.plan;
		if (entry.type === "reset_boundary") break;
		const plan = planEntry(entry, checkout);
		if (plan) return plan;
	}
	return EMPTY_PLAN;
}

interface TodoWriteScope { branch: BranchPlan; unchanged: () => boolean }
interface TodoGuard { branch: BranchPlan; check: () => void; authorize: () => Promise<void> }

const TODO_BRANCH_CHANGED = "The session branch changed. Read the current Todo first.";
const pendingWrites = new Map<AbortController, string>();

export function cancelTodoWrites(root: string) {
	for (const [controller, activeRoot] of pendingWrites) {
		if (activeRoot === root) controller.abort(new Error(TODO_BRANCH_CHANGED));
	}
}

async function todoWrite<T>(project: ProjectDriver, actor: ProjectActor, action: string, data: object, signal?: AbortSignal) {
	const controller = new AbortController();
	pendingWrites.set(controller, actor.root);
	try {
		return await projectRequest<T>(project, actor, action, data, signal ? AbortSignal.any([signal, controller.signal]) : controller.signal);
	} catch (error) {
		controller.signal.throwIfAborted();
		throw error;
	} finally {
		pendingWrites.delete(controller);
	}
}

function todoScope(project: ProjectDriver, ctx: ExtensionContext, actor: ProjectActor, scope: TodoWriteScope, signal?: AbortSignal): TodoGuard {
	const cwd = ctx.cwd;
	function check() {
		signal?.throwIfAborted();
		if (ctx.cwd !== cwd || ctx.sessionManager.getSessionId() !== actor.session || !scope.unchanged()) {
			throw new Error(TODO_BRANCH_CHANGED);
		}
	}
	return { branch: scope.branch, check, async authorize() {
		if (!await inProject(project, ctx).catch(() => false)) throw new Error(todoBindingError(project));
		check();
	} };
}

function toolBatch(entries: readonly SessionEntry[], callId: string): ReadonlySet<string> | undefined {
	for (let i = entries.length - 1; i >= 0; --i) {
		const entry = entries[i]!;
		if (entry.type !== "message" || entry.message.role !== "assistant") continue;
		const calls = entry.message.content.filter(part => part.type === "toolCall");
		if (calls.some(part => part.id === callId)) return new Set(calls.filter(part => part.name !== "todo").map(part => part.id));
		break;
	}
}

function captureBranch(manager: Journal, checkout: string, callId?: string, ancestor = false): TodoWriteScope {
	const session = manager.getSessionId(), leaf = manager.getLeafId();
	const entries = manager.getBranch();
	const branch = journalTodoPlan(entries, checkout);
	const batch = callId ? toolBatch(entries, callId) : undefined;
	return { branch, unchanged() {
		if (manager.getSessionId() !== session) return false;
		if (manager.getLeafId() === leaf) return true;
		if (leaf === null && ancestor) return false;
		const path = manager.getBranch();
		for (let i = path.length - 1; i >= 0; --i) {
			const entry = path[i]!;
			if (entry.id === leaf) return true;
			if (ancestor) {
				if (entry.type === "reset_boundary" || planEntry(entry, checkout)) return false;
				continue;
			}
			// Same-response tools advance the journal without reselecting the plan.
			let toolCallId: string | undefined;
			if (entry.type === "custom" && entry.customType === "tool_execution_start") {
				toolCallId = (entry.data as { toolCallId?: string } | undefined)?.toolCallId;
			} else if (entry.type === "message" && entry.message.role === "toolResult" && entry.message.toolName !== "todo") {
				toolCallId = entry.message.toolCallId;
			}
			if (!toolCallId || (toolCallId !== callId && !batch?.has(toolCallId))) return false;
		}
		return leaf === null;
	} };
}

const MARK: Partial<Record<TodoNode["state"], string>> = { running: "/", claimed: "/", verified: "x", cancelled: "-" };
const line = (value: string) => Bun.stripANSI(value).replace(/[\x00-\x1f\x7f-\x9f]/g, " ");

function todoMarkdown(plan: UnifiedPlan) {
	const out: string[] = [];
	for (const stage of plan.stages) {
		const suffix = stage.shared?.scopeOwner ? ` · managed by ${line(stage.shared.scopeOwner.name)}` : "";
		if (out.length) out.push("");
		out.push(`# ${line(stage.title)}${stage.shared ? ` · @${stage.shared.task.id}` : ""}${suffix}`);
		const stack = stage.children.map(item => ({ item, depth: 0 })).reverse();
		while (stack.length) {
			const { item, depth } = stack.pop()!;
			const indent = "  ".repeat(depth);
			const entry = item.shared;
			if (entry?.state === "group") out.push(`${indent}- @${entry.task.id} ${line(item.title)}${entry.scopeOwner ? ` · managed by ${line(entry.scopeOwner.name)}` : ""}`);
			else if (entry) {
				const { task, state, owner, assignee } = entry;
				const marker = MARK[state] ?? " ";
				const actor = owner ? ` · ${entry.ownerSource === "finish" ? "delivered by" : "owner"} ${line(owner.name)}`
					: assignee ? ` · offered to ${line(assignee.name)}` : "";
				const fence = entry.claimFence === undefined ? "" : ` · fence ${entry.claimFence}`;
				const blocked = task.blocked ? ` · ${line(task.blocked)}` : "";
				const checkpoint = task.parked ? ` · checkpoint revision ${task.parked}` : "";
				const ready = task.ready == null ? "" : ` · scheduler ready at ${new Date(task.ready * 1000).toISOString()}`;
				const manager = entry.scopeOwner ? ` · scope owner ${line(entry.scopeOwner.name)}` : "";
				const status = entry.ownerSource === "claim" && owner?.status ? ` · owner status ${line(owner.status)}` : "";
				out.push(`${indent}- [${marker}] @${task.id} ${line(item.title)} · ${todoStateLabel(entry, "en").toLowerCase()}${actor}${fence}${manager}${blocked}${checkpoint}${ready}${status}`);
			}
			for (let j = item.children.length - 1; j >= 0; --j) stack.push({ item: item.children[j]!, depth: depth + 1 });
		}
	}
	if (plan.shared && plan.total) out.push(`\n${plan.done}/${plan.total} verified · ${plan.delivered} awaiting review · ${plan.blocked} blocked · ${plan.cancelled} cancelled`);
	if (plan.missing.length) out.push(`Shared tasks unavailable: ${plan.missing.map(id => `@${id}`).join(", ")}`);
	if (plan.nextAction) {
		const { task, revision, action, role, criterion, blocker, evidence } = plan.nextAction;
		out.push(`\nNext action: ${action} @${task} revision ${revision} · ${line(role)}${blocker ? ` · ${line(blocker)}` : ""}`);
		if (criterion) out.push(`Criterion: ${line(criterion)}`);
		if (evidence?.length) out.push(`Evidence: ${evidence.map(([id, version]) => `${id}@${version}`).join(", ")}`);
	}
	return out.length ? `${out.join("\n")}\n` : "";
}

function callerBranch(own: TodoWriteScope, actor: ProjectActor, checkout: string): TodoWriteScope {
	if (own.branch !== EMPTY_PLAN || actor.depth === 0) return own;
	const registry = AgentRegistry.global();
	const attached = [own.unchanged];
	let branch = EMPTY_PLAN;
	let parent = actor.parent;
	for (let depth = actor.depth - 1; depth >= 0; --depth) {
		const ref = parent ? registry.get(parent) : undefined;
		const session = ref?.session;
		if (!ref || !session || ref.kind !== (depth === 0 ? "main" : "sub") || session.isDisposed ||
			(depth === 0 && session.sessionManager.getSessionId() !== actor.root)) throw new Error("The parent Todo branch is unavailable.");
		if (branch === EMPTY_PLAN) {
			const local = isLocalAgentSession(session);
			if (!(local || isAgentViewSession(session)) || local && session.isSessionTransitioning) {
				throw new Error("The parent Todo branch is unavailable.");
			}
			const saved = captureBranch(session.sessionManager, checkout, undefined, true);
			branch = saved.branch;
			attached.push(saved.unchanged);
		}
		attached.push(() => {
			const current = registry.get(ref.id);
			return current?.generation === ref.generation && current.session === session && !session.isDisposed;
		});
		parent = ref.parentId;
	}
	return { branch, unchanged: () => attached.every(check => check()) };
}

function ownerStatuses(snapshot: TaskSnapshot | undefined, root: string): ReadonlyMap<string, TodoOwnerInfo> {
	const owners = new Map<string, TodoOwnerInfo>();
	const registry = AgentRegistry.global();
	for (const member of snapshot?.collaboration?.members ?? []) {
		if (!member.session || member.root !== root) continue;
		const ref = registry.get(member.native);
		if (ref?.session && !ref.session.isDisposed && ref.session.sessionManager.getSessionId() === member.session) {
			owners.set(member.id, { status: ref.status });
		}
	}
	return owners;
}

export async function readTodoMarkdown(project: ProjectDriver, branch: BranchPlan, root: string, signal?: AbortSignal, native?: string) {
	const snapshot = await projectTodos(project, signal);
	const view = todoView(snapshot, ownerStatuses(snapshot, root));
	let actor: string | undefined;
	for (const member of view?.members.values() ?? []) {
		if (member.session === root && (native === undefined || member.native === native)) { actor = member.id; break; }
	}
	return todoMarkdown(unifiedPlan([], view, root, branch, actor));
}

type ActorTodoSnapshot = TaskSnapshot & { collaboration: NonNullable<TaskSnapshot["collaboration"]> & { actor: string } };

async function actorTodoSnapshot(project: ProjectDriver, actor: ProjectActor, signal?: AbortSignal, allowFresh = false) {
	try {
		return await projectRequest<ActorTodoSnapshot>(project, actor, "todo_board", {}, signal);
	} catch (error) {
		if (!(error instanceof Error) || error.message !== "Research Ultra: no tasks registered in this project") throw error;
		if (allowFresh && actor.depth === 0) return undefined;
		throw new Error("Join the project first.");
	}
}

async function actorTodoBoard(project: ProjectDriver, actor: ProjectActor, scope: TodoGuard, signal?: AbortSignal) {
	const snapshot = await actorTodoSnapshot(project, actor, signal);
	scope.check();
	const view = todoView(snapshot, ownerStatuses(snapshot, actor.root));
	const plan = unifiedPlan([], view, actor.root, scope.branch, snapshot?.collaboration.actor);
	const revision = plan.root ? view?.nodes.get(plan.root)?.task.revision : undefined;
	return { plan: plan.root ?? null, revision: revision ?? null, todo: todoMarkdown(plan), nextAction: plan.nextAction };
}

export async function readTodoBoard(project: ProjectDriver, ctx: ExtensionContext, actor: ProjectActor, callId: string, signal?: AbortSignal) {
	const checkout = todoCheckout(project.root);
	const selected = callerBranch(captureBranch(ctx.sessionManager, checkout, callId), actor, checkout);
	const scope = todoScope(project, ctx, actor, selected, signal);
	await scope.authorize();
	return actorTodoBoard(project, actor, scope, signal);
}

export interface TodoMutation {
	plan?: string;
	tasks: string[];
	fence?: number;
	state?: string;
	assignee?: string | null;
	scope?: "subtree";
	position?: number | null;
}

export interface TodoCommandResult { mutation: TodoMutation; createdDefault?: boolean }

export async function runSharedTodo(project: ProjectDriver, ctx: ExtensionContext, actor: ProjectActor, scope: TodoWriteScope,
	request: string, args: NativeTodoArgs, signal?: AbortSignal, operator = false): Promise<TodoCommandResult> {
	// The caller verifies the checkout. Recheck the session and selection after every await.
	const { check: assertCurrent } = todoScope(project, ctx, actor, scope, signal);
	assertCurrent();
	const snapshotFor = (allowFresh = false) => operator ? projectTodos(project, signal) : actorTodoSnapshot(project, actor, signal, allowFresh);
	if (args.op === "init" || args.op === "append" || args.op === "publish") {
		const publishing = args.op === "publish";
		const privatePlan = publishing ? journalPrivateSnapshot(ctx.sessionManager.getBranch()) : undefined;
		if (publishing && !privatePlan?.phases.some(phase => phase.tasks.length)) throw new Error("Private Todo is empty.");
		const phases = privatePlan ? privatePlan.phases.filter(phase => phase.tasks.length).map(phase => ({ name: phase.name, items: phase.tasks.map(item => item.content) }))
			: args.op === "init" && args.list?.length ? args.list.map(item => ({ name: item.phase, items: item.items }))
				: args.items?.length ? [{ name: args.phase ?? "Tasks", items: args.items }] : [];
		if (args.op === "append" && phases.length === 0) throw new Error("Append needs at least one item.");
		if (args.op === "init" && args.list === undefined && phases.length === 0) throw new Error("Init needs a list or items.");
		if (publishing && (args.list !== undefined || args.items !== undefined || args.phase !== undefined)) throw new Error("Publish reads its items from the current private checklist.");
		const explicitPlan = args.plan?.replace(/^@/u, "");
		if (args.plan !== undefined && (!explicitPlan || !SHARED_TASK_ID.test(explicitPlan))) throw new Error("Select an existing shared plan ID.");
		if (args.op === "init" && explicitPlan !== undefined) throw new Error("Init creates a new shared plan.");
		let plan = publishing ? explicitPlan : args.op === "append" ? scope.branch.root : undefined;
		let expected: number | undefined;
		if (args.op === "append" || publishing && plan !== undefined) {
			const snapshot = await snapshotFor(args.op === "append" && plan === undefined);
			plan ??= selectTodoRoot(todoView(snapshot), actor.root, scope.branch);
			if (args.op === "append" && explicitPlan !== undefined && explicitPlan !== plan) {
				throw new Error("The selected Todo plan changed. Read the current Todo first.");
			}
			if (plan !== undefined) {
				const target = snapshot?.tasks.find(row => row.id === plan);
				if (!target) throw new Error(`Unknown shared Todo parent @${plan}.`);
				expected = target.revision ?? 1; // Executable declarations are immutable.
				if (args.expected !== undefined && args.expected !== expected) throw new Error("Todo parent revision changed.");
			}
		}
		if (args.expected !== undefined && plan === undefined) throw new Error("Select an existing plan to check its revision.");
		const origin = privatePlan?.origin;
		const source = privatePlan && { session: actor.session, entry: privatePlan.entry, origin:
			origin?.kind === "file" ? { kind: "file", file: basename(origin.path), sha256: origin.sha256 } : origin };
		if (source) request = `publish-${createHash("sha256").update(JSON.stringify([source.session, source.entry, plan])).digest("hex")}`;
		assertCurrent();
		const mutation = await todoWrite<TodoMutation>(project, actor, "todo_create", { request, plan, expected,
			initial: args.op === "init" || publishing && plan === undefined, phases, source }, signal);
		return { mutation, createdDefault: args.op === "append" && plan === undefined };
	}
	if (args.op !== "start" && args.op !== "done" && args.op !== "drop" && args.op !== "rm" && args.op !== "release" && args.op !== "assign" && args.op !== "order") {
		throw new Error("Use a shared Todo operation or local:true for the private checklist.");
	}
	const requested = args.task ?? args.items;
	if (requested === undefined) throw new Error("Select one @task ID for shared Todo work.");
	const snapshot = await snapshotFor();
	const rows = snapshot?.tasks;
	assertCurrent();
	const local = journalPrivateTodo(ctx.sessionManager.getBranch()) ?? [];
	const targets = (typeof requested === "string" ? [requested] : requested).map(value => value.trim().replace(/^(["'`])([\s\S]+)\1$/u, "$2"));
	const id = sharedTodoTarget(targets, local, target => rows?.some(row => row.id === target) ?? false, explicitTodoTarget(requested));
	if (!id) throw new Error("Select an existing @task ID, or use local:true / /todo private for a private checklist item.");
	const task = rows?.find(row => row.id === id);
	if (!task || task.kind !== "research-agent" || (task.group && args.op !== "assign" && args.op !== "order")) throw new Error(`Unknown shared task @${id}.`);
	if (args.op === "rm") throw new Error("Shared tasks remain in the project ledger. Use drop to cancel a task or focus to change the displayed plan.");
	if (args.op === "start") {
		const expected = args.expected ?? task.revision;
		const claim = await todoWrite<{ fence: number }>(project, actor, "claim", { task: id, expected }, signal);
		return { mutation: { tasks: [id], fence: claim.fence, state: "claimed" } };
	}
	if (args.op === "order") {
		const expected = operator ? task.revision : args.expected;
		if (expected === undefined || args.position === undefined) throw new Error("Supply the current task revision and a position or null (automatic order).");
		const ordered = await todoWrite<{ position: number | null }>(project, actor, "todo_order", { task: id, expected, position: args.position }, signal);
		return { mutation: { tasks: [id], state: "ordered", position: ordered.position } };
	}
	const fence = operator ? snapshot?.collaboration?.assignments.find(row => row.task === id)?.fence : args.fence;
	if (fence === undefined || !Number.isSafeInteger(fence) || fence < 0) throw new Error("Supply the current task generation from research_lookup board or the claim receipt.");
	if (args.op === "assign") {
		if (args.to === undefined) throw new Error("Supply the exact recipient Agent ID, or null to clear it.");
		const expected = operator ? task.revision : args.expected;
		if (expected === undefined) throw new Error("Supply the current task revision in expected.");
		const assigned = await todoWrite<{ fence: number; assignee: string | null; scope?: "subtree" }>(project, actor, "assign", { task: id, expected, fence, to: args.to }, signal);
		return { mutation: { tasks: [id], state: "assigned", fence: assigned.fence, assignee: assigned.assignee, scope: assigned.scope } };
	}
	if (args.op === "done" && !args.result?.trim()) throw new Error("Supply the actual deliverable in result. Independent acceptance is recorded separately.");
	if (args.op === "drop" && !args.reason?.trim()) throw new Error("Supply a reason to cancel this shared task.");
	const action = args.op === "done" ? "finish" : args.op === "drop" ? "cancel" : "release";
	const parameters = action === "finish" ? { result: args.result } : action === "cancel" ? { reason: args.reason } : {};
	const result = await todoWrite<{ state: string; fence: number }>(project, actor, action, { task: id, fence, ...parameters }, signal);
	return { mutation: { tasks: [id], ...result } };
}

export function todoMutationText(result: TodoMutation) {
	if (result.plan) return `Shared plan @${result.plan}\n${result.tasks.map(id => `- Created @${id}`).join("\n")}`.trimEnd();
	const id = result.tasks[0];
	if (result.state === "claimed") return `Claimed @${id} · fence ${result.fence}`;
	if (result.state === "ordered") return result.position == null ? `Restored automatic order for @${id}` : `Set sibling order for @${id} to ${result.position}`;
	if (result.state === "assigned") return `${result.assignee ? `Assigned @${id} to ${result.assignee}` : `Cleared assignment for @${id}`}${result.scope ? " · subtree" : ""} · generation ${result.fence}`;
	if (result.state === "succeeded") return `Delivered @${id} · independent acceptance pending`;
	return `${result.state === "queued" || result.state === "invalid_evidence" ? "Released" : "Cancelled"} @${id}`;
}

export function registerSharedTodo(pi: ExtensionAPI, project: ProjectDriver | undefined, actorFor: (ctx: ExtensionContext) => ProjectActor | undefined) {
	const checkout = project ? todoCheckout(project.root) : undefined;
	for (const event of ["session_before_switch", "session_before_branch", "session_before_tree", "session_before_shutdown"] as const) {
		pi.on(event, (_event, ctx) => {
			const root = actorFor(ctx)?.root;
			if (root) cancelTodoWrites(root);
		});
	}
	const z = pi.zod;
	pi.registerTool({
		name: "todo", label: "Todo", loadMode: "essential", approval: "write", strict: false,
		description: "Research Ultra Todo. init accepts list:[{phase,items}]. append adds stable @task IDs and can check the selected plan and expected revision. view shows the current plan and one next action. start claims an @id and returns a fence. done with the fence and result delivers it for independent review. assign takes task, expected revision, fence and exact Agent ID (or null). A group delegates its idle subtree. order takes task, expected revision and a positive integer position (lower ranks first) or null for automatic order. Use local:true for a private checklist and import with local:true for the original branch checklist. Publish explicitly shares the current private checklist as fresh work, into a new plan or an existing plan named by plan. Read skill://research-ultra for the tool and guide index.",
		parameters: z.object({ op: z.enum(["init", "append", "view", "start", "done", "drop", "rm", "release", "assign", "import", "publish", "order"]).optional(),
			list: z.array(z.object({ phase: z.string(), items: z.array(z.string()) })).optional(), phase: z.string().optional(),
			items: z.array(z.string()).optional(), task: z.union([z.string(), z.array(z.string())]).optional(),
			fence: z.number().int().optional(), expected: z.number().int().optional(), to: z.string().nullable().optional(),
			plan: z.string().optional(), position: z.number().int().nullable().optional(),
			result: z.string().optional(), reason: z.string().optional(), local: z.boolean().optional(), replace: z.boolean().optional() }),
		execute: async (callId, input, signal, _update, ctx) => {
			try {
				let op = input.op;
				if (!op && input.list !== undefined) op = "init";
				if (!op && input.items?.length && input.phase) op = "append";
				if (input.local) {
					const privateScope = captureBranch(ctx.sessionManager, checkout ?? "", callId);
					const entries = ctx.sessionManager.getBranch();
					const current = journalPrivateSnapshot(entries);
					const phases = current?.phases;
					op ??= input.items?.length ? "init" : "view";
					if (op === "view") {
						const text = phases?.length ? phasesToMarkdown(phases) : "Private Todo is empty. Use local:true with init or import.";
						return { content: [{ type: "text" as const, text }], details: { op, privateTodo: true } };
					}
					const legacy = op === "import" ? importLegacyTodo(entries, ctx.sessionManager.getSessionId(), input.replace) : undefined;
					const updated = legacy?.phases ?? updatePrivateTodo(phases ?? [], { ...input, op });
					signal?.throwIfAborted();
					if (!privateScope.unchanged()) throw new Error("The session branch changed. Read the current Todo first.");
					if (!legacy || legacy.imported) pi.appendEntry(PRIVATE_TODO_ENTRY, { phases: updated, source: legacy?.origin ?? current?.origin });
					const text = legacy && !legacy.imported ? "The legacy checklist was already imported.\n" + phasesToMarkdown(updated) : phasesToMarkdown(updated);
					return { content: [{ type: "text" as const, text }], details: { op, privateTodo: true } };
				}
				if (op === "import") throw new Error("Use local:true to import a legacy checklist without granting shared acceptance.");
				if (!op && !input.items?.length && input.task === undefined && input.phase === undefined) op = "view";
				const actor = actorFor(ctx);
				if (!actor || !project || !checkout) throw new Error(todoBindingError(project));
				const inherit = op === "view" || op === "append" || !op && Boolean(input.items?.length);
				const own = captureBranch(ctx.sessionManager, checkout, callId);
				const selected = inherit ? callerBranch(own, actor, checkout) : own;
				const unchanged = () => {
					const current = actorFor(ctx);
					return !signal?.aborted && current?.session === actor.session && current.root === actor.root &&
						current.native === actor.native && current.parent === actor.parent && selected.unchanged();
				};
				const scope = todoScope(project, ctx, actor, { branch: selected.branch, unchanged }, signal);
				await scope.authorize();
				if (!op && input.items?.length) {
					const snapshot = await actorTodoSnapshot(project, actor, signal, true);
					scope.check();
					if (selectTodoRoot(todoView(snapshot), actor.root, scope.branch)) throw new Error("Specify init or append for an existing research plan.");
					op = "init";
				}
				if (op === "view") {
					const board = await actorTodoBoard(project, actor, scope, signal);
					return { content: [{ type: "text" as const, text: board.todo || "Todo list is empty." }],
						details: { op, plan: board.plan, revision: board.revision, nextAction: board.nextAction } };
				}
				const request = `native-${createHash("sha256").update(JSON.stringify([actor.session, callId])).digest("hex").slice(0, 32)}`;
				const result = await runSharedTodo(project, ctx, actor, { branch: scope.branch, unchanged }, request, { ...input, op }, signal);
				const { mutation, createdDefault } = result;
				let text = todoMutationText(mutation);
				if ((op === "init" || op === "publish" && input.plan === undefined || createdDefault && actor.depth === 0) && mutation.plan) {
					if (unchanged() && scope.branch.root !== mutation.plan) {
						try {
							cancelTodoWrites(actor.root);
							pi.appendEntry(PLAN_ENTRY, { ...withTodoRoot(scope.branch, mutation.plan), checkout });
						} catch { text += "\nThe shared plan was committed. Its session selection could not be saved."; }
					} else if (!unchanged()) text += "\nThe session branch changed before the new plan could be selected.";
				}
				return { content: [{ type: "text" as const, text }], details: { op, sharedTodo: mutation } };
			} catch (error) {
				signal?.throwIfAborted();
				return { content: [{ type: "text" as const, text: error instanceof Error ? error.message : "Todo operation failed." }], isError: true };
			}
		},
	});
}
