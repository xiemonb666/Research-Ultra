import { eventText, term, tr } from "./control_center_i18n";
import type { TaskRow, TaskSnapshot } from "./control_center_tasks";
import type { Row, Section, Tone } from "./control_center_view";

const states = ["running", "blocked", "claimed", "assigned", "waiting", "delivered", "verified", "cancelled", "other"] as const;
export type TodoState = (typeof states)[number];
type Counts = Record<TodoState, number>;

// The projection also accepts published views from before the Todo lifecycle fields were added.
type TodoTask = TaskRow & {
	group?: boolean;
	phase?: string | null;
	revision?: number;
	owner?: string | null;
	assignee?: string | null;
	finisher?: string | null;
	blocked?: string | null;
	review?: string | null;
	cancelled?: boolean;
};

export interface TodoOwnerInfo {
	name?: string;
	model?: string;
	effort?: string;
	status?: string;
	role?: string;
}

export interface TodoOwner extends TodoOwnerInfo { id: string; name: string; label: string }

export interface TodoSummary {
	total: number;
	counts: Readonly<Counts>;
	owners: number;
}

export interface TodoNode {
	task: TodoTask;
	parent: string | null;
	children: readonly string[];
	depth: number;
	phase: string | null;
	state: TodoState | "group";
	owner?: TodoOwner;
	assignee?: TodoOwner;
	counts: Readonly<Counts>;
	total: number;
}

export interface TodoView {
	at: number;
	nodes: ReadonlyMap<string, TodoNode>;
	roots: readonly string[];
	order: readonly string[];
	summary: TodoSummary;
	active?: string;
	detached: number;
}

type TreeNode = Omit<TodoNode, "children" | "counts"> & { children: string[]; counts: Counts; declaredPhase: string | null };

const zeroCounts: Readonly<Counts> = { running: 0, blocked: 0, claimed: 0, assigned: 0, waiting: 0,
	delivered: 0, verified: 0, cancelled: 0, other: 0 };

const adverseReview = (review: string | null | undefined): review is "invalid_evidence" | "rejected" | "conflicting_reviews" =>
	review === "invalid_evidence" || review === "rejected" || review === "conflicting_reviews";
const dependencyBlock = /^(?:execution|artifact|receipt|acceptance|decision|evidence|authorization): /u;

function workState(task: TodoTask, offered: boolean, legacyAccepted: ReadonlySet<string>): TodoNode["state"] {
	if (task.group === true || task.state === "group") return "group";
	if (task.cancelled === true || task.state === "cancelled") return "cancelled";
	switch (task.state) {
		case "running": return task.started === null ? "waiting" : "running";
		case "external": return "running";
		case "claimed": return "claimed";
		case "blocked": return "blocked";
		case "assigned": case "queued": case "waiting":
			if (task.blocked || (task.blocked === undefined && dependencyBlock.test(task.reason ?? ""))) return "blocked";
			return offered || task.state === "assigned" ? "assigned" : "waiting";
		case "succeeded": case "delivered":
			if (adverseReview(task.review)) return "other";
			return task.review === "accepted" ||
				(task.review === undefined && legacyAccepted.has(task.id) && task.attestations?.includes("acceptance")) ? "verified" : "delivered";
		default: return "other";
	}
}

export function todoView(snapshot: TaskSnapshot | undefined, enrichment?: ReadonlyMap<string, TodoOwnerInfo>): TodoView | undefined {
	if (!snapshot) return;
	const members = new Map(snapshot.collaboration?.members.map(member => [member.id, member]));
	const assignments = new Map(snapshot.collaboration?.assignments.map(item => [item.task, item]));
	const legacyAccepted = new Set<string>();
	for (const trial of snapshot.trials ?? []) {
		for (const arm of Object.values(trial.arms)) {
			if (arm.state === "succeeded" && arm.independently_accepted) legacyAccepted.add(arm.task);
		}
	}
	const owners = new Map<string, TodoOwner>();
	const names = new Map<string, number>();
	function actor(id: string | null | undefined) {
		if (!id) return;
		let item = owners.get(id);
		if (!item) {
			const member = members.get(id);
			const info = enrichment?.get(id);
			const name = info?.name || member?.native || id;
			item = { ...info, id, name, label: name, role: info?.role ?? member?.role };
			owners.set(id, item);
			names.set(name, (names.get(name) ?? 0) + 1);
		}
		return item;
	}

	const nodes = new Map<string, TreeNode>();
	const actualOwners = new Set<string>();
	const tasks: TodoTask[] = [...snapshot.tasks];
	tasks.sort((a, b) => a.created - b.created || (a.id < b.id ? -1 : a.id > b.id ? 1 : 0));
	for (const task of tasks) {
		if (nodes.has(task.id)) continue;
		const liveOwner = task.owner === undefined ? assignments.get(task.id)?.owner : task.owner;
		const state = workState(task, Boolean(task.assignee || liveOwner), legacyAccepted);
		const owner = state === "group" ? undefined : actor(liveOwner || task.finisher);
		const assignee = state === "group" ? undefined : actor(task.assignee);
		if (owner) actualOwners.add(owner.id);
		nodes.set(task.id, { task, parent: task.parent, children: [], depth: 0, phase: null, declaredPhase: null,
			state, owner, assignee, counts: { ...zeroCounts }, total: 0 });
	}
	for (const owner of owners.values()) {
		if (names.get(owner.name)! > 1) owner.label = `${owner.name} [${owner.id}]`;
	}

	// Each row has at most one parent. Cut one edge per cycle and preserve every task exactly once.
	let detached = 0;
	const resolved = new Set<string>();
	const path = new Set<string>();
	for (const node of nodes.values()) {
		let cursor: TreeNode | undefined = node;
		while (cursor && !resolved.has(cursor.task.id)) {
			if (path.has(cursor.task.id) || (cursor.parent !== null && !nodes.has(cursor.parent))) {
				cursor.parent = null;
				detached++;
			}
			path.add(cursor.task.id);
			cursor = cursor.parent === null ? undefined : nodes.get(cursor.parent);
		}
		for (const id of path) resolved.add(id);
		path.clear();
	}
	const roots: string[] = [];
	for (const node of nodes.values()) {
		if (node.parent === null) roots.push(node.task.id);
		else nodes.get(node.parent)!.children.push(node.task.id);
	}
	const order: string[] = [];
	const stack = roots.slice().reverse();
	let active: string | undefined;
	while (stack.length) {
		const id = stack.pop()!;
		const node = nodes.get(id)!;
		const parent = node.parent === null ? undefined : nodes.get(node.parent);
		node.depth = parent ? parent.depth + 1 : 0;
		node.declaredPhase = node.task.phase || parent?.declaredPhase || null;
		node.phase = node.declaredPhase || node.task.telemetry?.phase || null;
		order.push(id);
		if (active === undefined && node.state === "running") active = id;
		for (let i = node.children.length - 1; i >= 0; i--) stack.push(node.children[i]!);
	}
	const counts = { ...zeroCounts };
	let total = 0;
	for (let i = order.length - 1; i >= 0; i--) {
		const node = nodes.get(order[i]!)!;
		if (node.state !== "group") {
			node.counts[node.state]++;
			node.total++;
		}
		const parent = node.parent === null ? undefined : nodes.get(node.parent);
		const aggregate = parent?.counts ?? counts;
		for (const state of states) aggregate[state] += node.counts[state];
		if (parent) parent.total += node.total;
		else total += node.total;
	}
	return { at: snapshot.at, nodes, roots, order, summary: { total, counts, owners: actualOwners.size }, active, detached };
}

export interface TodoTextLayout {
	measure: (text: string) => number;
	truncate: (text: string, width: number) => string;
	wrap: (text: string, width: number) => readonly string[];
}

export interface TodoOptions {
	selected?: string;
	collapsed?: ReadonlySet<string>;
	groupBy?: "phase" | "agent";
	mode?: "compact" | "standard";
	width?: number;
	layout?: TodoTextLayout;
	maxRows?: number;
	focusActive?: boolean;
}

export interface TodoFrame {
	sections: Section[];
	lines: string[];
	selected?: string;
	previous?: string;
	next?: string;
}

const display = (value: string) => Bun.stripANSI(value).replace(/[\r\n\t]/g, " ").replace(/[\x00-\x1f\x7f-\x9f]/g, "");
const fit = (value: string, layout?: TodoTextLayout, width?: number) => layout && width !== undefined && layout.measure(value) > width ? layout.truncate(value, width) : value;
function countText(counts: Readonly<Counts>) {
	const parts: string[] = [];
	for (const state of states) if (counts[state]) parts.push(tr`${counts[state]} ${term(state)}`);
	return parts.join(" · ");
}

function stateLabel(node: TodoNode, compact: boolean) {
	if (node.state === "verified" && !compact) return tr("independently verified");
	if (node.state === "other") return term(display(adverseReview(node.task.review) ? node.task.review : node.task.state));
	return term(node.state);
}

function stateTone(node: TodoNode): Tone {
	switch (node.state) {
		case "running": return "accent";
		case "verified": return "success";
		case "blocked": return "warning";
		case "other": return "error";
		default: return "dim";
	}
}

function taskLine(node: TodoNode, selected: boolean, collapsed: boolean, compact: boolean, layout?: TodoTextLayout, width?: number) {
	const maxDepth = width === undefined ? (compact ? 3 : 12) : Math.max(0, Math.floor((width - 20) / 4));
	const indent = "  ".repeat(Math.min(node.depth, maxDepth)) + (node.depth > maxDepth ? "… " : "");
	const marker = node.children.length ? collapsed ? "▸ " : "▾ " : "· ";
	const prefix = `${selected ? "› " : "  "}${indent}${marker}`;
	const title = display(node.task.title || node.task.id);
	const owner = node.owner ?? node.assignee;
	const details = [stateLabel(node, compact)];
	if (owner) details.push(node.owner ? display(owner.label) : tr`offered to ${display(owner.label)}`);
	else if (node.state !== "group" && node.task.kind === "research-agent" && ["waiting", "blocked", "assigned", "claimed"].includes(node.state)) details.push(tr("Unclaimed"));
	if (node.state === "group" || collapsed) details.push(tr`${node.counts.delivered + node.counts.verified}/${node.total - node.counts.cancelled} delivered · ${node.counts.verified} verified`);
	if (!compact) {
		if (node.task.id !== node.task.title) details.push(display(node.task.id));
		if (owner?.model) details.push(display(owner.model));
		if (owner?.effort) details.push(display(owner.effort));
		if (node.state === "delivered" && node.task.review === "awaiting_review") details.push(tr("awaiting independent review"));
		if ((node.state === "group" || collapsed) && node.total > 0) details.push(countText(node.counts));
	}
	const suffix = details.join(" · ");
	if (!layout || width === undefined) return `${prefix}${title} · ${suffix}`;
	const room = width - layout.measure(prefix);
	if (room < 8) return fit(`${prefix}${title}`, layout, width);
	const tail = fit(suffix, layout, Math.floor(room * 0.55));
	return `${prefix}${fit(title, layout, room - layout.measure(tail) - 3)} · ${tail}`;
}

function selectedRows(view: TodoView, node: TodoNode): Row[] {
	const rows: Row[] = [];
	if (node.parent !== null) {
		const path: string[] = [];
		let cursor: TodoNode | undefined = node;
		while (cursor && path.length < 7) {
			path.push(display(cursor.task.id));
			cursor = cursor.parent === null ? undefined : view.nodes.get(cursor.parent);
		}
		if (cursor) path.push("…");
		rows.push({ text: tr`Task branch: ${path.reverse().join(" → ")}`, tone: "dim", raw: true });
	}
	const owner = node.owner ?? node.assignee;
	if (owner) {
		const identity = [display(owner.name), display(owner.id)];
		if (owner.role) identity.push(term(display(owner.role)));
		if (owner.status) identity.push(term(display(owner.status)));
		const label = identity.join(" · ");
		rows.push({ text: node.owner ? tr`Recorded owner: ${label}` : tr`Offered agent: ${label}`, raw: true });
	}
	if (node.task.revision !== undefined) rows.push({ text: tr`Revision ${node.task.revision}`, tone: "dim" });
	if (node.task.blocked) rows.push({ text: eventText(display(node.task.blocked)), tone: "warning", raw: true });
	return rows;
}

export function todoFrame(view: TodoView | undefined, options: TodoOptions = {}): TodoFrame {
	const compact = options.mode === "compact";
	const byAgent = options.groupBy === "agent";
	const layout = options.layout;
	const width = layout && Number.isFinite(options.width) ? Math.max(1, Math.floor(options.width!)) : undefined;
	const limit = Number.isFinite(options.maxRows)
		? Math.max(1, Math.min(compact ? 6 : 48, Math.floor(options.maxRows!))) : compact ? 3 : 18;
	const title = tr("RU shared Todo");
	const rows: Row[] = [];
	const lines: string[] = [fit(title, layout, width)];
	const add = (row: Row) => { rows.push(row); lines.push(fit(row.text, layout, width)); };
	const sections = [{ title: compact ? title : `${title} · ${tr(byAgent ? "By agent" : "By phase")}`, rows }];
	if (!view?.nodes.size) {
		add({ text: tr(view ? "No shared tasks" : "Shared Todo unavailable"), tone: "dim" });
		return { sections, lines };
	}

	const requested = (options.selected !== undefined ? view.nodes.get(options.selected) : undefined) ??
		(options.focusActive && view.active !== undefined ? view.nodes.get(view.active) : undefined);
	const reveal = new Set<string>();
	if (requested && options.collapsed?.size) {
		let parent = requested.parent;
		while (parent !== null) {
			reveal.add(parent);
			parent = view.nodes.get(parent)!.parent;
		}
	}
	const folded = (node: TodoNode) => node.children.length > 0 && options.collapsed?.has(node.task.id) === true && !reveal.has(node.task.id);
	const groups = new Map<string | null, TodoNode[]>();
	const progress = new Map<string | null, { delivered: number; verified: number; total: number }>();
	const groupKey = (node: TodoNode) => byAgent ? (node.owner ?? node.assignee)?.id ?? null : node.phase;
	for (const node of view.nodes.values()) {
		if (node.state === "group" || node.state === "cancelled") continue;
		const key = groupKey(node);
		let row = progress.get(key);
		if (!row) progress.set(key, row = { delivered: 0, verified: 0, total: 0 });
		row.total++;
		if (node.state === "verified" || node.state === "delivered") row.delivered++;
		if (node.state === "verified") row.verified++;
	}
	let hiddenAt: number | undefined;
	for (const id of view.order) {
		const node = view.nodes.get(id)!;
		if (hiddenAt !== undefined && node.depth > hiddenAt) continue;
		const key = groupKey(node);
		const group = groups.get(key);
		if (group) group.push(node);
		else groups.set(key, [node]);
		hiddenAt = folded(node) ? node.depth : undefined;
	}
	const ordered = Array.from(groups.values()).flat();
	const selectedIndex = Math.max(0, requested ? ordered.indexOf(requested) : 0);
	const selected = ordered[selectedIndex];
	const first = Math.max(0, Math.min(selectedIndex - Math.floor(limit / 2), ordered.length - limit));
	const end = Math.min(first + limit, ordered.length);
	const counts = countText(view.summary.counts);
	const summary = tr`${view.summary.total} work items` + (counts ? ` · ${counts}` : "");
	rows.push({ text: summary });
	for (const line of (layout && width !== undefined && layout.measure(summary) > width ? layout.wrap(summary, width).slice(0, 2) : [summary])) lines.push(fit(line, layout, width));

	let offset = 0;
	for (const [key, group] of groups) {
		const endOfGroup = offset + group.length;
		if (endOfGroup > first && offset < end) {
			const owner = group[0]!.owner ?? group[0]!.assignee;
			const summary = progress.get(key);
			const label = key !== null ? (byAgent && owner ? tr`Agent: ${display(owner.label)}` : tr`Phase: ${display(key)}`)
				: groups.size > 1 ? tr(byAgent ? "No recorded owner" : "No recorded phase") : undefined;
			if (label) add({ text: summary ? `${label} · ${tr`${summary.delivered}/${summary.total} delivered · ${summary.verified} verified`}` : label, tone: "accent", raw: true });
			for (let i = Math.max(first, offset); i < Math.min(endOfGroup, end); i++) {
				const node = ordered[i]!;
				add({ text: taskLine(node, node === selected, folded(node), compact, layout, compact ? width : undefined), tone: stateTone(node), raw: true });
			}
		}
		offset = endOfGroup;
	}
	if (ordered.length > limit) add({ text: tr`Showing ${first + 1}–${end} of ${ordered.length} visible tasks`, tone: "dim" });
	if (!compact && selected) for (const row of selectedRows(view, selected)) add(row);
	if (!compact && view.detached) add({ text: tr`${view.detached} task links unavailable`, tone: "warning" });
	return { sections, lines, selected: selected?.task.id,
		previous: ordered[selectedIndex - 1]?.task.id, next: ordered[selectedIndex + 1]?.task.id };
}
