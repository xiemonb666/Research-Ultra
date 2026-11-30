import type { TodoPhase } from "@oh-my-pi/pi-coding-agent/tools/details/todo";
import { language, term, tr } from "./control_center_i18n";
import type { PanelBrowser, PanelItem } from "./control_center_panels";
import type { TaskRow } from "./control_center_tasks";
import type { TodoNode, TodoView } from "./control_center_todo";
import type { Row, Section, Tone } from "./control_center_view";

export const PLAN_ENTRY = "research-ultra:todo-plan:v1";
export const SHARED_TASK_ID = /^[a-z0-9][a-z0-9_-]{0,71}$/;
export interface PlanPlacement { task: string; phase?: string }
export interface BranchPlan { root?: string; checkout?: string; placements: PlanPlacement[] }
export const EMPTY_PLAN: BranchPlan = { placements: [] };

export function parseBranchPlan(data: unknown): BranchPlan | undefined {
	if (!data || typeof data !== "object") return;
	const { root, checkout, placements } = data as { root?: unknown; checkout?: unknown; placements?: unknown };
	if (root !== undefined && (typeof root !== "string" || !SHARED_TASK_ID.test(root))) return;
	if (checkout !== undefined && (typeof checkout !== "string" || !/^[a-f0-9]{64}$/u.test(checkout))) return;
	if (!Array.isArray(placements) || placements.length > 512) return;
	const ids = new Set<string>();
	for (const row of placements) {
		if (!row || typeof row.task !== "string" || !SHARED_TASK_ID.test(row.task) || ids.has(row.task) ||
			(row.phase !== undefined && (typeof row.phase !== "string" || row.phase.length > 1024))) return;
		ids.add(row.task);
	}
	return { root, checkout, placements };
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
	verified: number;
	total: number;
	link?: TaskRow["deps"][number];
}

export interface UnifiedPlan {
	stages: PlanNode[];
	background?: PlanNode;
	history: PlanNode[];
	active?: PlanNode;
	done: number;
	total: number;
	missing: string[];
	historyCount: number;
}

const localize = (zh: string, en: string) => language() === "zh-CN" ? zh : en;

type FormatPhase = (name: string, position: number) => string;
interface TextLayout {
	measure: (text: string) => number;
	truncate: (text: string, width: number) => string;
	wrap: (text: string, width: number) => readonly string[];
}
const clean = (value: string) => Bun.stripANSI(value).replace(/[\r\n\t]/gu, " ").replace(/[\x00-\x1f\x7f-\x9f]/gu, "");

function node(id: string, title: string, phase = false): PlanNode {
	return { id, title, phase, children: [], done: 0, verified: 0, total: 0, active: false };
}

export function unifiedPlan(local: readonly TodoPhase[], view: TodoView | undefined, session: string, plan: BranchPlan): UnifiedPlan {
	const stages = local.map((phase, index) => {
		const stage = node(`local-phase:${index}`, phase.name, true);
		stage.children = phase.tasks.map((item, itemIndex) => {
			const step = node(`local:${index}:${itemIndex}`, item.content);
			step.local = item;
			step.total = 1;
			step.done = Number(item.status === "completed" || item.status === "abandoned");
			step.active = item.status === "in_progress";
			return step;
		});
		return stage;
	});
	const active = new Set<string>();
	const included = new Set<string>();
	const pending: string[] = [];
	const placements = new Map(plan.placements.map(row => [row.task, row.phase]));
	const missing = [...new Set([...(plan.root ? [plan.root] : []), ...placements.keys()])].filter(id => !view?.nodes.has(id));
	const liveComputations = new Set<string>();
	const roots = new Map<string, PlanNode>();
	let selectedPlan = plan.root;
	if (!selectedPlan && view) {
		let waiting: string | undefined;
		for (let i = view.roots.length - 1; i >= 0; i--) {
			const id = view.roots[i]!;
			const group = view.nodes.get(id);
			if (group?.state !== "group" || group.task.creator_root !== session) continue;
			if (group.counts.running + group.counts.claimed > 0) { selectedPlan = id; break; }
			if (group.total > group.counts.delivered + group.counts.verified + group.counts.cancelled) waiting ??= id;
		}
		selectedPlan ??= waiting;
	}
	for (const entry of view?.nodes.values() ?? []) {
		const row = entry.task;
		if (row.kind !== "research-agent" && (row.state === "running" || row.state === "external" || row.state === "uncertain")) liveComputations.add(row.id);
		if (placements.has(row.id) || row.id === selectedPlan || (!selectedPlan &&
			(row.owner_root === session || row.assignee_root === session || row.creator_root === session &&
				!['delivered', 'verified', 'cancelled', 'other'].includes(entry.state)))) {
			pending.push(row.id);
		}
	}
	while (pending.length) {
		const id = pending.pop()!;
		if (included.has(id)) continue;
		included.add(id);
		const entry = view!.nodes.get(id)!;
		for (const child of entry.children) pending.push(child);
	}
	// Parents supply the selected task's path. They do not enroll sibling history.
	if (!plan.root) for (const id of included) {
		const parent = view!.nodes.get(id)!.parent;
		if (parent) included.add(parent);
	}
	for (const name of included) {
		const entry = view!.nodes.get(name)!;
		if (entry.state === "running" || entry.state === "claimed" && entry.ownerSource === "claim" && entry.owner?.status === "running") active.add(name);
	}
	const history: PlanNode[] = [];
	const background = node("background", localize("后台实验", "Background experiments"), true);
	const historical = new Map<string, PlanNode>();
	let historyCount = 0;
	for (const entry of view?.nodes.values() ?? []) {
		const id = entry.task.id;
		const result = node(`task:${id}`, entry.task.title || id, entry.state === "group");
		result.shared = entry;
		result.active = active.has(id) || liveComputations.has(id);
		if (entry.state !== "group") {
			result.total = 1;
			result.verified = Number(entry.state === "verified");
			result.done = Number(entry.state === "delivered" || entry.state === "verified" || entry.state === "cancelled");
		}
		if (included.has(id)) roots.set(id, result);
		else if (liveComputations.has(id)) background.children.push(result);
		else {
			historical.set(id, result);
			historyCount += result.total;
		}
	}
	const nativePhases = new Map<string, PlanNode | undefined>();
	for (const stage of stages) nativePhases.set(stage.title, nativePhases.has(stage.title) ? undefined : stage);
	const sharedPhases = new Map<string, PlanNode>();
	function phase(title: string, bound = false) {
		const key = `${bound ? "linked" : "phase"}:${title}`;
		const existing = (bound ? nativePhases.get(title) : undefined) ?? sharedPhases.get(key);
		if (existing) return existing;
		const stage = node(key, title, true);
		sharedPhases.set(key, stage);
		stages.push(stage);
		return stage;
	}
	for (const [id, item] of roots) {
		const shared = item.shared!;
		const parent = shared.parent ? roots.get(shared.parent) : undefined;
		const placement = placements.get(id);
		if (placement !== undefined) phase(placement, true).children.push(item);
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
	const order = [...current].reverse();
	const all: PlanNode[] = [];
	while (order.length) {
		const item = order.pop()!;
		all.push(item);
		const score = item.active ? (plan.root && item.shared ? 4 : 3) : item.shared?.state === "claimed" ? (plan.root ? 4 : 2) : 0;
		if (score > rank) { selected = item; rank = score; }
		if (pendingTask === undefined && item.total > item.done) pendingTask = item;
		for (let i = item.children.length - 1; i >= 0; --i) order.push(item.children[i]!);
	}
	for (let i = all.length - 1; i >= 0; --i) {
		const item = all[i]!;
		for (const child of item.children) {
			item.done += child.done;
			item.verified += child.verified;
			item.total += child.total;
			item.active ||= child.active;
		}
	}
	// An explicit plan root is a container. Its immediate phase groups carry
	// the same Roman numerals and per-phase counters as native phases.
	const root = selectedPlan ? roots.get(selectedPlan) : undefined;
	if (root?.phase && root.children.some(item => item.phase)) {
		const index = current.indexOf(root);
		const groups = root.children.filter(item => item.phase);
		const own = root.children.filter(item => !item.phase);
		if (index >= 0) {
			for (const group of groups) { root.done -= group.done; root.verified -= group.verified; root.total -= group.total; }
			root.children = own;
			current.splice(index, 1, ...(own.length ? [root, ...groups] : groups));
		}
	}
	return { stages: current, background: background.children.length ? background : undefined, history,
		active: selected ?? pendingTask, done: current.reduce((sum, stage) => sum + stage.done, 0),
		total: current.reduce((sum, stage) => sum + stage.total, 0), missing, historyCount };
}

function marker(item: PlanNode): string {
	if (item.link) return "↳";
	if (item.local?.status === "abandoned" || item.shared?.state === "cancelled") return "⊘";
	if (item.shared?.state === "delivered") return "◫";
	if (item.shared?.state === "other") return "!";
	if (item.shared?.state === "blocked" || item.shared?.state === "claimed" && !item.active) return "◷";
	if (item.local?.status === "completed" || item.shared?.state === "verified") return "☑";
	return item.active ? "●" : "☐";
}

function attribution(item: PlanNode): string {
	const entry = item.shared ?? item.linkTarget;
	if (item.phase || entry?.state === "group") return "";
	if (item.local) return localize("当前会话 · 无共享认领", "current session · no shared claim");
	if (entry?.owner) {
		const role = entry.ownerSource === "finish" ? localize("交付者", "finished by") : localize("认领者", "claimed by");
		return `${role} ${clean(entry.owner.label)}`;
	}
	if (entry?.assignee) return `${localize("指派给", "assigned to")} ${clean(entry.assignee.label)}`;
	if (entry) {
		const { task } = entry;
		const queued = task.state === "queued" || task.state === "waiting" || task.state === "blocked";
		if (task.kind === "research-agent") {
			if (queued && (entry.state === "waiting" || entry.state === "blocked")) return localize("未认领", "unclaimed");
		} else {
			if (task.reference) return `${localize("已接纳原生作业", "native adopted")} · ${clean(task.reference)}`;
			if (queued) return localize("等待队列调度", "awaiting queue");
			if (task.state === "running" || task.state === "uncertain" || task.exit_code != null) return localize("调度器管理", "scheduler-managed");
		}
	}
	return localize("缺少归属记录", "attribution unavailable");
}

function phaseTitle(item: PlanNode, index: number, count: number, formatPhase: FormatPhase) {
	const title = clean(item.title);
	return `${count > 1 ? formatPhase(title, index + 1) : title} · ${item.done}/${item.total}${item.verified ? ` · ${item.verified} ${localize("验收", "verified")}` : ""}`;
}

export function planHud(plan: UnifiedPlan, width: number, height: number, expanded: boolean, detailed: boolean, textLayout: TextLayout, formatPhase: FormatPhase): Row[] {
	const { measure: visibleWidth, truncate, wrap } = textLayout;
	const header = localize("TODO · 当前科研计划", "TODO · Current research plan");
	if (!plan.stages.length && !plan.background && !plan.history.length && !plan.missing.length) return [];
	const focus = plan.active ?? plan.background?.children[0];
	if (height < 18 && !expanded) {
		const title = `TODO ${plan.done}/${plan.total}`;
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
	let remaining = Math.max(2, limit - (end - first) - Number(Boolean(plan.background)) - Number(plan.historyCount > 0));
	const next = (item: PlanNode, depth: number, tail: boolean): boolean => {
		if (remaining <= 0) return false;
		remaining--;
		const columnDepth = Math.max(0, Math.floor((width - 21) / 3));
		const indent = "│  ".repeat(Math.min(depth, columnDepth)) + (depth > columnDepth ? "… " : "");
		const branch = indent + (tail ? "└─ " : "├─ ") + (item.phase ? "" : `${marker(item)} `);
		const who = attribution(item);
		const owner = who ? `[${truncate(who, Math.max(7, Math.floor(width / 3)))}]` : "";
		const body = clean(item.title) + (item.link ? ` · ${term(item.link.require)} → ${item.link.task}` : "");
		const count = item.phase ? ` · ${item.done}/${item.total}` : "";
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
		rows.push({ text: truncate(`├─ ${phaseTitle(stage, i, plan.stages.length, formatPhase)}`, width), tone: show ? "accent" : "dim" });
		if (!show) continue;
		const children = expanded ? stage.children : [...stage.children].sort((left, right) => Number(path.has(right)) - Number(path.has(left)));
		for (let j = 0; j < children.length; j++) if (!next(children[j]!, 1, j === children.length - 1)) { omitted = true; break; }
	}
	if (plan.background) {
		rows.push({ text: truncate(`├─ ${clean(plan.background.title)} · ${plan.background.children.length}`, width), tone: "dim" });
		if (expanded || !plan.stages.length) for (const work of plan.background.children) if (!next(work, 1, true)) { omitted = true; break; }
	}
	if (omitted) rows.push({ text: truncate(`│  … ${localize("更多 · /todo", "more · /todo")}`, width), tone: "dim" });
	if (plan.historyCount || plan.missing.length) rows.push({ text: truncate(`└─ ${localize("历史与并行任务", "History and parallel work")} · ${plan.historyCount}${plan.missing.length ? ` · ${plan.missing.length} ?` : ""}`, width), tone: "dim" });
	return rows;
}

export function planBrowser(plan: UnifiedPlan, selected: string | undefined, detail: Section[], sections: Section[], formatPhase: FormatPhase): PanelBrowser {
	const rows: PanelItem[] = [];
	const activeStage = plan.stages.find(stage => stage.active) ?? plan.stages.find(stage => stage.done < stage.total);
	function visit(root: PlanNode, parent: string | undefined, initialOpen: boolean, label?: string) {
		const pending = [{ item: root, parent, initialOpen, label }];
		while (pending.length) {
			const entry = pending.pop()!;
			const { item } = entry;
			const task = item.shared?.task ?? undefined;
			const id = item.link?.task ?? task?.id;
			const source = item.shared ?? item.linkTarget;
			const owner = source?.owner ?? source?.assignee;
			const who = attribution(item);
			const subtitle = task?.blocked ?? (item.link ? `← ${item.link.task} (${term(item.link.require)})` : undefined);
			rows.push({ id: item.id, parent: entry.parent, label: entry.label ?? `${item.phase ? "" : `${marker(item)} `}${clean(item.title)}${who ? ` [${who}]` : ""}`,
				initialOpen: entry.initialOpen, subtitle, task: id, agent: owner?.id,
				timeline: id ? `task:${id}` : undefined, tone: item.active ? "accent" : undefined,
				search: owner?.id, detail: id && task ? [{ title: clean(task.title), rows: [
					{ text: `${id} · ${term(item.shared!.state)}` },
					...(who ? [{ text: `${localize("归属", "Attribution")} · ${who}${owner ? ` · ${owner.id}${owner.model ? ` · ${owner.model}` : ""}${owner.effort ? `/${owner.effort}` : ""}${owner.role ? ` · ${owner.role}` : ""}` : ""}` }] : []),
					...(task.creator ? [{ text: `${localize("创建者", "Creator")}: ${task.creator}` }] : []),
					...(!item.phase && task.finisher && source?.ownerSource !== "finish" ? [{ text: `${localize("交付者", "Delivered by")}: ${task.finisher}` }] : []),
					...(task.reason ? [{ text: task.reason }] : []),
				] }, ...(selected === id ? detail : [])] : undefined });
			for (let i = item.children.length - 1; i >= 0; --i) {
				const child = item.children[i]!;
				pending.push({ item: child, parent: item.id, initialOpen: child.active || Boolean(selected && child.shared?.task.id === selected), label: undefined });
			}
		}
	}
	for (const [index, stage] of plan.stages.entries()) visit(stage, undefined, stage === activeStage, phaseTitle(stage, index, plan.stages.length, formatPhase));
	if (plan.background) visit(plan.background, undefined, true);
	if (plan.history.length) {
		const key = "history";
		rows.push({ id: key, label: `${localize("历史与并行任务", "History and parallel work")} · ${plan.historyCount}`, tone: "dim" });
		const kinds = new Map<string, PlanNode[]>();
		for (const item of plan.history) {
			const kind = item.shared?.state;
			const label = kind === "verified" || kind === "delivered" ? localize("已交付", "Delivered")
				: kind === "other" || kind === "cancelled" ? localize("失败或已关闭", "Failed or closed")
					: kind === "running" || kind === "claimed" ? localize("并行研究", "Parallel research") : localize("历史计划与未完成任务", "Earlier plans and open work");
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
	return { sections, rows, empty: localize("暂无当前任务", "No tasks in this plan"), hint: tr("Todo"), stacked: true };
}
