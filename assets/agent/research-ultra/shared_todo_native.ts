import { AgentRegistry, type ExtensionAPI, type ExtensionContext, type SessionEntry } from "@oh-my-pi/pi-coding-agent";
import { isAgentViewSession, isLocalAgentSession } from "@oh-my-pi/pi-coding-agent/session/agent-session-handle";
import { todoTaskTargets, type TodoPhase } from "@oh-my-pi/pi-coding-agent/tools/details/todo";
import { getLatestTodoPhasesFromEntries, USER_TODO_EDIT_CUSTOM_TYPE } from "@oh-my-pi/pi-coding-agent/tools/todo";
import { createHash } from "node:crypto";
import { resolve } from "node:path";
import type { TaskSnapshot } from "./control_center_tasks";
import { todoView, type TodoNode, type TodoOwnerInfo } from "./control_center_todo";
import { EMPTY_PLAN, PLAN_ENTRY, explicitTodoTarget, parseBranchPlan, selectTodoRoot, sharedTodoTarget, todoStateLabel,
	unifiedPlan, withTodoRoot, type BranchPlan, type UnifiedPlan } from "./shared_todo_plan";
import { inProject, projectRequest, projectTodos, type ProjectActor, type ProjectDriver } from "./research_project_client";

export interface NativeTodoArgs {
	op?: "init" | "append" | "view" | "start" | "done" | "drop" | "rm" | "release";
	list?: { phase: string; items: string[] }[];
	phase?: string;
	items?: string[];
	task?: string | string[];
	fence?: number;
	result?: string;
	reason?: string;
}

export function todoCheckout(root: string) {
	return createHash("sha256").update(resolve(root, ".ru-tasks", "state.sqlite")).digest("hex");
}

type Journal = Pick<ExtensionContext["sessionManager"], "getBranch" | "getLeafId" | "getSessionId">;

function planEntry(entry: SessionEntry, checkout: string): BranchPlan | undefined {
	if (entry.type !== "custom") return;
	const data = entry.customType === PLAN_ENTRY ? entry.data : entry.customType === USER_TODO_EDIT_CUSTOM_TYPE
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

function captureBranch(manager: Journal, checkout: string, callId?: string, ancestor = false): TodoWriteScope {
	const session = manager.getSessionId(), leaf = manager.getLeafId();
	const branch = journalTodoPlan(manager.getBranch(), checkout);
	return { branch, unchanged() {
		if (manager.getSessionId() !== session) return false;
		if (manager.getLeafId() === leaf) return true;
		if (leaf === null && ancestor) return false;
		const path = manager.getBranch();
		for (let i = path.length - 1; i >= 0; --i) {
			const entry = path[i]!;
			if (entry.id === leaf) return true;
			// The caller's own tool-start record is permitted. Parent branches can
			// append ordinary turns while a child is working, but cannot reselect.
			if (ancestor) {
				if (entry.type === "reset_boundary" || planEntry(entry, checkout)) return false;
			} else if (!callId || entry.type !== "custom" || entry.customType !== "tool_execution_start" ||
				(entry.data as { toolCallId?: string } | undefined)?.toolCallId !== callId) return false;
		}
		return leaf === null;
	} };
}

const MARK: Partial<Record<TodoNode["state"], string>> = { running: "/", claimed: "/", delivered: "x", verified: "x", cancelled: "-" };
const LEGACY_MARK = { pending: " ", in_progress: "/", completed: "x", abandoned: "-" } as const;
const line = (value: string) => Bun.stripANSI(value).replace(/[\x00-\x1f\x7f-\x9f]/g, " ");

function todoMarkdown(plan: UnifiedPlan) {
	const out: string[] = [];
	for (const stage of plan.stages) {
		if (out.length) out.push("");
		out.push(`# ${line(stage.title)}${stage.shared ? ` · @${stage.shared.task.id}` : ""}`);
		const stack = stage.children.map(item => ({ item, depth: 0 })).reverse();
		while (stack.length) {
			const { item, depth } = stack.pop()!;
			const indent = "  ".repeat(depth);
			const entry = item.shared;
			if (entry?.state === "group") out.push(`${indent}- @${entry.task.id} ${line(item.title)}`);
			else if (entry) {
				const { task, state, owner, assignee } = entry;
				const marker = MARK[state] ?? " ";
				const actor = owner ? ` · ${entry.ownerSource === "finish" ? "delivered by" : "owner"} ${line(owner.name)}`
					: assignee ? ` · offered to ${line(assignee.name)}` : "";
				const fence = entry.claimFence === undefined ? "" : ` · fence ${entry.claimFence}`;
				const blocked = task.blocked ? ` · ${line(task.blocked)}` : "";
				const checkpoint = task.parked ? ` · checkpoint revision ${task.parked}` : "";
				const ready = task.ready == null ? "" : ` · scheduler ready at ${new Date(task.ready * 1000).toISOString()}`;
				const status = entry.ownerSource === "claim" && owner?.status ? ` · owner status ${line(owner.status)}` : "";
				out.push(`${indent}- [${marker}] @${task.id} ${line(item.title)} · ${todoStateLabel(entry, "en").toLowerCase()}${actor}${fence}${blocked}${checkpoint}${ready}${status}`);
			} else if (item.local) out.push(`${indent}- [${LEGACY_MARK[item.local.status]}] ${line(item.title)}`);
			for (let j = item.children.length - 1; j >= 0; --j) stack.push({ item: item.children[j]!, depth: depth + 1 });
		}
	}
	if (plan.missing.length) out.push(`Shared tasks unavailable: ${plan.missing.map(id => `@${id}`).join(", ")}`);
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

export async function readTodoMarkdown(project: ProjectDriver, ctx: ExtensionContext, branch: BranchPlan, root: string, signal?: AbortSignal) {
	const phases = getLatestTodoPhasesFromEntries(ctx.sessionManager.getBranch());
	const snapshot = await projectTodos(project, signal);
	return todoMarkdown(unifiedPlan(phases, todoView(snapshot, ownerStatuses(snapshot, root)), root, branch));
}

export async function readTodoBoard(project: ProjectDriver, ctx: ExtensionContext, actor: ProjectActor, callId: string, signal?: AbortSignal) {
	const checkout = todoCheckout(project.root);
	const scope = callerBranch(captureBranch(ctx.sessionManager, checkout, callId), actor, checkout);
	const snapshot = await projectRequest<TaskSnapshot>(project, actor, "todo_board", {}, signal);
	const bound = await inProject(project, ctx);
	signal?.throwIfAborted();
	if (!bound || ctx.sessionManager.getSessionId() !== actor.session || !scope.unchanged()) {
		throw new Error("The session branch changed. Read the current Todo first.");
	}
	const view = todoView(snapshot, ownerStatuses(snapshot, actor.root));
	const plan = unifiedPlan([], view, actor.root, scope.branch);
	const version = plan.root ? view?.nodes.get(plan.root)?.task.revision : undefined;
	return { plan: plan.root ?? null, revision: version ?? null, todo: todoMarkdown(plan) };
}

export interface TodoMutation {
	plan?: string;
	tasks: string[];
	fence?: number;
	state?: string;
}

export interface TodoCommandResult { mutation: TodoMutation; createdDefault?: boolean }

export async function runSharedTodo(project: ProjectDriver, ctx: ExtensionContext, actor: ProjectActor, scope: TodoWriteScope,
	request: string, args: NativeTodoArgs, signal?: AbortSignal, operator = false): Promise<TodoCommandResult | undefined> {
	// The caller verifies the checkout. Recheck the session and selection after every await.
	const assertCurrent = () => {
		signal?.throwIfAborted();
		if (ctx.sessionManager.getSessionId() !== actor.session || !scope.unchanged()) {
			throw new Error("The session branch changed. Read the current Todo first.");
		}
	};
	assertCurrent();
	if (args.op === "init" || args.op === "append") {
		const phases = args.op === "init" && args.list?.length ? args.list.map(item => ({ name: item.phase, items: item.items }))
			: args.items?.length ? [{ name: args.phase ?? "Tasks", items: args.items }] : [];
		if (args.op === "append" && phases.length === 0) throw new Error("Append needs at least one item.");
		if (args.op === "init" && args.list === undefined && phases.length === 0) throw new Error("Init needs a list or items.");
		let plan = args.op === "append" ? scope.branch.root : undefined;
		if (args.op === "append" && !plan) {
			const snapshot = await projectTodos(project, signal);
			plan = selectTodoRoot(todoView(snapshot), actor.root, scope.branch);
		}
		assertCurrent();
		const mutation = await projectRequest<TodoMutation>(project, actor, "todo_create", { request, plan, initial: args.op === "init", phases }, signal);
		return { mutation, createdDefault: args.op === "append" && plan === undefined };
	}
	if (args.op !== "start" && args.op !== "done" && args.op !== "drop" && args.op !== "rm" && args.op !== "release") return;
	const requested = args.task ?? args.items;
	if (requested === undefined) return;
	const snapshot = await projectTodos(project, signal);
	const rows = new Map(snapshot?.tasks.map(row => [row.id, row]));
	assertCurrent();
	const local = getLatestTodoPhasesFromEntries(ctx.sessionManager.getBranch());
	const phases: TodoPhase[] = [...local, { name: "Research", tasks: Array.from(rows.keys()).flatMap(id => [
		{ content: `@${id}`, status: "pending" as const }, { content: id, status: "pending" as const },
	]) }];
	const targets = todoTaskTargets(phases, requested);
	const id = sharedTodoTarget(targets, local, target => rows.has(target), explicitTodoTarget(requested));
	if (!id) return;
	const task = rows.get(id);
	if (!task || task.kind !== "research-agent" || task.group) throw new Error(`Unknown claimable task @${id}.`);
	if (args.op === "rm") throw new Error("Shared tasks remain in the project ledger. Use drop to cancel a task or focus to change the displayed plan.");
	if (args.op === "start") {
		const claim = await projectRequest<{ fence: number }>(project, actor, "claim", { task: id, expected: task.revision }, signal);
		return { mutation: { tasks: [id], fence: claim.fence, state: "claimed" } };
	}
	const fence = operator ? snapshot?.collaboration?.assignments.find(row => row.task === id)?.fence : args.fence;
	if (fence === undefined || !Number.isSafeInteger(fence) || fence < 0) throw new Error("Supply the current claim fence from todo start or research_project claim.");
	if (args.op === "done" && !args.result?.trim()) throw new Error("Supply the actual deliverable in result. Independent acceptance is recorded separately.");
	if (args.op === "drop" && !args.reason?.trim()) throw new Error("Supply a reason to cancel this shared task.");
	const action = args.op === "done" ? "finish" : args.op === "drop" ? "cancel" : "release";
	const parameters = action === "finish" ? { result: args.result } : action === "cancel" ? { reason: args.reason } : {};
	const result = await projectRequest<{ state: string; fence: number }>(project, actor, action, { task: id, fence, ...parameters }, signal);
	return { mutation: { tasks: [id], ...result } };
}

export function todoMutationText(result: TodoMutation) {
	if (result.plan) return `Shared plan @${result.plan}\n${result.tasks.map(id => `- Created @${id}`).join("\n")}`.trimEnd();
	const id = result.tasks[0];
	if (result.state === "claimed") return `Claimed @${id} · fence ${result.fence}`;
	if (result.state === "succeeded") return `Delivered @${id} · independent acceptance pending`;
	return `${result.state === "queued" || result.state === "invalid_evidence" ? "Released" : "Cancelled"} @${id}`;
}

export function registerSharedTodo(pi: ExtensionAPI, project: ProjectDriver | undefined, actorFor: (ctx: ExtensionContext) => ProjectActor | undefined) {
	const checkout = project ? todoCheckout(project.root) : undefined;
	const z = pi.zod;
	pi.registerTool({
		name: "todo", label: "Todo", loadMode: "essential", approval: "write", strict: false,
		description: "Track the current shared research plan. init takes list:[{phase,items}] or phase/items. append adds stable @task-IDs to the current plan. view lists the current shared status and owners. start claims one @id and returns a fence. done takes the @id, fence and result to deliver work. Independent acceptance is separate. Legacy session checklist items can still be addressed by full text.",
		parameters: z.object({ op: z.enum(["init", "append", "view", "start", "done", "drop", "rm", "release"]).optional(),
			list: z.array(z.object({ phase: z.string(), items: z.array(z.string()) })).optional(), phase: z.string().optional(),
			items: z.array(z.string()).optional(), task: z.union([z.string(), z.array(z.string())]).optional(),
			fence: z.number().int().optional(), result: z.string().optional(), reason: z.string().optional() }),
		execute: async (callId, input, signal, _update, ctx) => {
			const legacy = () => {
				if (!ctx.invokeTool) throw new Error("The native local checklist is unavailable in this session.");
				const { fence: _fence, result: _result, reason: _reason, ...args } = input;
				return ctx.invokeTool(args);
			};
			try {
				let op = input.op;
				if (!op && input.list !== undefined) op = "init";
				if (!op && input.items?.length && input.phase) op = "append";
				const explicit = explicitTodoTarget(input.task ?? (op && op !== "init" && op !== "append" ? input.items : undefined));
				const actor = actorFor(ctx);
				if (!actor || !project || !checkout) {
					if (explicit) throw new Error("Shared Todo is unavailable in this session. Select a bound project checkout.");
					return await legacy();
				}
				const inherit = op === "view" || op === "append" || !op && Boolean(input.items?.length);
				const own = captureBranch(ctx.sessionManager, checkout, callId);
				let scope: TodoWriteScope;
				try { scope = inherit ? callerBranch(own, actor, checkout) : own; }
				catch (error) {
					if (!explicit && !await inProject(project, ctx) && own.unchanged()) return await legacy();
					throw error;
				}
				const unchanged = () => !signal?.aborted && actorFor(ctx)?.root === actor.root && scope.unchanged();
				if (!await inProject(project, ctx)) {
					if (explicit) throw new Error("Session is outside the bound checkout.");
					if (!own.unchanged()) throw new Error("The session branch changed. Read the current Todo first.");
					return await legacy();
				}
				const assertCurrent = () => {
					if (!unchanged()) throw new Error("The session branch changed. Read the current Todo first.");
				};
				assertCurrent();
				if (!op && input.items?.length) {
					const snapshot = await projectTodos(project, signal);
					assertCurrent();
					if (selectTodoRoot(todoView(snapshot), actor.root, scope.branch)) throw new Error("Specify init or append for an existing research plan.");
					op = "init";
				}
				if (op === "view") {
					const text = await readTodoMarkdown(project, ctx, scope.branch, actor.root, signal);
					assertCurrent();
					return { content: [{ type: "text" as const, text: text || "Todo list is empty." }], details: { op } };
				}
				const request = `native-${createHash("sha256").update(JSON.stringify([actor.session, callId])).digest("hex").slice(0, 32)}`;
				const result = await runSharedTodo(project, ctx, actor, { branch: scope.branch, unchanged }, request, { ...input, op }, signal);
				if (!result) {
					if (explicit) throw new Error("Select a shared Todo operation and one @task ID.");
					return await legacy();
				}
				const { mutation, createdDefault } = result;
				let text = todoMutationText(mutation);
				if ((op === "init" || createdDefault && actor.depth === 0) && mutation.plan) {
					if (unchanged()) {
						try { pi.appendEntry(PLAN_ENTRY, { ...withTodoRoot(scope.branch, mutation.plan), checkout }); }
						catch { text += "\nThe shared plan was committed. Its session selection could not be saved."; }
					} else text += "\nThe session branch changed before the new plan could be selected.";
				}
				return { content: [{ type: "text" as const, text }], details: { op, sharedTodo: mutation } };
			} catch (error) {
				signal?.throwIfAborted();
				return { content: [{ type: "text" as const, text: error instanceof Error ? error.message : "Todo operation failed." }], isError: true };
			}
		},
	});
}
