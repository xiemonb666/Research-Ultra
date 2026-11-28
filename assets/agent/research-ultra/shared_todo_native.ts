import { AgentRegistry, type ExtensionAPI, type ExtensionContext } from "@oh-my-pi/pi-coding-agent";
import { todoTaskTargets, type TodoPhase } from "@oh-my-pi/pi-coding-agent/tools/details/todo";
import { getLatestTodoPhasesFromEntries, USER_TODO_EDIT_CUSTOM_TYPE } from "@oh-my-pi/pi-coding-agent/tools/todo";
import { createHash } from "node:crypto";
import { resolve } from "node:path";
import { todoView, type TodoNode, type TodoView } from "./control_center_todo";
import { EMPTY_PLAN, PLAN_ENTRY, parseBranchPlan, unifiedPlan, type BranchPlan } from "./shared_todo_plan";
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

function branchTodoPlan(ctx: Pick<ExtensionContext, "sessionManager">, checkout: string): BranchPlan {
	const entries = ctx.sessionManager.getBranch();
	for (let i = entries.length - 1; i >= 0; --i) {
		const entry = entries[i]!;
		if (entry.type === "reset_boundary") break;
		if (entry.type !== "custom") continue;
		const data = entry.customType === PLAN_ENTRY ? entry.data : entry.customType === USER_TODO_EDIT_CUSTOM_TYPE
			? (entry.data as { researchPlan?: unknown } | undefined)?.researchPlan : undefined;
		const plan = parseBranchPlan(data);
		if (plan?.checkout === checkout) return plan;
	}
	return EMPTY_PLAN;
}

const STATE: Record<TodoNode["state"], readonly [string, string]> = {
	group: [" ", ""], running: ["/", "running"], claimed: ["/", "claimed"], blocked: [" ", "blocked"],
	assigned: [" ", "assigned"], waiting: [" ", "queued"], delivered: ["x", "delivered · independent acceptance pending"],
	verified: ["x", "independently accepted"], cancelled: ["-", "cancelled"], other: [" ", ""],
};
const LEGACY_MARK = { pending: " ", in_progress: "/", completed: "x", abandoned: "-" } as const;
const line = (value: string) => Bun.stripANSI(value).replace(/[\x00-\x1f\x7f-\x9f]/g, " ");

function todoMarkdown(phases: TodoPhase[], view: TodoView | undefined, root: string, branch: BranchPlan, fences: ReadonlyMap<string, number>) {
	const plan = unifiedPlan(phases, view, root, branch);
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
				const [marker, status] = STATE[state];
				const actor = owner ? ` · ${task.finisher && !task.owner ? "delivered by" : "owner"} ${line(owner.name)}`
					: assignee ? ` · assigned to ${line(assignee.name)}` : "";
				const fence = state === "claimed" ? fences.get(task.id) : undefined;
				out.push(`${indent}- [${marker}] @${task.id} ${line(item.title)} · ${status || line(task.review ?? task.state)}${actor}${fence === undefined ? "" : ` · fence ${fence}`}`);
			} else if (item.local) out.push(`${indent}- [${LEGACY_MARK[item.local.status]}] ${line(item.title)}`);
			for (let j = item.children.length - 1; j >= 0; --j) stack.push({ item: item.children[j]!, depth: depth + 1 });
		}
	}
	return out.length ? `${out.join("\n")}\n` : "";
}

function callerBranch(ctx: ExtensionContext, actor: ProjectActor, checkout: string) {
	const own = branchTodoPlan(ctx, checkout);
	if (own !== EMPTY_PLAN || actor.depth === 0) return own;
	const registry = AgentRegistry.global();
	let parent = actor.parent;
	for (let depth = actor.depth; parent && depth > 0; depth--) {
		const ref = registry.get(parent);
		if (ref?.kind === "main" && ref.session?.sessionManager.getSessionId() === actor.root) {
			const manager = ref.session.sessionManager;
			return branchTodoPlan({ sessionManager: manager }, checkout);
		}
		parent = ref?.parentId;
	}
	return own;
}

export async function readTodoMarkdown(project: ProjectDriver, ctx: ExtensionContext, branch: BranchPlan, root: string, signal?: AbortSignal) {
	const snapshot = await projectTodos(project, signal);
	return todoMarkdown(getLatestTodoPhasesFromEntries(ctx.sessionManager.getBranch()), todoView(snapshot), root, branch,
		new Map(snapshot?.collaboration?.assignments.map(item => [item.task, item.fence])));
}

export interface TodoMutation {
	plan?: string;
	tasks: string[];
	fence?: number;
	state?: string;
}

export async function runSharedTodo(project: ProjectDriver, ctx: ExtensionContext, actor: ProjectActor, branch: BranchPlan,
	request: string, args: NativeTodoArgs, signal?: AbortSignal, operator = false): Promise<TodoMutation | undefined> {
	if (!await inProject(project, ctx)) throw new Error("Session is outside the bound checkout.");
	if (ctx.sessionManager.getSessionId() !== actor.session) throw new Error("The session changed. Read the current Todo first.");
	if (args.op === "init" || args.op === "append") {
		const phases = args.op === "init" && args.list?.length ? args.list.map(item => ({ name: item.phase, items: item.items }))
			: args.items?.length ? [{ name: args.phase ?? "Tasks", items: args.items }] : [];
		if (args.op === "append" && phases.length === 0) throw new Error("Append needs at least one item.");
		if (args.op === "init" && args.list === undefined && phases.length === 0) throw new Error("Init needs a list or items.");
		return projectRequest<TodoMutation>(project, actor, "todo_create", { request, plan: args.op === "append" ? branch.root : undefined,
			initial: args.op === "init", phases }, signal);
	}
	if (args.op !== "start" && args.op !== "done" && args.op !== "drop" && args.op !== "rm" && args.op !== "release") return;
	const requested = args.task ?? args.items;
	if (requested === undefined) return;
	const snapshot = await projectTodos(project, signal);
	const rows = new Map(snapshot?.tasks.map(row => [row.id, row]));
	const sharedPhases: TodoPhase[] = [{ name: "Research", tasks: Array.from(rows.keys()).flatMap(id => [
		{ content: `@${id}`, status: "pending" as const }, { content: id, status: "pending" as const },
	]) }];
	const targets = todoTaskTargets(sharedPhases, requested);
	const explicit = targets.filter(target => target.startsWith("@") || rows.has(target));
	if (explicit.length === 0) return;
	if (targets.length !== 1) throw new Error("Use one shared task ID per operation. Each claim has its own fence.");
	const target = explicit[0]!;
	const id = target.replace(/^@/, "");
	if (target === id && getLatestTodoPhasesFromEntries(ctx.sessionManager.getBranch()).some(phase => phase.tasks.some(item => item.content === id))) {
		throw new Error(`This ID also names a local checklist item. Use @${id} to select the shared task.`);
	}
	const task = rows.get(id);
	if (!task || task.kind !== "research-agent" || task.group) throw new Error(`Unknown claimable task @${id}.`);
	if (args.op === "rm") throw new Error("Shared tasks remain in the project ledger. Use drop to cancel a task or focus to change the displayed plan.");
	if (ctx.sessionManager.getSessionId() !== actor.session) throw new Error("The session changed. Read the current Todo first.");
	if (args.op === "start") {
		const claim = await projectRequest<{ fence: number }>(project, actor, "claim", { task: id, expected: task.revision }, signal);
		return { tasks: [id], fence: claim.fence, state: "claimed" };
	}
	const fence = operator ? snapshot?.collaboration?.assignments.find(row => row.task === id)?.fence : args.fence;
	if (fence === undefined || !Number.isSafeInteger(fence) || fence < 0) throw new Error("Supply the current claim fence from todo start or research_project claim.");
	if (args.op === "done" && !args.result?.trim()) throw new Error("Supply the actual deliverable in result. Independent acceptance is recorded separately.");
	if (args.op === "drop" && !args.reason?.trim()) throw new Error("Supply a reason to cancel this shared task.");
	const action = args.op === "done" ? "finish" : args.op === "drop" ? "cancel" : "release";
	const parameters = action === "finish" ? { result: args.result } : action === "cancel" ? { reason: args.reason } : {};
	const result = await projectRequest<{ state: string; fence: number }>(project, actor, action, { task: id, fence, ...parameters }, signal);
	return { tasks: [id], ...result };
}

export function todoMutationText(result: TodoMutation) {
	if (result.plan) return `Shared plan @${result.plan}\n${result.tasks.map(id => `- Created @${id}`).join("\n")}`.trimEnd();
	const id = result.tasks[0];
	if (result.state === "claimed") return `Claimed @${id} · fence ${result.fence}`;
	if (result.state === "succeeded") return `Delivered @${id} · independent acceptance pending`;
	return `${result.state === "queued" || result.state === "invalid_evidence" ? "Released" : "Cancelled"} @${id}`;
}

export function registerSharedTodo(pi: ExtensionAPI, project: ProjectDriver, actorFor: (ctx: ExtensionContext) => ProjectActor | undefined) {
	const checkout = todoCheckout(project.root);
	const z = pi.zod;
	pi.registerTool({
		name: "todo", label: "Todo", loadMode: "essential", approval: "write", strict: false,
		description: "Track the current research plan. init takes list:[{phase,items}] or phase/items; append takes phase/items and returns stable @task-IDs. view lists the current shared status and owners. start claims one @id and returns a fence. done takes the @id, fence and result to deliver work. Independent acceptance is separate. Legacy session checklist items can still be addressed by full text.",
		parameters: z.object({ op: z.enum(["init", "append", "view", "start", "done", "drop", "rm"]).optional(),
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
				const actor = actorFor(ctx);
				if (!actor || !await inProject(project, ctx)) return await legacy();
				const branch = callerBranch(ctx, actor, checkout);
				const leaf = ctx.sessionManager.getLeafId();
				let op = input.op;
				if (!op && input.list?.length) op = "init";
				if (!op && input.items?.length) {
					if (input.phase) op = "append";
					else if (!await readTodoMarkdown(project, ctx, branch, actor.root, signal)) op = "init";
					else throw new Error("Specify init or append for an existing research plan.");
				}
				if (op === "view") {
					const text = await readTodoMarkdown(project, ctx, branch, actor.root, signal);
					return { content: [{ type: "text" as const, text: text || "Todo list is empty." }], details: { op } };
				}
				const request = `native-${createHash("sha256").update(JSON.stringify([actor.session, callId])).digest("hex").slice(0, 32)}`;
				const result = await runSharedTodo(project, ctx, actor, branch, request, { ...input, op }, signal);
				if (!result) return await legacy();
				if (result.plan && branch.root !== result.plan && ctx.sessionManager.getSessionId() === actor.session && ctx.sessionManager.getLeafId() === leaf) {
					pi.appendEntry(PLAN_ENTRY, { checkout, root: result.plan, placements: branch.placements });
				}
				return { content: [{ type: "text" as const, text: todoMutationText(result) }], details: { op, sharedTodo: result } };
			} catch (error) {
				signal?.throwIfAborted();
				return { content: [{ type: "text" as const, text: error instanceof Error ? error.message : "Todo operation failed." }], isError: true };
			}
		},
	});
}
