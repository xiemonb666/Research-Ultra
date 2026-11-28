import { eventText, language, term, tr } from "./control_center_i18n";
import type { IntelligenceSources } from "./control_center_intelligence";
import { DAY, type Observation } from "./control_center_observation";
import type { PanelBrowser, PanelItem } from "./control_center_panels";
import type { ResearchEvidence } from "./control_center_research";
import { block, sourceState } from "./control_center_sections";
import type { Section, Tone } from "./control_center_view";

const ui = (en: string, zh: string) => language() === "zh-CN" ? zh : en;
const unknown = () => term("unknown");
const mechanisms = [
	["team", "Agent collaboration", "Agent 协作", [
		["team-formation", "Team formation", "团队组建", "Native dispatch and registry entries describe runtime activity. Project ledger entries identify joined research actors.", "原生派遣与注册表记录运行状态，项目账本记录已加入的研究参与者。"],
		["team-task", "Shared Todo", "共享 Todo", "Task ownership, execution and acceptance have separate receipts.", "任务归属、执行与验收各有独立记录。"],
		["team-mail", "Direct mail and mailbox", "直信与收件箱", "The mail sample includes direct and broadcast routes. Delivery, inbox return and acknowledgment have separate meanings.", "邮件样本包括直信与广播。交付、收件箱返回与确认是不同的记录。"],
		["team-recursion", "Recursion", "递归协作", "Depth counts parent edges from the recorded project root.", "深度按距已记录项目根的父子边数计算。"],
	]],
	["harness", "Harness²", "Harness²", [
		["harness-bottleneck", "Bottlenecks and selection", "瓶颈与步骤选择", "Operational trials compare missing direct review marks. Adoption and downstream impact require separate evidence.", "运行试验比较缺少的直接评审标记。采纳及后续影响需要独立证据。"],
		["harness-candidate", "Candidates and references", "候选与参考基线", "Development results apply to the recorded contrast and its repeats.", "开发结果的适用范围为已记录的对照与重复试验。"],
		["harness-probe", "Invariant and domain probes", "不变量与领域探针", "Probe acceptance marks and matched development assessments have their own scope.", "探针验收标记与配对开发评估各有适用范围。"],
		["harness-compose", "Composition", "组合", "A staged composition and its accepted dependencies are separate evidence.", "已暂存的组合与通过验收的依赖分别记录。"],
		["harness-recursion", "Recursion and transfer", "递归与迁移", "Parent rounds, earlier trials and transfer registration identify provenance. Gain after transfer requires a matched comparison.", "父轮次、早期试验及迁移登记标明来源。迁移收益需要匹配对照。"],
	]],
	["knowledge", "RU-SKB", "RU-SKB", [
		["knowledge-formation", "Formation and release", "形成与发布", "Release metadata covers the current project's authorized audience.", "发布元数据覆盖当前项目获授权可见的版本。"],
		["knowledge-search", "Search", "检索", "Catalog results record discovery of references.", "目录结果记录发现的引用。"],
		["knowledge-use", "Open and bind", "打开与绑定", "A version can be opened and integrity-checked, or bound as task evidence. Scientific use remains a separate observation.", "版本可被打开并校验完整性，也可绑定为任务证据。科研使用需另有观测。"],
		["knowledge-transfer", "Transfer", "知识迁移", "Local pins identify an exact shared revision. Reuse and transfer gain require separate measurements.", "本地固定引用指向确切共享版本。复用与迁移收益需要单独测量。"],
	]],
	["context", "CLM and context", "CLM 与上下文", [
		["context-decision", "Context decisions", "上下文决策", "Recommendations, provider prompt anchors and observed cache receipts are tracked separately.", "建议、服务商提示用量锚点与实际缓存回执分别记录。"],
		["context-carry", "Evidence Carry and retrieval", "证据携带与取回", "Carry admission, returned bytes and subsequent use have separate evidence.", "携带准入、返回字节数与后续使用分别举证。"],
		["context-compaction", "Compaction", "上下文压缩", "Native entries report before and after token estimates. Evidence retention requires a separate check.", "原生记录提供压缩前后的 Token 估算。证据保留情况需另行核验。"],
		["context-offload", "Offload", "证据卸载", "A staged choice and an applied request projection are separately recorded.", "卸载暂存决策与已应用的请求投影分别记录。"],
		["context-handoff", "Handoff", "上下文交接", "A handoff entry records the native context transition. Receipt and downstream use need separate evidence.", "交接条目记录原生上下文切换。接收和后续使用需另有证据。"],
	]],
	["memory", "Long-term memory", "长期记忆", [
		["memory-retain", "Retain and edit", "保留与编辑", "The scoped bank has item snapshots. Tool receipts can record storage, queuing or an edit.", "项目记忆库提供条目快照，工具回执可记录存储、排队或编辑。"],
		["memory-recall", "Recall and reflection", "回忆与反思", "Retrieval counters and delivered updates describe access. Relevance and impact require measurement.", "取回计数与交付更新描述访问。相关性和影响需独立测量。"],
	]],
	["science", "Scientific Discovery", "科学发现", [
		["science-question", "Questions and hypotheses", "问题与假设", "Question and hypothesis metadata describe the recorded design.", "问题与假设元数据描述已记录的设计。"],
		["science-experiment", "Experiments and runner receipts", "实验与运行回执", "Preregistration, execution and artifact binding carry different evidence.", "预注册、执行及产物绑定各有不同的证据。"],
		["science-decision", "Decisions and independent review", "决策与独立评审", "Selection, protocol-bound review marks and a currently revalidated acceptance are separate observations.", "步骤选择、与协议绑定的评审标记及经当前复核的验收均为独立记录。"],
	]],
	["advisor", "Advisor", "Advisor", [
		["advisor-call", "Review calls", "审查调用", "An advise call or result describes a review tool operation.", "advise 调用或返回描述一次审查工具操作。"],
		["advisor-delivery", "Delivered findings", "意见交付", "The journal records delivery and severity. Response and independent validation require separate evidence.", "会话日志记录交付与严重程度。回应及独立验证需另有证据。"],
	]],
] as const;

type Mechanism = (typeof mechanisms)[number];
type Branch = Mechanism[3][number][0];
const todoOperations: Record<string, true> = { board: true, define: true, revise: true, reopen: true, assign: true, claim: true,
	finish: true, release: true, cancel: true, transfer: true, park: true, deliverable: true };
const committedStates: Record<string, true> = {
	collaborator_joined: true, message_committed: true, messages_acknowledged: true, mail_subscribe: true, mail_unsubscribe: true,
	harness_enrolled: true, harness_arm_staged: true, harness_transfer_staged: true, harness_step_selected: true, science_step_selected: true,
	knowledge_linked: true, knowledge_bound: true, context_checkpoint: true, gate_attested: true, gate_revoked: true, evidence_published: true,
	evidence_retired: true, research_result_invalidated: true, science_question_registered: true, science_experiment_registered: true,
	blind_enrolled: true, blind_started: true, blind_invalidated: true, blind_dispatch_reserved: true, blind_report_recorded: true, blind_released: true,
};
const failedStates: Record<string, true> = { error: true, failed: true, launch_failed: true, timed_out: true, timeout: true, aborted: true,
	interrupted: true, invalid_evidence: true, invalidated: true, research_result_invalidated: true, blind_invalidated: true,
	execution_failed_or_invalidated: true, "binding mismatch": true, "seal mismatch": true };
const attentionStates: Record<string, true> = { blocked: true, cancelled: true, rejected: true, declined: true, "not reached": true, refused: true,
	unavailable: true, publication_unavailable: true, unauthorized_role: true, over_budget: true, unverified_headroom: true,
	unverified_or_insufficient_headroom: true, branch_or_capacity_changed: true, checkpoint_evidence_changed: true, research_step_deferred: true,
	offload_disabled: true, no_executable_step: true, no_gain: true, "no cache read": true, "no result": true, incomplete: true, uncertain: true,
	quality_regression: true, baseline_dominates_observed_axes: true, tradeoff: true, concern: true, blocker: true };

function branchOf(event: Observation, recursiveActors: ReadonlySet<string>, nativeChildren: ReadonlySet<string>): Branch | undefined {
	const { kind, label, source, state } = event;
	const separator = source === "journal" ? label.indexOf(" · ") : -1;
	const op = separator >= 0 ? label.slice(separator + 3) : "";
	switch (kind) {
		case "agent":
			if (source === "ledger" && event.agent === "subagent") return event.actor && recursiveActors.has(event.actor) ? "team-recursion" : "team-formation";
			if (source === "registry" && event.agent === "subagent") {
				const parent = event.details.find(detail => detail.startsWith("Parent "));
				return parent && nativeChildren.has(parent.slice(7)) ? "team-recursion" : "team-formation";
			}
			if (label === "Native task dispatch") return "team-formation";
			return;
		case "task":
			if (source === "ledger" && state === "collaboration_opened") return "team-formation";
			if ((source === "ledger" && event.task && (state.startsWith("research_task_") || state === "research_step_deferred"))
				|| (label.startsWith("RU project · ") && Object.hasOwn(todoOperations, op))) return "team-task";
			return;
		case "communication": return "team-mail";
		case "harness":
			if (state === "harness_transfer_staged" || op === "harness_transfer" || label.startsWith("Development lesson ") || state === "reused") return "harness-recursion";
			if (label === "Matched Lab assessment" || event.details.some(detail => detail === "Lane: invariant" || detail === "Lane: domain")) return "harness-probe";
			if (event.details.includes("Lane: composition")) return "harness-compose";
			if (source === "lab" || op === "harness_enroll" || op === "harness_stage" || state === "harness_enrolled" || state === "harness_arm_staged"
				|| event.details.includes("Lane: reference")) return "harness-candidate";
			return "harness-bottleneck";
		case "knowledge":
			if (source === "bank") return "knowledge-formation";
			if (state === "knowledge_linked" || op === "knowledge_link") return "knowledge-transfer";
			return op === "knowledge_search" || op === "knowledge" ? "knowledge-search" : "knowledge-use";
		case "context":
			if (label === "Compaction" && state === "handoff" || event.details.includes("Action: handoff")) return "context-handoff";
			if (op === "offload" || label === "Evidence offload" || event.details.includes("Action: offload")) return "context-offload";
			if (label === "Compaction" || label.startsWith("Automatic compaction") || label === "Context reset" || label === "Branch summary"
				|| event.details.includes("Action: compact")) return "context-compaction";
			if (label === "Evidence Carry" || label === "Task evidence Carry" || label === "clm_packet" || op === "restore" || op === "packet") return "context-carry";
			return "context-decision";
		case "memory":
			return label === "retain" || label === "memory_edit" || source === "bank" && state !== "retrieval recorded" ? "memory-retain" : "memory-recall";
		case "science":
			if (state === "science_question_registered" || op === "science_question" || op === "discovery" || label.startsWith("hypothesis · ")) return "science-question";
			if (source === "receipt" || state === "science_experiment_registered" || op === "science_experiment" || label.startsWith("experiment · ")) return "science-experiment";
			return "science-decision";
		case "advisor": return label === "Advisor delivery" ? "advisor-delivery" : "advisor-call";
		default: return;
	}
}

const enum Mark { Invocation = 1, Commit = 2, Decision = 4, Integrity = 8, Validation = 16, Benefit = 32, Failure = 64, Attention = 128, Action = 256 }
const metrics = [
	[Mark.Invocation, "Observed invocations", "已观测调用"], [Mark.Commit, "Committed operations", "已提交操作"],
	[Mark.Decision, "Decisions", "决策"], [Mark.Integrity, "Integrity checks", "完整性校验"],
	[Mark.Validation, "Independent validation", "独立验证"], [Mark.Benefit, "Benefit evidence", "收益证据"],
	[Mark.Failure, "Failures", "失败"], [Mark.Attention, "Other abnormal outcomes", "其他异常结果"],
] as const;

function marks(event: Observation, branch: Branch) {
	const { label, level, source, state } = event;
	let mask = 0;
	if (state === "invoked" && level === "invoked") mask |= Mark.Invocation;
	if ((source === "ledger" && level && (Object.hasOwn(committedStates, state) || state.startsWith("research_task_")))
		|| (source === "bank" && branch === "knowledge-formation" && level === "executed")
		|| (source === "journal" && (label === "Evidence offload" && state === "projected" || label === "Compaction"
			|| branch === "memory-retain" && (state === "stored" || state === "updated" || state === "deleted" || state === "invalidated")))) mask |= Mark.Commit;
	if (level === "decision" || label === "Matched Lab assessment" || label === "Automatic compaction" || label === "Cache warmer decision"
		|| state === "promote" || state === "rollback" || state === "research_step_deferred"
		|| (state === "gate_attested" && event.details.includes("Gate: decision"))) mask |= Mark.Decision;
	if (level === "integrity" || event.id.startsWith("op-harness:") && state === "no_gain") mask |= Mark.Integrity;
	if (level === "verified" && source === "journal" && label === "RU project · deliverable" && state === "accepted") mask |= Mark.Validation;
	if (level === "benefit" || label === "Matched Lab assessment" && state === "candidate_dominates_observed_axes") mask |= Mark.Benefit;
	if (Object.hasOwn(failedStates, state)) mask |= Mark.Failure;
	if (Object.hasOwn(attentionStates, state) || state.startsWith("unverified_")) mask |= Mark.Attention;
	if ((source === "lab" && (label.startsWith("Dev contrast · ") || label.startsWith("Development lesson ")))
		|| (source === "receipt" && state === "succeeded") || (source === "bank" && state === "retrieval recorded")) mask |= Mark.Action;
	// Setup and context anchors carry metadata. Only a confirmed dispatch or explicit invocation counts as native dispatch activity.
	if (mask || (level && state !== "collaboration_opened" && label !== "Initial recall journal" && label !== "Provider prompt anchor"
		&& (label !== "Native task dispatch" || state === "dispatch recorded"))) mask |= Mark.Action;
	return mask;
}

interface Capture {
	actions: number;
	days: number[];
	stageCounts: number[];
	sources: Map<Observation["source"], number>;
	first: number;
	last: number;
	count: number;
	undated: number;
}

function emptyCapture(): Capture {
	return { actions: 0, days: Array<number>(7).fill(0), stageCounts: Array<number>(metrics.length).fill(0), sources: new Map(),
		first: Infinity, last: -Infinity, count: 0, undated: 0 };
}

function record(capture: Capture, event: Observation, mask: number, valid: boolean, day: number) {
	capture.count++;
	capture.sources.set(event.source, (capture.sources.get(event.source) ?? 0) + 1);
	if (valid) {
		capture.first = Math.min(capture.first, event.at);
		capture.last = Math.max(capture.last, event.at);
	} else capture.undated++;
	if (mask & Mark.Action) {
		capture.actions++;
		if (valid && day >= 0 && day < 7) capture.days[day]!++;
	}
	for (let i = 0; i < metrics.length; i++) if (mask & metrics[i]![0]) capture.stageCounts[i]!++;
}

const stamp = (at: number) => new Date(at).toISOString().slice(0, 19).replace("T", " ") + "Z";
const nRecords = (n: number) => ui(n === 1 ? "1 record" : `${n} records`, `${n} 条记录`);
const flag = (value: boolean | undefined) => value === undefined ? unknown() : ui(value ? "yes" : "no", value ? "是" : "否");

function trend(capture: Capture, dates: readonly string[]): Section {
	const cells = dates.map((date, i) => `${date}  ${capture.days[i]}`);
	return block(ui("7 UTC days · sampled action records", "7 个 UTC 日 · 已采样行为记录"), [
		cells.slice(0, 4).join("  ·  "), cells.slice(4).join("  ·  "),
		ui("Today is partial. Zero describes the sample. Several records can refer to one operation.", "今日尚未结束。零表示样本中无相应记录。同一操作可以产生多条记录。"),
	]);
}

function coverage(capture: Capture, capped: boolean, shown?: number): Section {
	const bySource = [...capture.sources].map(([source, count]) => `${term(source)} ${count}`).join(" · ");
	return block(ui("Coverage", "覆盖范围"), [
		capture.count ? ui(`Captured records ${capture.count} · ${bySource}`, `已采样记录 ${capture.count} · ${bySource}`)
			: ui("Observed sources unknown · no matching records in this sample.", "观测来源未知 · 样本中无匹配记录。"),
		...(Number.isFinite(capture.first) ? [ui(`Observed range ${stamp(capture.first)} to ${stamp(capture.last)}`, `观测时段 ${stamp(capture.first)} 至 ${stamp(capture.last)}`)] : []),
		...(capture.undated ? [{ text: ui(`Invalid or future timestamps ${capture.undated} · excluded from time comparisons`, `时间无效或超前 ${capture.undated} 条 · 已排除出时间比较`), tone: "warning" as const }] : []),
		...(shown !== undefined && shown < capture.count ? [ui(`Tree shows ${shown} of ${capture.count} captured records. See Timeline for additional records with valid timestamps.`, `树中显示 ${capture.count} 条采样记录中的 ${shown} 条。更多具有有效时间的记录见时间线。`)] : []),
		capped ? ui("Source caps reached. Coverage outside the sample is unknown.", "已达到部分来源的采样上限，样本之外的覆盖情况未知。")
			: ui("Coverage outside the observed records is unknown.", "已观测记录之外的覆盖情况未知。"),
	]);
}

function evidenceSummary(capture: Capture, enabled: boolean | undefined, applicable: boolean | undefined, child = false): Section {
	return block(ui("Observed stages", "观测阶段"), [
		...(child ? [ui(`Enabled ${unknown()} · Applicable ${unknown()}`, `启用 ${unknown()} · 适用 ${unknown()}`),
			ui(`Parent mechanism · enabled ${flag(enabled)} · applicable ${flag(applicable)}`, `上级机制 · 启用 ${flag(enabled)} · 适用 ${flag(applicable)}`)]
			: [ui(`Enabled ${flag(enabled)} · Applicable ${flag(applicable)}`, `启用 ${flag(enabled)} · 适用 ${flag(applicable)}`)]),
		...metrics.map(([, en, zh], i) => `${ui(en, zh)} · ${capture.stageCounts[i] ? nRecords(capture.stageCounts[i]!) : ui("Unobserved in sample", "样本中未观测")}`),
	]);
}

function projectCoverage(sources: IntelligenceSources): Section {
	const scope = sources.scope?.state === "ready" ? sources.scope.value : undefined;
	const linked = sources.linked?.state === "ready" ? sources.linked.value : undefined;
	return block(tr("Project scope"), [
		scope ? `${scope.id} · ${tr(scope.origin === "checkout" ? "Enclosing checkout" : scope.origin === "launcher" ? "Bound directory" : "Session directory")}`
			: tr("Project scope unavailable."),
		tr`Journal ${sources.journal} · native tree ${sources.native} · research ledger ${sourceState(sources.research)}`,
		...(sources.nativeJournals !== undefined ? [tr`${sources.nativeJournals} native journals sampled`] : []),
		...(sources.concurrent !== undefined ? [tr`Concurrent agents in the native registry ${sources.concurrent}`] : []),
		...(linked ? [ui(`Other authorized scopes ${linked.projects.length} · unavailable ${linked.unavailable}`, `其他获授权范围 ${linked.projects.length} · 不可用 ${linked.unavailable}`)] : []),
		...(sources.capped ? [tr("Bounded / partial")] : []),
		tr("Panel observations add no model requests or prompt tokens."),
	]);
}

function snapshotDetail(research: ResearchEvidence | undefined, branch: Branch): Section[] {
	if (research?.scope !== "project") return [];
	const limit = 8;
	if (branch === "team-recursion") {
		const names = new Map(research.members.map(member => [member.id, member.name]));
		return [block(ui("Recorded project tree", "已记录的项目树"), [
			research.team.maxDepth === undefined ? ui(`Maximum depth ${unknown()}`, `最大深度 ${unknown()}`)
				: ui(`Maximum depth ${research.team.maxDepth} parent edges`, `最大深度 ${research.team.maxDepth} 条父子边`),
			...research.team.branches.slice(0, limit).map(path => path.map(id => names.get(id) ?? id).join(" → ")),
			...(research.team.branches.length > limit ? [ui(`Showing ${limit} of ${research.team.branches.length} sampled branch paths`, `显示 ${research.team.branches.length} 条已采样分支路径中的 ${limit} 条`)] : []),
		])];
	}
	if (branch === "knowledge-use" || branch === "knowledge-transfer") {
		const pins = branch === "knowledge-use" ? research.knowledge.filter(pin => pin.tasks.length) : research.knowledge;
		return pins.length ? [block(ui("Versioned pins in the current board sample", "当前任务板样本中的版本引用"), [
			...pins.slice(0, limit).map(pin => `${pin.id}@${pin.version} ← ${pin.item}@${pin.sourceVersion} · ${pin.tasks.map(task => `${task.id} [${term(task.state)}]`).join(" · ") || unknown()}`),
			...(pins.length > limit ? [ui(`Showing ${limit} of ${pins.length} sampled pins`, `显示 ${pins.length} 个已采样引用中的 ${limit} 个`)] : []),
		])] : [];
	}
	if (branch === "science-question" && research.questions.length) {
		return [block(ui("Registered questions", "已登记问题"), [
			...research.questions.slice(0, limit).map(question => `${question.id}${question.parent ? ` ← ${question.parent}` : ""} · `
				+ ui(`${question.hypotheses.length} sampled hypotheses`, `${question.hypotheses.length} 个已采样假设`)
				+ (question.hypotheses.length ? ` · ${question.hypotheses.map(hypothesis => hypothesis.id).join(" / ")}` : "")
				+ (question.alphaPpm === undefined ? "" : ` · α ${question.alphaPpm} ppm`)),
			...(research.questions.length > limit ? [ui(`Showing ${limit} of ${research.questions.length} sampled questions`, `显示 ${research.questions.length} 个已采样问题中的 ${limit} 个`)] : []),
		])];
	}
	if (branch === "science-experiment" || branch === "science-decision") {
		return research.experiments.length ? [block(ui("Experiment protocol and review marks", "实验协议与评审标记"), [
			...research.experiments.slice(0, limit).map(exp => `${exp.question} → ${exp.id} → ${exp.task} · ${term(exp.state)} · ${term(exp.assessment)}`
				+ (exp.design ? ` · ${tr`Shared design preregistered ${exp.design.id}@${exp.design.version}`}` : "")),
			...(research.experiments.length > limit ? [ui(`Showing ${limit} of ${research.experiments.length} sampled experiments`, `显示 ${research.experiments.length} 个已采样实验中的 ${limit} 个`)] : []),
		])] : [];
	}
	if (branch.startsWith("harness-") && branch !== "harness-bottleneck") {
		const episodes = branch === "harness-recursion" ? research.harness.filter(episode => episode.parent || episode.source || episode.transfer) : research.harness;
		return episodes.length ? [block(ui("Registered Harness² episodes", "已登记的 Harness² 轮次"), [
			...episodes.slice(0, limit).flatMap(episode => {
				const arms = episode.arms.filter(arm => branch === "harness-candidate" ? arm.lane === "reference"
					: branch === "harness-probe" ? arm.lane === "invariant" || arm.lane === "domain" : arm.lane === "composition");
				return [`${episode.id} · ${episode.family} · ${episode.cue} · ${term(episode.state)}`,
					...arms.map(arm => `${term(arm.lane)} · ${arm.task} · ${arm.component} · ${term(arm.state)}${arm.reviews.length ? ` · ${arm.reviews.map(review => term(review.kind)).join(" / ")}` : ""}`),
					...(branch === "harness-probe" && episode.selectedProbes.length ? [ui(`Selected probes ${episode.selectedProbes.map(term).join(" / ")}`, `已选探针 ${episode.selectedProbes.map(term).join(" / ")}`)] : []),
					...(branch === "harness-recursion" ? [
						...(episode.parent ? [tr`Previous round ${episode.parent}`] : []),
						...(episode.source ? [tr`Experience source ${episode.source}`] : []),
						...(episode.transfer ? [tr`Transfer registration ${episode.transfer.source} · ledger event ${episode.transfer.event}`] : []),
					] : []),
				];
			}),
			...(episodes.length > limit ? [ui(`Showing ${limit} of ${episodes.length} sampled episodes`, `显示 ${episodes.length} 个已采样轮次中的 ${limit} 个`)] : []),
		])] : [];
	}
	return [];
}

interface CapturedEvent { event: Observation; mask: number; timed: boolean }
const rowLimit = 6;
const eventGroups = [
	["abnormal", "Failures and abnormal outcomes", "失败与异常结果"],
	["decisions", "Decisions", "决策"],
	["results", "Recorded results and checks", "已记录结果与校验"],
	["other", "Other observations", "其他观测"],
] as const;

function eventItem(branch: Branch, parent: string, { event, mask, timed }: CapturedEvent): PanelItem {
	const label = event.label === event.task ? event.label : eventText(event.label);
	const status = term(event.state);
	const when = timed ? stamp(event.at) : ui("Invalid or future time", "时间无效或超前");
	const actor = event.actorDisplay ?? event.actor;
	const tone: Tone = mask & Mark.Failure ? "error" : !timed || mask & Mark.Attention ? "warning" : mask & (Mark.Validation | Mark.Benefit) ? "success" : "dim";
	return { id: `${branch}:event:${event.id}`, parent, label: `${label} · ${status}`, subtitle: `${when} · ${term(event.source)}`, tone,
		task: event.task, agent: event.actor === "User" ? undefined : event.actor,
		timeline: event.at >= 0 && event.at <= 8.64e15 ? `id:${event.id}` : undefined,
		search: [event.id, event.label, event.state, event.link, event.actorDisplay, event.route, event.topic, ...(event.related ?? [])].filter(Boolean).join(" "),
		detail: [block(ui("Observation", "观测记录"), [
			`${label} · ${status}`, `${event.id} · ${when} · ${term(event.source)}`,
			...(actor ? [ui(`Actor ${actor}`, `参与者 ${actor}`)] : []),
			...(event.task ? [ui(`Task ${event.task}`, `任务 ${event.task}`)] : []),
			...(event.route ? [ui(`Route ${term(event.route)}`, `路由 ${term(event.route)}`)] : []),
			...(event.topic ? [ui(`Topic ${term(event.topic)}`, `主题 ${term(event.topic)}`)] : []),
			...((mask & (Mark.Action - 1)) ? [metrics.filter(([stage]) => (mask & stage) !== 0).map(([, en, zh]) => ui(en, zh)).join(" · ")] : []),
			...event.details.map(eventText),
		])],
	};
}

export function mechanismBrowser(sources: IntelligenceSources, events: readonly Observation[], now: number): PanelBrowser {
	const research = sources.research?.state === "ready" ? sources.research.value : undefined;
	const scope = sources.scope?.state === "ready" ? sources.scope.value.id : undefined;
	const recursiveActors = new Set(research?.members.filter(member => member.depth > 1).map(member => member.id));
	const nativeChildren = new Set<string>();
	for (const event of events) {
		if (event.source === "registry" && event.agent === "subagent" && event.actor && (!event.project || event.project === scope)) nativeChildren.add(event.actor);
	}
	const utcDay = Math.floor(now / DAY);
	const dates = Array.from({ length: 7 }, (_, i) => new Date((utcDay + i - 6) * DAY).toISOString().slice(0, 10));
	const overall = emptyCapture();
	const roots = new Map<Mechanism[0], Capture>();
	const branches = new Map<Branch, { root: Capture; capture: Capture; records: CapturedEvent[] }>();
	for (const [id, , , children] of mechanisms) {
		const root = emptyCapture();
		roots.set(id, root);
		for (const [branch] of children) branches.set(branch, { root, capture: emptyCapture(), records: [] });
	}
	const seen = new Set<string>();
	for (const event of events) {
		if (event.project && event.project !== scope || seen.has(event.id)) continue;
		const branch = branchOf(event, recursiveActors, nativeChildren);
		if (!branch) continue;
		seen.add(event.id);
		const bucket = branches.get(branch)!;
		const mask = marks(event, branch);
		const timed = Number.isFinite(event.at) && event.at >= 0 && event.at <= Math.min(now, 8.64e15);
		const day = timed ? Math.floor(event.at / DAY) - utcDay + 6 : -1;
		bucket.records.push({ event, mask, timed });
		record(bucket.capture, event, mask, timed, day);
		record(bucket.root, event, mask, timed, day);
		record(overall, event, mask, timed, day);
	}
	const rows: PanelItem[] = [];
	const subtitle = (capture: Capture) => capture.actions ? ui(`${capture.actions} sampled action records`, `${capture.actions} 条已采样行为记录`) : tr("Unobserved");
	const toneOf = (capture: Capture) => capture.stageCounts[6] ? "error" : capture.stageCounts[7] || capture.undated ? "warning" : capture.actions ? "accent" : "dim";
	mechanisms.forEach(([id, en, zh, children], index) => {
		const root = roots.get(id)!;
		const enabled = sources.enabled[index], applicable = sources.applicable[index];
		rows.push({ id, label: ui(en, zh), subtitle: subtitle(root), tone: toneOf(root), search: `${en} ${zh}`,
			detail: [evidenceSummary(root, enabled, applicable), trend(root, dates), coverage(root, sources.capped)] });
		for (const [branch, subEn, subZh, noteEn, noteZh] of children) {
			const { capture, records } = branches.get(branch)!;
			const groups = eventGroups.map(() => [] as CapturedEvent[]);
			records.sort((a, b) => Number(a.timed) - Number(b.timed) || (a.timed && b.timed ? b.event.at - a.event.at : 0) || a.event.id.localeCompare(b.event.id));
			for (const item of records) {
				const group = !item.timed || item.mask & (Mark.Failure | Mark.Attention) ? 0
					: item.mask & Mark.Decision ? 1 : item.mask & (Mark.Commit | Mark.Integrity | Mark.Validation | Mark.Benefit) ? 2 : 3;
				groups[group]!.push(item);
			}
			const shown = groups.reduce((total, group) => total + Math.min(rowLimit, group.length), 0);
			rows.push({ id: branch, parent: id, label: ui(subEn, subZh), subtitle: subtitle(capture), tone: toneOf(capture), search: `${subEn} ${subZh}`,
				detail: [evidenceSummary(capture, enabled, applicable, true), block(ui("Interpretation", "解读"), [ui(noteEn, noteZh)]),
					...snapshotDetail(research, branch), trend(capture, dates), coverage(capture, sources.capped, shown)] });
			eventGroups.forEach(([groupId, groupEn, groupZh], i) => {
				const group = groups[i]!;
				if (!group.length) return;
				const parent = `${branch}:${groupId}`;
				rows.push({ id: parent, parent: branch, label: ui(groupEn, groupZh), subtitle: nRecords(group.length), tone: i === 0 ? "warning" : "dim" });
				for (const item of group.slice(0, rowLimit)) rows.push(eventItem(branch, parent, item));
			});
		}
	});
	return { sections: [projectCoverage(sources), trend(overall, dates)], rows,
		empty: ui("No mechanisms match the filter.", "没有符合筛选条件的机制。"),
		hint: ui("Enter expand/open · d details · / search · l Timeline · t task · o agent", "Enter 展开或打开 · d 详情 · / 搜索 · l 时间线 · t 任务 · o Agent") };
}
