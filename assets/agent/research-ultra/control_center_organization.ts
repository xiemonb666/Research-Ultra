import { language, term } from "./control_center_i18n";
import { alias } from "./control_center_observation";
import type { PanelBrowser, PanelItem } from "./control_center_panels";
import type { ResearchEvidence, ResearchExperiment, ResearchMember, ResearchMessage, ResearchTask } from "./control_center_research";
import type { TaskRow, TaskSnapshot } from "./control_center_tasks";
import type { Row, Section } from "./control_center_view";

export interface OrganizationAgent {
	id: string;
	/** Actor linked by native session identity within this tree. A display name is never an identity. */
	actor?: string;
	name: string;
	parent?: string;
	role?: string;
	model?: string;
	effort?: string;
	status?: string;
	wait?: string;
	result?: "accepted" | "responded";
}

interface AgentNode {
	id: string;
	name: string;
	actor?: string;
	native?: OrganizationAgent;
	ledger?: ResearchMember;
	parent?: AgentNode;
	nativeParent?: AgentNode;
	ledgerParent?: AgentNode;
	children: number;
	work?: Map<string, TaskLink>;
	mail?: { count: number; latest?: ResearchMessage };
}

interface TaskLink {
	claim?: boolean;
	offer?: boolean;
	finish?: boolean;
	outcomes?: Set<string>;
}

const both = (en: string, zh: string) => language() === "zh-CN" ? zh : en;
const line = (value: string | undefined) => value?.slice(0, 160).replace(/[\p{Cc}\p{Cf}\p{Cs}\p{Zl}\p{Zp}]/gu, " ").trim() || "";
function word(value: string | undefined) {
	const label = line(value);
	return label ? term(label === "sub" ? "subagent" : label).replaceAll("_", " ") : "—";
}
const row = (label: string, value: string): Row => ({ text: `${label} · ${value || "—"}` });

function independentVerdict(ledger: ResearchTask | undefined, snapshot: TaskRow | undefined, assessment: ResearchExperiment["assessment"] | undefined) {
	switch (snapshot?.review) {
		case "accepted": return both("Acceptance recorded", "已记录独立验收");
		case "rejected": return both("Rejection recorded", "已记录独立拒绝");
		case "conflicting_reviews": return both("Conflicting reviews", "独立评审冲突");
		case "invalid_evidence": return both("Evidence invalidated", "证据已失效");
		case "awaiting_review": return both("Awaiting independent review", "等待独立评审");
		case "delivered": return undefined;
	}
	switch (assessment) {
		case "acceptance_recorded": return both("Scientific acceptance mark in ledger", "账本中有科学验收标记");
		case "rejection_recorded": return both("Scientific rejection mark in ledger", "账本中有科学拒绝标记");
		case "conflicting_reviews": return both("Conflicting scientific marks in ledger", "账本中的科学评审标记冲突");
		case "awaiting_scientific_review": return both("Awaiting scientific review", "等待科学评审");
	}
	if (ledger?.state === "succeeded" && ledger.reviews.some(review => review.kind === "acceptance")) {
		return both("Acceptance mark in ledger", "账本中有验收标记");
	}
}

/** Join the two scoped trees using only explicit actor bindings supplied by the caller. */
export function organizationBrowser(research: ResearchEvidence | undefined, refs: readonly OrganizationAgent[], snapshot: TaskSnapshot | undefined): PanelBrowser {
	const project = research?.scope === "project" ? research : undefined;
	const nativeNodes = new Map<string, AgentNode>();
	const actorNodes = new Map<string, AgentNode>();
	const bindings = new Map<string, number>();
	for (const ref of refs) if (ref.actor) bindings.set(ref.actor, (bindings.get(ref.actor) ?? 0) + 1);
	for (const native of refs) {
		const actor = native.actor && bindings.get(native.actor) === 1 ? native.actor : undefined;
		const id = actor ? `actor:${actor}` : `registry:${native.id}`;
		const node: AgentNode = { id, name: line(native.name) || alias("agent", native.id), native, actor, children: 0 };
		nativeNodes.set(native.id, node);
		if (actor) actorNodes.set(actor, node);
	}
	const nodes = [...nativeNodes.values()];
	let ledgerOnly = 0;
	for (const member of project?.members ?? []) {
		const matched = actorNodes.get(member.id);
		if (matched) {
			matched.ledger = member;
			matched.name = line(member.name) || matched.name;
		}
		else {
			const node: AgentNode = { id: `actor:${member.id}`, name: line(member.name) || member.id, actor: member.id, ledger: member, children: 0 };
			actorNodes.set(member.id, node);
			nodes.push(node);
			ledgerOnly++;
		}
	}
	for (const node of nodes) {
		if (node.native?.parent) node.nativeParent = nativeNodes.get(node.native.parent);
		if (node.ledger?.parent) node.ledgerParent = actorNodes.get(node.ledger.parent);
		node.parent = node.nativeParent ?? node.ledgerParent;
	}
	// The projections can disagree after a ref changes. Cut a cycle without fabricating an edge.
	const resolved = new Set<AgentNode>();
	const chain = new Set<AgentNode>();
	let detached = 0;
	for (const node of nodes) {
		let current: AgentNode | undefined = node;
		while (current && !resolved.has(current)) {
			if (chain.has(current)) {
				current.parent = undefined;
				detached++;
				break;
			}
			chain.add(current);
			current = current.parent;
		}
		for (const visited of chain) resolved.add(visited);
		chain.clear();
		if (node.parent) node.parent.children++;
	}

	function taskLink(actor: string | null | undefined, task: string) {
		const node = actor ? actorNodes.get(actor) : undefined;
		if (!node) return;
		const work = node.work ??= new Map();
		let item = work.get(task);
		if (!item) work.set(task, item = {});
		return item;
	}
	const recorded = new Map<string, ResearchTask>();
	const current = new Map<string, TaskRow>();
	const assignments = new Map<string, { owner: string | null; fence: number }>();
	const assessments = new Map<string, ResearchExperiment["assessment"]>();
	for (const experiment of project?.experiments ?? []) assessments.set(experiment.task, experiment.assessment);
	for (const task of project?.tasks ?? []) {
		recorded.set(task.id, task);
		const claim = taskLink(task.owner, task.id);
		if (claim) claim.claim = true;
		const offer = taskLink(task.assignee, task.id);
		if (offer && offer !== claim) offer.offer = true;
		const finish = taskLink(task.finisher, task.id);
		if (finish) finish.finish = true;
	}
	// The snapshot is project-wide. Exact scoped actors are the only way its work enters this tree.
	for (const task of snapshot?.tasks ?? []) {
		current.set(task.id, task);
		if (recorded.has(task.id)) continue;
		const claim = taskLink(task.owner, task.id);
		if (claim) claim.claim = true;
		const offer = taskLink(task.assignee, task.id);
		if (offer && offer !== claim) offer.offer = true;
		const finish = taskLink(task.finisher, task.id);
		if (finish) finish.finish = true;
	}
	for (const assignment of snapshot?.collaboration?.assignments ?? []) {
		assignments.set(assignment.task, assignment);
		if (recorded.has(assignment.task) || current.get(assignment.task)?.owner !== undefined) continue;
		const claim = taskLink(assignment.owner, assignment.task);
		if (claim) claim.claim = true;
	}
	for (const node of nodes) {
		for (const outcome of node.ledger?.outcomes ?? []) {
			const item = taskLink(node.actor, outcome.task);
			if (item) (item.outcomes ??= new Set()).add(outcome.state);
		}
	}

	function noteMail(actor: string | undefined, message: ResearchMessage) {
		const node = actor ? actorNodes.get(actor) : undefined;
		if (!node) return;
		const mail = node.mail ??= { count: 0, latest: undefined };
		mail.count++;
		if (message.committed && (!mail.latest || mail.latest.id < message.id)) mail.latest = message;
	}
	for (const message of project?.messages ?? []) {
		noteMail(message.sender, message);
		for (const receipt of message.deliveries) if (receipt.recipient !== message.sender) noteMail(receipt.recipient, message);
	}

	const tree: PanelItem[] = [];
	let nativeOnly = 0;
	for (const node of nodes) {
		const { native, ledger, actor } = node;
		if (!actor) nativeOnly++;
		const source = native ? actor ? both("Native + ledger", "原生与账本") : both("Native registry only", "仅原生注册表") : both("Ledger only", "仅账本");
		const model = line(native?.model), effort = native?.effort && word(native.effort), wait = line(native?.wait);
		const nativeAlias = native && alias("agent", native.id);
		const details: Row[] = [{ text: source }];
		if (native && nativeAlias) {
			details.push(row(both("Registry ref", "原生代理引用"), nativeAlias), row(both("Native role", "原生角色"), word(native.role)),
				row(both("Runtime status", "运行状态"), word(native.status)), row(both("Model", "模型"), model), row(both("Effort", "推理强度"), effort || ""));
			if (wait) details.push(row(both("Native wait", "原生等待"), wait));
			if (native.result) details.push(row(both("Native outcome", "原生结果"), native.result === "accepted"
				? both("Result accepted by driver", "驱动代理已接收结果") : both("Final response observed", "已观测到最终答复")));
		}
		if (actor) details.push(row(both("Ledger actor", "账本身份"), actor));
		if (ledger) details.push(row(both("Research role", "研究角色"), word(ledger.role)));
		if (native?.parent) details.push(row(both("Native parent", "原生上级"), node.nativeParent?.name ?? both("Outside this view", "在此视图范围之外")));
		if (ledger?.parent) details.push(row(both("Ledger parent", "账本上级"), node.ledgerParent?.name ?? both("Outside this view", "在此视图范围之外")));
		if (node.children) details.push(row(both("Direct delegates in view", "视图内的直接下级"), `${node.children}`));

		let primary: string | undefined;
		let primaryClaim: string | undefined;
		let claimCount = 0;
		const related = node.work;
		const taskRows: PanelItem[] = [];
		for (const [id, item] of related ?? []) {
			const actual = recorded.get(id), recent = current.get(id), assignment = assignments.get(id);
			const sameFence = !actual || actual.fence === null || (assignment?.fence === actual.fence && assignment.owner === actual.owner);
			const sameTask = recent && sameFence && (!actual || recent.state === actual.state && recent.revision === actual.revision) ? recent : undefined;
			const snapshotFence = assignment && assignment.owner === actor ? assignment.fence : undefined;
			const fence = item.claim ? actual ? actual.fence : snapshotFence : undefined;
			const claim = item.claim ? both("Claimed", "已认领") : undefined;
			const offer = item.offer && !claim ? both("Assigned", "已分配") : undefined;
			const finished = item.finish ? both("Result delivered", "已交付结果") : undefined;
			const blocked = line(sameTask?.blocked ?? undefined);
			const verdict = independentVerdict(actual, sameTask, assessments.get(id));
			const state = actual?.state ?? recent?.state;
			const title = line(actual?.title ?? recent?.title);
			const fenceLabel = fence != null ? both(`Fence ${fence}`, `认领代次 ${fence}`) : undefined;
			if (item.claim && claimCount++ === 0) {
				primary = id;
				primaryClaim = fenceLabel ? `${id} · ${fenceLabel}` : id;
				details.push(row(both("Current claim", "当前认领"), primaryClaim));
			}
			const taskDetail: Row[] = [{ text: title && title !== id ? `${id} · ${title}` : id }];
			if (state) taskDetail.push(row(both("Task state", "任务状态"), word(state)));
			for (const association of [claim, offer, finished]) if (association) taskDetail.push({ text: association });
			if (fenceLabel) taskDetail.push({ text: fenceLabel });
			if (blocked) taskDetail.push(row(both("Task blocker", "任务阻塞原因"), blocked));
			if (item.outcomes?.size) taskDetail.push(row(both("Recorded activity", "已记录的活动"), [...item.outcomes].map(word).join(" · ")));
			if (verdict || state === "succeeded") taskDetail.push(row(both("Independent verdict", "独立评审结果"), verdict ?? both("No verdict in view", "视图内无评审结果")));
			taskRows.push({ id: `task:${node.id}:${id}`, parent: `work:${node.id}`, label: id,
				subtitle: [claim ?? offer ?? finished ?? (state && word(state)), fenceLabel, blocked && both("Blocked", "已阻塞"), verdict].filter(Boolean).join(" · "),
				detail: [{ title: both("Task and outcome", "任务与结果"), rows: taskDetail }], task: id, timeline: `task:${id}` });
		}
		if (claimCount > 1) details.push(row(both("Current claims in view", "视图内的当前认领"), `${claimCount}`));
		const sections: Section[] = [{ title: both("Agent record", "代理记录"), rows: details }];
		if (actor) sections.push({ title: both("Scoped communication", "范围内的通信"), rows: [
			{ text: project ? both(`${node.mail?.count ?? 0} associated ledger messages in view`, `视图内关联账本消息 ${node.mail?.count ?? 0} 条`)
				: both("Ledger mailbox unavailable", "账本信箱不可用") },
			{ text: both("Open Communication to see messages sent by or delivered to this actor.", "打开通信页查看该身份发出或收到的消息。"), tone: "dim" },
		] });
		tree.push({ id: node.id, parent: node.parent?.id, label: node.name,
			subtitle: [source, word(ledger?.role ?? native?.role), native?.status && word(native.status),
				model && effort ? `${model}/${effort}` : model || effort, primaryClaim, wait && both("Waiting", "等待中")].filter(Boolean).join(" · "),
			detail: sections, task: primary, agent: actor, timeline: actor ? `actor:${actor}` : nativeAlias ? `id:${nativeAlias}` : undefined,
			search: actor && nativeAlias ? `${actor} ${nativeAlias}` : actor ?? nativeAlias,
			tone: native?.status === "running" ? "accent" : native ? undefined : "dim", initialOpen: !node.parent && (native?.role === "main" || ledger?.role === "main") });
		if (related?.size) {
			tree.push({ id: `work:${node.id}`, parent: node.id, label: both("Tasks and outcomes", "任务与结果"), subtitle: both(`${related.size} linked tasks`, `关联任务 ${related.size} 项`), tone: "dim" });
			for (const task of taskRows) tree.push(task);
		}
		if (node.mail?.latest) {
			const { id, route, topic, task } = node.mail.latest;
			tree.push({ id: `mail:${node.id}`, parent: node.id, label: both("Latest committed message", "最近已提交的消息"),
				subtitle: [`#${id}`, word(route), topic && word(topic)].filter(Boolean).join(" · "), task, agent: actor,
				timeline: `link:mail:${id}`, tone: "dim" });
		}
	}

	const coverage: Row[] = [
		{ text: both(`${nativeNodes.size} native refs (${nativeOnly} unmatched) · ${ledgerOnly} ledger-only actors`,
			`原生引用 ${nativeNodes.size} 个（未匹配 ${nativeOnly} 个）· 仅账本身份 ${ledgerOnly} 个`) },
		{ text: both("Scope: current session tree · native registry and same-root ledger participants.", "范围：当前会话树的原生注册表与同根账本成员。"), tone: "dim" },
	];
	if (!project?.members.length) coverage.push({ text: both("No same-root participants in the available ledger view.", "可用账本视图内没有同根成员。"), tone: "dim" });
	if (project?.team.capped) coverage.push({ text: both("Ledger membership is capped.", "账本成员读取已达上限。"), tone: "warning" });
	if (project?.messagesCapped) coverage.push({ text: both("Mailbox counts cover the bounded message window.", "信箱数量仅涵盖限定的消息窗口。"), tone: "dim" });
	if (project?.capped) coverage.push({ text: both("Ledger history is bounded.", "账本历史读取范围有限。"), tone: "dim" });
	if (detached) coverage.push({ text: both(`${detached} cyclic delegation links omitted.`, `已省略 ${detached} 条形成环路的委派链接。`), tone: "warning" });
	return {
		sections: [{ title: both("Agent tree", "代理树"), rows: coverage }], rows: tree,
		empty: both("No agents in this session tree.", "当前会话树内没有代理。"),
		hint: both("Expand an agent for delegates and task links. Open details for role, waits and scoped communication.", "展开代理可查看下级与任务链接。打开详情可查看角色、等待与范围内的通信。"),
		stacked: true,
	};
}
