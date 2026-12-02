import type { TodoPhase } from "@oh-my-pi/pi-coding-agent/tools/details/todo";
import { language, term, tr } from "./control_center_i18n";
import type { PanelBrowser, PanelItem } from "./control_center_panels";
import type { TaskRow } from "./control_center_tasks";
import type { TodoEvidence, TodoNode, TodoOwner, TodoView } from "./control_center_todo";
import type { Row, Section, Tone } from "./control_center_view";

export const PLAN_ENTRY = "research-ultra:todo-plan:v1";
export const PRIVATE_TODO_ENTRY = "research-ultra:todo-private:v1";
export const SHARED_TASK_ID = /^[a-z0-9][a-z0-9_-]{0,71}$/;
export interface PlanPlacement { task: string; phase?: string; plan?: string | null }
export const TODO_FOCI = ["whole", "mine", "session"] as const;
export type TodoFocus = typeof TODO_FOCI[number];
export interface BranchPlan { root?: string; checkout?: string; focus?: TodoFocus; placements: PlanPlacement[] }
export const EMPTY_PLAN: BranchPlan = { placements: [] };

export function parseBranchPlan(data: unknown): BranchPlan | undefined {
	if (!data || typeof data !== "object") return;
	const { root, checkout, focus, placements } = data as Partial<Record<"root" | "checkout" | "focus" | "placements", unknown>>;
	if (root !== undefined && (typeof root !== "string" || !SHARED_TASK_ID.test(root))) return;
	if (checkout !== undefined && (typeof checkout !== "string" || !/^[a-f0-9]{64}$/u.test(checkout))) return;
	if (focus !== undefined && focus !== "mine" && focus !== "session" && focus !== "whole") return;
	if (!Array.isArray(placements) || placements.length > 512) return;
	const ids = new Set<string>();
	for (const row of placements) {
		if (!row || typeof row.task !== "string" || !SHARED_TASK_ID.test(row.task) ||
			(row.phase !== undefined && (typeof row.phase !== "string" || row.phase.length > 1024)) ||
			(row.plan != null && (typeof row.plan !== "string" || !SHARED_TASK_ID.test(row.plan)))) return;
		const key = `${row.plan === undefined ? root ?? "" : row.plan ?? ""}:${row.task}`;
		if (ids.has(key)) return;
		ids.add(key);
	}
	return { root, checkout, ...(focus === undefined ? {} : { focus }), placements };
}

export function withTodoRoot(branch: BranchPlan, root: string | undefined, previous = branch.root): BranchPlan {
	if (branch.root === root) return branch;
	return { ...branch, root, placements: branch.placements.map(row =>
		row.plan === undefined ? { ...row, plan: branch.root ?? previous ?? null } : row) };
}

export function placementRoot(branch: BranchPlan, row: PlanPlacement, current = branch.root): string | undefined {
	return row.plan === undefined ? branch.root ?? current : row.plan ?? undefined;
}

export function selectTodoRoot(view: TodoView | undefined, session: string, branch: BranchPlan): string | undefined {
	if (branch.root || !view) return branch.root;
	let best: string | undefined;
	let rank = 0;
	for (let i = view.order.length - 1; i >= 0; --i) {
		const id = view.order[i]!;
		const candidate = view.nodes.get(id)!;
		const ownScope = candidate.scopeRoot === id && candidate.scopeOwner?.session === session;
		if ((!ownScope && (candidate.parent !== null || candidate.creatorRoot !== session)) || candidate.task.kind !== "research-agent") continue;
		const { total, counts } = candidate;
		const open = total - counts.delivered - counts.verified - counts.cancelled - counts.other;
		const score = (counts.running || counts.claimed || counts.owner_unknown || candidate.task.state === "claimed" ? 4 : open > 0 ? 2 : 0)
			+ (candidate.state === "group" ? 2 : 1) + (ownScope ? 8 : 0);
		if (score > rank) { best = id; rank = score; }
	}
	return best;
}

export function explicitTodoTarget(requested: string | readonly string[] | undefined): boolean {
	const marked = (value: string) => /(?:^|[;,\r\n])\s*["'`]?@/u.test(value);
	return typeof requested === "string" ? marked(requested) : requested?.some(marked) ?? false;
}

export function sharedTodoTarget(targets: readonly string[], local: readonly TodoPhase[], has: (id: string) => boolean, explicit: boolean): string | undefined {
	const target = targets.find(item => item.startsWith("@") || has(item));
	if (!target && !explicit) return;
	if (!target || targets.length !== 1) throw new Error("Use one shared task ID per operation. Each claim has its own fence.");
	if (target.startsWith("@")) {
		const id = target.slice(1);
		if (!SHARED_TASK_ID.test(id)) throw new Error("Use a single @shared-task-id.");
		return id;
	}
	if (local.some(phase => phase.tasks.some(item => item.content === target))) {
		throw new Error(`This ID also names a local checklist item. Use @${target} to select the shared task.`);
	}
	return target;
}

interface PlanNode {
	id: string;
	title: string;
	children: PlanNode[];
	shared?: TodoNode;
	local?: TodoPhase["tasks"][number];
	linkTarget?: TodoNode;
	phase: boolean;
	active: boolean;
	done: number;
	delivered: number;
	blocked: number;
	cancelled: number;
	total: number;
	link?: TaskRow["deps"][number];
}

export interface UnifiedPlan {
	root?: string;
	shared: boolean;
	focus: TodoFocus;
	nextAction: TodoNextAction | null;
	legacy?: PlanNode;
	stages: PlanNode[];
	background?: PlanNode;
	history: PlanNode[];
	active?: PlanNode;
	done: number;
	delivered: number;
	blocked: number;
	cancelled: number;
	total: number;
	missing: string[];
	historyCount: number;
}

interface TodoNextAction {
	task: string;
	revision: number;
	action: "claim" | "review" | "unblock" | "check";
	role: string;
	criterion: string | null;
	blocker: string | null;
	evidence: readonly TodoEvidence[] | null;
	source: { tool: "research_lookup"; operation: "board"; data: { task: string; revision: number } };
}

const localize = (zh: string, en: string) => language() === "zh-CN" ? zh : en;

export function todoFocusLabel(focus: TodoFocus) {
	switch (focus) {
		case "mine": return localize("我的", "Mine");
		case "session": return localize("本会话", "This session");
		case "whole": return localize("整个计划", "Whole plan");
	}
}

type FormatPhase = (name: string, position: number) => string;
interface TextLayout {
	measure: (text: string) => number;
	truncate: (text: string, width: number) => string;
	wrap: (text: string, width: number) => readonly string[];
}
const clean = (value: string) => Bun.stripANSI(value).replace(/[\r\n\t]/gu, " ").replace(/[\x00-\x1f\x7f-\x9f]/gu, "");

function node(id: string, title: string, phase = false): PlanNode {
	return { id, title, phase, children: [], done: 0, delivered: 0, blocked: 0, cancelled: 0, total: 0, active: false };
}

function matchesFocus(node: TodoNode, focus: TodoFocus, session: string, actor: string | undefined) {
	const matches = (person?: TodoOwner) => Boolean(person && (focus === "mine" ? person.id === actor : (person.root ?? person.session) === session));
	if (matches(node.owner) || matches(node.assignee) || matches(node.scopeOwner)) return true;
	if (node.scopeOwner || node.owner || node.assignee) return false;
	return focus === "mine" ? matches(node.creator) : node.creatorRoot === session;
}

function nextStep(entry: TodoNode | undefined): [rank: number, action: TodoNextAction["action"], blocker: string | null] | undefined {
	if (!entry?.task.todo || entry.task.revision === undefined) return;
	if (entry.task.blocked) return [3, "unblock", entry.task.blocked];
	switch (entry.state) {
		case "ready": case "parked": case "assigned": return [5, "claim", null];
		case "delivered": return [4, "review", null];
		case "claimed": case "running": return [2, "check", "work is in progress"];
		case "owner_unknown": return [2, "check", "current claim owner status is unknown"];
		case "other": return [1, "unblock", entry.task.review ?? entry.task.reason ?? entry.task.state];
	}
}

export function unifiedPlan(local: readonly TodoPhase[], view: TodoView | undefined, session: string, plan: BranchPlan, actor?: string): UnifiedPlan {
	const focus = plan.focus ?? "whole";
	const selectedPlan = selectTodoRoot(view, session, plan);
	const shared = Boolean(view?.shared || selectedPlan || plan.placements.length);
	const localStages = local.map((phase, index) => {
		const stage = node(`local-phase:${index}`, phase.name, true);
		stage.children = phase.tasks.map((item, itemIndex) => {
			const step = node(`local:${index}:${itemIndex}`, item.content);
			step.local = item;
			step.total = 1;
			step.done = Number(item.status === "completed");
			step.cancelled = Number(item.status === "abandoned");
			step.active = item.status === "in_progress";
			return step;
		});
		return stage;
	}).filter(stage => stage.children.length > 0);
	const stages: PlanNode[] = shared ? [] : localStages;
	const legacy = shared && localStages.length ? node("legacy-checklist", localize("私有清单（仅此分支）", "Private checklist (this branch only)"), true) : undefined;
	if (legacy) legacy.children = localStages;
	const included = new Set<string>();
	const pending: string[] = [];
	const placements = new Map<string, string | undefined>();
	if (selectedPlan) for (const row of plan.placements) {
		if (placementRoot(plan, row, selectedPlan) === selectedPlan) placements.set(row.task, row.phase);
	}
	const missing: string[] = [];
	if (selectedPlan) {
		if (view?.nodes.has(selectedPlan)) pending.push(selectedPlan);
		else missing.push(selectedPlan);
	}
	for (const id of placements.keys()) {
		if (id === selectedPlan) continue;
		if (view?.nodes.has(id)) pending.push(id);
		else missing.push(id);
	}
	while (pending.length) {
		const id = pending.pop()!;
		if (included.has(id)) continue;
		included.add(id);
		const entry = view!.nodes.get(id)!;
		for (const child of entry.children) pending.push(child);
	}
	const focused = new Set<string>();
	if (view && focus !== "whole") {
		for (let index = view.order.length - 1; index >= 0; index--) {
			const id = view.order[index]!;
			if (!included.has(id)) continue;
			const entry = view.nodes.get(id)!;
			if (entry.children.some(child => focused.has(child)) || matchesFocus(entry, focus, session, actor)) focused.add(id);
		}
	}
	const roots = new Map<string, PlanNode>();
	const history: PlanNode[] = [];
	const background = node("background", localize("后台实验", "Background experiments"), true);
	const historical = new Map<string, PlanNode>();
	let historyCount = 0;
	for (const id of view?.order ?? []) {
		if (focus !== "whole" && !focused.has(id)) continue;
		const entry = view!.nodes.get(id)!;
		const result = node(`task:${id}`, entry.task.title || id, entry.state === "group");
		result.shared = entry;
		result.active = entry.state === "running" || entry.state === "claimed" && entry.owner?.status === "running";
		if (entry.state !== "group") {
			result.total = 1;
			result.done = Number(entry.state === "verified");
			result.delivered = Number(entry.state === "delivered");
			result.blocked = Number(entry.state === "blocked");
			result.cancelled = Number(entry.state === "cancelled");
		}
		if (included.has(id)) roots.set(id, result);
		else if (entry.task.kind !== "research-agent" && (entry.task.state === "running" || entry.task.state === "external" || entry.task.state === "uncertain")) {
			background.children.push(result);
			historyCount += result.total;
		}
		else {
			historical.set(id, result);
			historyCount += result.total;
		}
	}
	// A bound phase label arranges shared references without joining them to a local phase by name.
	const sharedPhases = new Map<string, PlanNode>();
	function phase(title: string, bound = false) {
		const key = `${bound ? "linked" : "phase"}:${title}`;
		const existing = sharedPhases.get(key);
		if (existing) return existing;
		const stage = node(key, title, true);
		sharedPhases.set(key, stage);
		stages.push(stage);
		return stage;
	}
	for (const [id, item] of roots) {
		const shared = item.shared!;
		const parent = id !== selectedPlan && shared.parent ? roots.get(shared.parent) : undefined;
		const placement = placements.get(id);
		if (placement !== undefined && id !== selectedPlan) phase(placement, true).children.push(item);
		else if (parent) parent.children.push(item);
		else if (item.phase) stages.push(item);
		else phase(shared.phase ?? localize("科研任务", "Research tasks")).children.push(item);
		for (const edge of shared.task.deps) {
			const related = view?.nodes.get(edge.task);
			if (!related) continue;
			const reference = node(`dependency:${id}:${edge.task}:${edge.require}:${edge.path ?? ""}`, related.task.title || edge.task);
			reference.link = edge;
			reference.linkTarget = related;
			item.children.push(reference);
		}
	}
	for (const item of historical.values()) {
		const shared = item.shared!;
		const parent = shared.parent ? historical.get(shared.parent) : undefined;
		if (parent) parent.children.push(item);
		else history.push(item);
	}
	const current = stages.filter(stage => stage.children.length > 0 || stage.shared);
	let selected: PlanNode | undefined;
	let pendingTask: PlanNode | undefined;
	let rank = 0;
	let nextAction: TodoNextAction | null = null;
	let actionRank = 0;
	const order = [...current].reverse();
	const all: PlanNode[] = [];
	while (order.length) {
		const item = order.pop()!;
		all.push(item);
		const entry = item.shared;
		const step = nextStep(entry);
		if (step && step[0] > actionRank) {
			const [score, action, blocker] = step;
			const { id: task, revision } = entry!.task;
			const { criterion, evidence, role } = entry!.task.todo!;
			const data = { task, revision: revision! };
			actionRank = score;
			nextAction = { ...data, action, role: action === "review" ? "independent reviewer" : role, criterion, blocker, evidence,
				source: { tool: "research_lookup", operation: "board", data } };
		}
		const score = item.active ? 4 : item.shared?.state === "claimed" ? 3
			: item.shared?.state === "ready" || item.shared?.state === "parked" ? 2 : 0;
		if (score > rank) { selected = item; rank = score; }
		if (pendingTask === undefined && item.total > item.done + item.cancelled) pendingTask = item;
		for (let i = item.children.length - 1; i >= 0; --i) order.push(item.children[i]!);
	}
	for (let i = all.length - 1; i >= 0; --i) {
		const item = all[i]!;
		for (const child of item.children) {
			item.done += child.done;
			item.delivered += child.delivered;
			item.blocked += child.blocked;
			item.cancelled += child.cancelled;
			item.total += child.total;
			item.active ||= child.active;
		}
	}
	// An explicit plan root is a container. Its immediate phase groups carry
	// the same Roman numerals and per-phase counters as native phases.
	const root = selectedPlan ? roots.get(selectedPlan) : undefined;
	if (root?.phase && root.children.length && root.children.every(item => item.phase)) {
		const index = current.indexOf(root);
		if (index >= 0) current.splice(index, 1, ...root.children);
	}
	return { root: selectedPlan, shared, focus, nextAction, legacy, stages: current, background: background.children.length ? background : undefined, history,
		active: selected ?? pendingTask, done: current.reduce((sum, stage) => sum + stage.done, 0),
		delivered: current.reduce((sum, stage) => sum + stage.delivered, 0), blocked: current.reduce((sum, stage) => sum + stage.blocked, 0),
		cancelled: current.reduce((sum, stage) => sum + stage.cancelled, 0),
		total: current.reduce((sum, stage) => sum + stage.total, 0), missing, historyCount };
}

function marker(item: PlanNode): string {
	if (item.link) return "↳";
	if (item.local?.status === "abandoned" || item.shared?.state === "cancelled") return "⊘";
	if (item.shared?.state === "delivered") return "◫";
	if (item.shared?.state === "other") return "!";
	if (item.shared?.state === "blocked" || item.shared?.state === "claimed" && !item.active) return "◷";
	if (item.shared?.state === "owner_unknown") return "?";
	if (item.shared?.state === "parked") return "Ⅱ";
	if (item.shared?.state === "assigned") return "◇";
	if (item.local?.status === "completed" || item.shared?.state === "verified") return "☑";
	return item.active ? "●" : "☐";
}

export function todoStateLabel(entry: TodoNode, locale = language()): string {
	const zh = locale === "zh-CN";
	switch (entry.state) {
		case "group": return zh ? "阶段" : "Group";
		case "running": return entry.task.kind === "research-agent" ? (zh ? "执行中" : "Working") : (zh ? "计算中" : "Computing");
		case "claimed": return zh ? "已认领" : "Claimed";
		case "owner_unknown": return zh ? "认领保留 · 认领者状态未知" : "Claim held · owner status unknown";
		case "blocked": return zh ? "受阻" : "Blocked";
		case "assigned": return zh ? "已指派 · 未认领" : "Offered · unclaimed";
		case "ready": return zh ? "可认领" : "Can claim";
		case "parked": return zh ? "已保存检查点并暂存" : "Checkpoint parked";
		case "waiting": return entry.task.ready == null ? (zh ? "排队中" : "Queued") : (zh ? "可调度" : "Ready for scheduler");
		case "delivered": return zh ? "已交付 · 待独立验收" : "Delivered · independent acceptance pending";
		case "verified": return zh ? "已独立验收" : "Independently accepted";
		case "cancelled": return zh ? "已取消" : "Cancelled";
		case "other": return clean(zh ? term(entry.task.review ?? entry.task.state) : entry.task.review ?? entry.task.state);
	}
}

function attribution(item: PlanNode): string {
	const entry = item.shared ?? item.linkTarget;
	if (item.phase || entry?.state === "group") return entry?.scopeOwner ? `${localize("负责人", "managed by")} ${clean(entry.scopeOwner.label)}` : "";
	if (item.local) return localize("当前会话 · 无共享认领", "current session · no shared claim");
	const status = entry ? todoStateLabel(entry) : "";
	if (entry?.owner) {
		const role = entry.ownerSource === "finish" ? localize("交付者", "finished by") : localize("认领者", "claimed by");
		return `${role} ${clean(entry.owner.label)} · ${status}`;
	}
	if (entry?.assignee) return `${localize("指派给", "assigned to")} ${clean(entry.assignee.label)} · ${status}`;
	if (entry) {
		const { task } = entry;
		const queued = task.state === "queued" || task.state === "waiting" || task.state === "blocked";
		if (task.kind === "research-agent") return status;
		if (task.reference) return `${status} · ${localize("已接纳原生作业", "native adopted")} · ${clean(task.reference)}`;
		if (queued) return `${status} · ${localize("等待队列调度", "awaiting queue")}`;
		if (entry.state === "running" || task.state === "uncertain" || task.exit_code != null) {
			return `${status} · ${localize("调度器管理", "scheduler-managed")}`;
		}
	}
	return localize("缺少归属记录", "attribution unavailable");
}

function progressLabel(item: Pick<PlanNode, "done" | "total" | "delivered" | "blocked" | "cancelled">, shared: boolean) {
	return `${item.done}/${item.total} ${shared ? localize("已验收", "verified") : localize("已勾选", "checked")}` +
		(item.delivered ? ` · ${item.delivered} ${localize("待验收", "awaiting review")}` : "") +
		(item.blocked ? ` · ${item.blocked} ${localize("受阻", "blocked")}` : "") +
		(item.cancelled ? ` · ${item.cancelled} ${localize("取消", "cancelled")}` : "");
}

function phaseTitle(item: PlanNode, index: number, count: number, formatPhase: FormatPhase, shared: boolean) {
	const title = clean(item.title), owner = attribution(item);
	return `${count > 1 ? formatPhase(title, index + 1) : title} · ${progressLabel(item, shared)}${owner ? ` · ${owner}` : ""}`;
}

export function planHud(plan: UnifiedPlan, width: number, height: number, expanded: boolean, detailed: boolean, textLayout: TextLayout, formatPhase: FormatPhase): Row[] {
	const { measure: visibleWidth, truncate, wrap } = textLayout;
	const header = plan.shared ? localize("TODO · 当前科研计划", "TODO · Current research plan") + (plan.focus === "whole" ? "" : ` · ${todoFocusLabel(plan.focus)}`)
		: localize("TODO · 私有清单", "TODO · Private checklist");
	if (!plan.stages.length && !plan.missing.length) return [{ text: truncate(localize("TODO · 尚无当前任务", "TODO · No tasks in this plan"), width), tone: "dim" }];
	const focus = plan.active;
	if (height < 18 && !expanded) {
		const title = `TODO ${progressLabel(plan, plan.shared)}`;
		const who = focus ? attribution(focus) : "";
		const suffix = who ? ` [${truncate(who, Math.max(7, Math.floor(width / 3)))}]` : "";
		const room = width - visibleWidth(title) - visibleWidth(suffix) - 7;
		return [{ text: truncate(focus && room > 3 ? `${title} · ${marker(focus)} ${truncate(clean(focus.title), room)}${suffix}` : title, width), tone: "accent" }];
	}
	const rows: Row[] = [{ text: truncate(header, width), tone: "accent" }];
	const path = new Set<PlanNode>();
	if (focus) {
		const stack = plan.stages.map(item => ({ item, parent: undefined as PlanNode | undefined }));
		const parents = new Map<PlanNode, PlanNode | undefined>();
		while (stack.length) {
			const { item, parent } = stack.pop()!;
			parents.set(item, parent);
			if (item === focus) {
				for (let current: PlanNode | undefined = item; current; current = parents.get(current)) path.add(current);
				break;
			}
			for (const child of item.children) stack.push({ item: child, parent: item });
		}
	}
	const activeStage = plan.stages.findIndex(stage => path.has(stage));
	const first = expanded || activeStage <= 0 ? 0 : activeStage;
	const stageCap = expanded ? Math.max(2, Math.floor(height / 2)) : 5;
	const end = Math.min(first + stageCap, plan.stages.length);
	const limit = Math.max(2, Math.floor(height / (expanded ? 1.7 : 2.4)));
	let remaining = Math.max(2, limit - (end - first));
	const next = (item: PlanNode, depth: number, tail: boolean): boolean => {
		if (remaining <= 0) return false;
		remaining--;
		const columnDepth = Math.max(0, Math.floor((width - 21) / 3));
		const indent = "│  ".repeat(Math.min(depth, columnDepth)) + (depth > columnDepth ? "… " : "");
		const branch = indent + (tail ? "└─ " : "├─ ") + (item.phase ? "" : `${marker(item)} `);
		const owner = attribution(item);
		const body = clean(item.title) + (item.link ? ` · ${term(item.link.require)} → ${item.link.task}` : "");
		const count = item.phase ? ` · ${progressLabel(item, plan.shared)}` : "";
		const tone: Tone | undefined = item.active ? "accent" : item.shared?.state === "verified" ? "success"
			: item.shared?.state === "blocked" ? "warning" : undefined;
		const cap = Math.max(4, width - visibleWidth(branch) - visibleWidth(owner) - visibleWidth(count) - Number(Boolean(owner)));
		if ((detailed || expanded) && visibleWidth(body) > cap && remaining > 1) {
			const follow = " ".repeat(visibleWidth(branch));
			const wrapped = wrap(body, cap);
			rows.push({ text: truncate(`${branch}${wrapped[0] ?? ""}${count}${owner ? ` ${owner}` : ""}`, width), tone });
			for (const line of wrapped.slice(1, remaining)) {
				rows.push({ text: truncate(follow + line, width), tone });
				remaining--;
			}
		} else rows.push({ text: truncate(`${branch}${truncate(body, cap)}${count}${owner ? ` ${owner}` : ""}`, width), tone });
		if (expanded || item.active || path.has(item)) {
			for (let i = 0; i < item.children.length; i++) {
				if (!next(item.children[i]!, depth + 1, i === item.children.length - 1)) return false;
			}
		}
		return true;
	};
	let omitted = first > 0 || end < plan.stages.length;
	for (let i = first; i < end; i++) {
		const stage = plan.stages[i]!;
		const show = expanded || i === activeStage || activeStage < 0 && i === first;
		rows.push({ text: truncate(`├─ ${phaseTitle(stage, i, plan.stages.length, formatPhase, plan.shared)}`, width), tone: show ? "accent" : "dim" });
		if (!show) continue;
		const children = expanded ? stage.children : [...stage.children].sort((left, right) => Number(path.has(right)) - Number(path.has(left)));
		for (let j = 0; j < children.length; j++) if (!next(children[j]!, 1, j === children.length - 1)) { omitted = true; break; }
	}
	if (omitted) rows.push({ text: truncate(`│  … ${localize("更多 · /todo", "more · /todo")}`, width), tone: "dim" });
	if (plan.missing.length) rows.push({ text: truncate(`└─ ${localize("共享任务暂不可读", "Shared tasks unavailable")} · ${plan.missing.join(", ")}`, width), tone: "warning" });
	return rows;
}

export function planBrowser(plan: UnifiedPlan, selected: string | undefined, detail: Section[], sections: Section[], formatPhase: FormatPhase): PanelBrowser {
	const rows: PanelItem[] = [];
	const activeStage = plan.stages.find(stage => stage.active) ?? plan.stages.find(stage => stage.done + stage.cancelled < stage.total);
	function visit(root: PlanNode, parent: string | undefined, initialOpen: boolean, label?: string) {
		const pending = [{ item: root, parent, initialOpen, label }];
		while (pending.length) {
			const entry = pending.pop()!;
			const { item } = entry;
			const task = item.shared?.task ?? undefined;
			const id = item.link?.task ?? task?.id;
			const source = item.shared ?? item.linkTarget;
			const owner = source?.owner ?? source?.assignee ?? source?.scopeOwner;
			const who = attribution(item);
			const subtitle = task?.blocked ? clean(task.blocked) : (item.link ? `← ${item.link.task} (${term(item.link.require)})` : undefined);
			rows.push({ id: item.id, parent: entry.parent, label: entry.label ?? `${item.phase ? "" : `${marker(item)} `}${clean(item.title)}${who ? ` [${who}]` : ""}`,
				initialOpen: entry.initialOpen, subtitle, task: id, agent: owner?.id,
				timeline: id ? `task:${id}` : undefined, tone: item.active ? "accent" : undefined,
				search: owner?.id, detail: id && task ? [{ title: clean(task.title), rows: [
					{ text: `${id} · ${todoStateLabel(item.shared!)}` },
					...(who ? [{ text: `${localize("归属", "Attribution")} · ${who}${owner ? ` · ${owner.id}${owner.model ? ` · ${owner.model}` : ""}${owner.effort ? `/${owner.effort}` : ""}${owner.role ? ` · ${owner.role}` : ""}` : ""}` }] : []),
					...(source?.claimFence === undefined ? [] : [{ text: `${localize("认领代次", "Claim fence")}: ${source.claimFence}` }]),
					...(source?.scopeOwner && !item.phase ? [{ text: `${localize("范围负责人", "Scope owner")}: ${clean(source.scopeOwner.label)} · @${source.scopeRoot}` }] : []),
					...(source?.ownerSource === "claim" && owner?.status ? [{ text: `${localize("认领者状态", "Owner status")}: ${term(owner.status)}` }] : []),
					...(task.ready == null ? [] : [{ text: `${localize("调度就绪时间", "Scheduler ready at")}: ${new Date(task.ready * 1000).toISOString()}` }]),
					...(task.parked ? [{ text: `${localize("检查点版本", "Checkpoint revision")}: ${task.parked}` }] : []),
					...(task.creator ? [{ text: `${localize("创建者", "Creator")}: ${task.creator}` }] : []),
					...(!item.phase && task.finisher && source?.ownerSource !== "finish" ? [{ text: `${localize("交付者", "Delivered by")}: ${task.finisher}` }] : []),
					...(task.reason ? [{ text: clean(task.reason) }] : []),
				] }, ...(selected === id ? detail : [])] : undefined });
			for (let i = item.children.length - 1; i >= 0; --i) {
				const child = item.children[i]!;
				pending.push({ item: child, parent: item.id, initialOpen: child.active || Boolean(selected && child.shared?.task.id === selected), label: undefined });
			}
		}
	}
	for (const [index, stage] of plan.stages.entries()) visit(stage, undefined, stage === activeStage, phaseTitle(stage, index, plan.stages.length, formatPhase, plan.shared));
	if (plan.history.length || plan.background || plan.legacy) {
		const key = "history";
		rows.push({ id: key, label: localize("历史与并行任务", "History and parallel work") + (plan.historyCount ? ` · ${plan.historyCount}` : ""), tone: "dim" });
		if (plan.legacy) visit(plan.legacy, key, false);
		if (plan.background) visit(plan.background, key, false);
		const kinds = new Map<string, PlanNode[]>();
		for (const item of plan.history) {
			const kind = item.shared?.state;
			const label = kind === "verified" || kind === "delivered" ? localize("已交付", "Delivered")
				: kind === "other" || kind === "cancelled" ? localize("失败或已关闭", "Failed or closed")
					: kind === "running" || kind === "claimed" || kind === "owner_unknown" ? localize("并行研究", "Parallel research") : localize("历史计划与未完成任务", "Earlier plans and open work");
			const siblings = kinds.get(label) ?? [];
			siblings.push(item);
			kinds.set(label, siblings);
		}
		for (const [label, items] of kinds) {
			const group = `history:${label}`;
			rows.push({ id: group, parent: key, label, initialOpen: true });
			for (const item of items) visit(item, group, false);
		}
	}
	for (const id of plan.missing) rows.push({ id: `missing:${id}`, label: `${id} · ${localize("共享任务暂不可读", "shared task unavailable")}`, task: id, tone: "warning" });
	return { sections, rows, empty: localize("暂无当前任务", "No tasks in this plan"),
		hint: `${tr("Todo")} · ${todoFocusLabel(plan.focus)} · ${localize("s 切换视图", "s switch view")}`, stacked: true };
}
