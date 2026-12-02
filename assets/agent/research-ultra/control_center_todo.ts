import type { TaskRow, TaskSnapshot } from "./control_center_tasks";

export type TodoEvidence = readonly [id: string, version: number];
interface TodoActionFields {
	criterion: string | null;
	evidence: readonly TodoEvidence[] | null;
	role: string;
}
const states = ["running", "blocked", "claimed", "owner_unknown", "assigned", "ready", "parked", "waiting", "delivered", "verified", "cancelled", "other"] as const;
export type TodoState = (typeof states)[number];
type Counts = Record<TodoState, number>;

// The projection also accepts published views from before the Todo lifecycle fields were added.
type TodoTask = TaskRow & {
	group?: boolean;
	phase?: string | null;
	revision?: number;
	owner?: string | null;
	assignee?: string | null;
	scope_assignee?: string | null;
	finisher?: string | null;
	blocked?: string | null;
	review?: string | null;
	parked?: number;
	cancelled?: boolean;
	position?: number;
	definition_seq?: number;
	todo?: TodoActionFields;
};

export interface TodoOwnerInfo {
	name?: string;
	model?: string;
	effort?: string;
	status?: string;
	role?: string;
}

export interface TodoOwner extends TodoOwnerInfo { id: string; name: string; label: string; session?: string; root?: string }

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
	ownerSource?: "claim" | "finish";
	claimFence?: number;
	creatorRoot?: string;
	creator?: TodoOwner;
	assignee?: TodoOwner;
	scopeOwner?: TodoOwner;
	scopeRoot?: string;
	counts: Readonly<Counts>;
	total: number;
}

export interface TodoView {
	at: number;
	shared: boolean;
	members: ReadonlyMap<string, { id: string; native: string; session?: string; root?: string }>;
	nodes: ReadonlyMap<string, TodoNode>;
	roots: readonly string[];
	order: readonly string[];
	summary: TodoSummary;
	active?: string;
	detached: number;
}

type TreeNode = Omit<TodoNode, "children" | "counts"> & { children: string[]; counts: Counts; declaredPhase: string | null };

const zeroCounts: Readonly<Counts> = { running: 0, blocked: 0, claimed: 0, owner_unknown: 0, assigned: 0,
	ready: 0, parked: 0, waiting: 0, delivered: 0, verified: 0, cancelled: 0, other: 0 };

const adverseReview = (review: string | null | undefined): review is "invalid_evidence" | "rejected" | "conflicting_reviews" =>
	review === "invalid_evidence" || review === "rejected" || review === "conflicting_reviews";
const dependencyBlock = /^(?:execution|artifact|receipt|acceptance|decision|evidence|authorization): /u;

function workState(task: TodoTask, owner: TodoOwner | undefined, legacyAccepted: ReadonlySet<string>): TodoNode["state"] {
	if (task.group === true || task.state === "group") return "group";
	if (task.cancelled === true || task.state === "cancelled") return "cancelled";
	const blocked = Boolean(task.blocked || (task.blocked === undefined && dependencyBlock.test(task.reason ?? "")));
	switch (task.state) {
		case "running": return task.started == null ? "waiting" : "running";
		case "external": return "running";
		case "claimed": return blocked ? "blocked" : owner?.status ? "claimed" : "owner_unknown";
		case "blocked": return "blocked";
		case "assigned": case "queued": case "waiting":
			if (blocked) return "blocked";
			if (task.kind !== "research-agent") return "waiting";
			if (task.parked) return "parked";
			if (task.assignee || task.state === "assigned") return "assigned";
			return task.state === "queued" ? "ready" : "waiting";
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
			item = { ...info, id, name, label: name, role: info?.role ?? member?.role, session: member?.session, root: member?.root };
			owners.set(id, item);
			names.set(name, (names.get(name) ?? 0) + 1);
		}
		return item;
	}

	const nodes = new Map<string, TreeNode>();
	const actualOwners = new Set<string>();
	for (const task of snapshot.tasks) {
		if (nodes.has(task.id)) continue;
		const assignment = assignments.get(task.id);
		const liveOwner = task.owner === undefined && task.state === "claimed" ? assignment?.owner : task.owner;
		const claimant = actor(liveOwner);
		const state = workState(task, claimant, legacyAccepted);
		const owner = state === "group" ? undefined : claimant ?? actor(task.finisher);
		const ownerSource = owner ? (claimant ? "claim" : "finish") : undefined;
		const claimFence = claimant && assignment?.owner === claimant.id ? assignment.fence : undefined;
		const assignee = state === "group" ? undefined : actor(task.assignee);
		if (owner) actualOwners.add(owner.id);
		const scopeOwner = actor(task.scope_assignee);
		nodes.set(task.id, { task, parent: task.parent, children: [], depth: 0, phase: null, declaredPhase: null,
			state, owner, ownerSource, claimFence, assignee, scopeOwner, scopeRoot: scopeOwner ? task.id : undefined,
			creator: actor(task.creator), creatorRoot: task.creator_root ?? members.get(task.creator ?? "")?.root,
			counts: { ...zeroCounts }, total: 0 });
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
	const siblingOrder = (left: string, right: string) => {
		const a = nodes.get(left)!.task, b = nodes.get(right)!.task;
		const position = (a.position ?? Infinity) - (b.position ?? Infinity);
		return position || a.created - b.created || ((a.definition_seq ?? 0) - (b.definition_seq ?? 0)) ||
			(a.id < b.id ? -1 : a.id > b.id ? 1 : 0);
	};
	for (const node of nodes.values()) {
		if (node.parent === null) roots.push(node.task.id);
		else nodes.get(node.parent)!.children.push(node.task.id);
	}
	roots.sort(siblingOrder);
	for (const node of nodes.values()) if (node.children.length > 1) node.children.sort(siblingOrder);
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
		node.scopeOwner ??= parent?.scopeOwner;
		node.scopeRoot ??= parent?.scopeRoot;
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
	return { at: snapshot.at, shared: Boolean(snapshot.collaboration), members, nodes, roots, order,
		summary: { total, counts, owners: actualOwners.size }, active, detached };
}
