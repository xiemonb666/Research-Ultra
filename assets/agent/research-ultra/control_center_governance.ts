import type { ExtensionContext } from "@oh-my-pi/pi-coding-agent";
import type { Source } from "./control_center_data";
import { language } from "./control_center_i18n";
import type { PanelBrowser, PanelItem } from "./control_center_panels";
import type { Section } from "./control_center_view";
import { inProject, projectBehavior, projectDriver } from "./research_project_client";

const modes = {
	"radical-exploration": ["激进探索", "Radical Exploration"],
	"rapid-validation": ["快速验证", "Rapid Validation"],
	"mechanism-discovery": ["机制发现", "Mechanism Discovery"],
	integration: ["机制整合", "Integration"],
	"scientific-confirmation": ["科学确证", "Scientific Confirmation"],
} as const;
type PolicyPin = { id: string; version: number; scope: string };
interface Detector { kind: string; state: string; reason: string; evidence: unknown[] }
interface Intervention {
	id: string;
	type: string;
	state: string;
	title: string;
	reason: string;
	action: string;
	evidence: unknown[];
	cooldownUntil?: number;
	expires?: number;
	response?: string;
	rebuttalEvidence?: readonly (readonly [string, number])[];
}
export interface BehaviorView {
	scope: { project?: string; session?: string; question?: string; focus?: string };
	state: { revision: number; configuredRevision?: number; setting: string; mode?: string; reason?: string };
	effective: { mode?: string; version?: string; source?: string; recommended?: string; rule?: PolicyPin; stage?: PolicyPin; reason?: string };
	candidate?: Intervention | null;
	interventions: Intervention[];
	detectors: Detector[];
	history?: unknown[];
	network?: { state: string; relations: { state: string; project: string; reason: string; evidence: unknown[] }[] };
	progress?: { counts: Record<string, number>; work: { id: string; state: string; evidence: unknown }[]; outcomes: unknown[] };
	candidates?: { id: string; task: string; question: string; protocol: string; mode: string; state: string; review?: string }[];
}
const say = (zh: string, en: string) => language() === "zh-CN" ? zh : en;
const modeLabel = (mode?: string) => mode && Object.hasOwn(modes, mode) ? modes[mode as keyof typeof modes][language() === "zh-CN" ? 0 : 1] : mode || "—";
const section = (title: string, ...rows: string[]): Section => ({ title, rows: rows.filter(Boolean).map(text => ({ text, raw: true })) });
function evidenceRows(evidence: unknown[]) {
	return evidence.slice(0, 12).map(item => typeof item === "string" ? item : JSON.stringify(item));
}

export function behaviorBrowser(source?: Source<BehaviorView>): PanelBrowser {
	const view = source?.state === "ready" ? source.value : undefined;
	const sections: Section[] = [];
	const rows: PanelItem[] = [];
	if (view) {
		const { state, effective, scope } = view;
		const rule = effective.rule;
		sections.push(section(say("科研行为治理", "Research Governance"), `${modeLabel(effective.mode)} · ${state.setting} @${state.configuredRevision ?? state.revision}`,
			[state.reason, effective.reason, effective.source].filter(Boolean).join(" · "),
			[scope.project, scope.question, scope.focus, effective.stage && `${effective.stage.id}@${effective.stage.version}`].filter(Boolean).join(" · "),
			rule ? `RPG ${rule.id}@${rule.version} · ${rule.scope}` : "",
			view.progress && Object.entries(view.progress.counts).map(([key, n]) => `${key} ${n}`).join(" · ") || ""));
		const interventions = new Map<string, Intervention>();
		if (view.candidate) interventions.set(view.candidate.id, view.candidate);
		for (const item of view.interventions ?? []) if (!interventions.has(item.id)) interventions.set(item.id, item);
		for (const item of interventions.values()) {
			rows.push({ id: `intervention:${item.id}`, label: item.title, subtitle: `${item.state} · ${item.reason}`, tone: item.state === "suggested" ? "accent" : "dim",
				detail: [section(item.title, item.state, item.reason, item.action, item.response ?? "",
					...evidenceRows(item.evidence ?? []), ...(item.rebuttalEvidence ?? []).map(([id, version]) => `${id}@${version}`))] });
		}
		for (const [index, item] of (view.detectors ?? []).entries()) {
			rows.push({ id: `detector:${index}:${item.kind}`, label: item.kind, subtitle: `${item.state} · ${item.reason}`, tone: item.state === "observed" ? "warning" : "dim",
				detail: [section(item.kind, item.state, item.reason, ...evidenceRows(item.evidence ?? []))] });
		}
		if (view.candidates?.length) {
			const parent = "governance:candidates";
			rows.push({ id: parent, label: say("候选与学习验证", "Candidates and learning checks"),
				detail: [section(say("研究进展", "Research progress"), ...evidenceRows(view.progress?.outcomes ?? []))] });
			for (const candidate of view.candidates) rows.push({ id: `${parent}:${candidate.id}`, parent, label: candidate.id, task: candidate.task,
				subtitle: [candidate.mode, candidate.state, candidate.review].filter(Boolean).join(" · "),
				detail: [section(candidate.id, candidate.question, candidate.task, candidate.protocol, candidate.review ?? "")] });
		}
		if (view.network) rows.push({ id: "governance:network", label: say("跨项目研究重合", "Cross-project overlap"),
			detail: [section(say("已授权的方向与证据", "Authorized directions and evidence"), view.network.state,
				...view.network.relations.flatMap(relation => [`${relation.project} · ${relation.state}`, relation.reason, ...evidenceRows(relation.evidence)]))] });
		if (view.history?.length) rows.push({ id: "governance:history", label: say("治理变更与干预记录", "Policy and intervention history"),
			detail: [section(say("已提交事件", "Committed events"), ...evidenceRows(view.history))] });
	}
	return { sections, rows, stacked: true, hint: say("治理证据 · Enter 详情 · z 管理", "Governance evidence · Enter details · z manage"),
		empty: source?.state === "unavailable" ? say("当前治理状态不可核实。", "Governance status unavailable.")
			: say("当前范围没有可展示的治理记录。", "No governance evidence in the current scope.") };
}

export async function editBehavior(ctx: ExtensionContext, signal: AbortSignal, selection?: string) {
	const project = projectDriver();
	const session = ctx.sessionManager.getSessionId();
	const live = async () => !signal.aborted && ctx.sessionManager.getSessionId() === session && !!project && await inProject(project, ctx);
	if (!project || !await live()) return ctx.ui.notify(say("请从项目主会话管理治理。", "Open a bound main project session to manage governance."), "warning");
	const options = { signal };
	try {
		const view = await projectBehavior<BehaviorView>(project, "view", { session }, signal);
		if (!await live()) return;
		const actions = [
			{ op: "auto", label: say("启用自动建议", "Enable evidence-based recommendations") },
			{ op: "override", label: say("指定当前模式", "Set research mode") },
			{ op: "pause", label: say("暂停治理", "Pause governance") },
		];
		const pin = selection?.startsWith("intervention:") ? selection.slice("intervention:".length) : view.candidate?.id;
		if (pin) actions.push({ op: "accept", label: say("采纳所选干预", "Accept selected intervention") },
			{ op: "reject", label: say("反驳所选干预", "Reject selected intervention") }, { op: "dismiss", label: say("撤销所选干预", "Dismiss selected intervention") });
		const choice = await ctx.ui.select(say("管理科研治理", "Manage Research Governance"), actions.map(item => item.label), options);
		const operation = actions.find(item => item.label === choice)?.op;
		if (operation === undefined) return;
		const data: Record<string, string | number> = { expected: view.state.revision };
		if (view.scope.session) data.session = view.scope.session;
		if (view.scope.question) data.question = view.scope.question;
		if (view.scope.focus) data.focus = view.scope.focus;
		if (operation === "override") {
			const choices = Object.keys(modes);
			const choice = await ctx.ui.select(say("科研模式", "Research mode"), choices.map(modeLabel), options);
			const mode = choices.find(key => modeLabel(key) === choice);
			if (!mode) return;
			data.mode = mode;
		}
		if (["accept", "reject", "dismiss"].includes(operation) && pin) data.id = pin;
		const reason = (await ctx.ui.input(say("依据或理由", "Evidence or rationale"), undefined, options))?.trim();
		if (!reason || !await live()) return;
		await projectBehavior(project, operation, { ...data, reason }, signal);
		ctx.ui.notify(say("治理状态已更新。", "Governance state updated."), "info");
	} catch (error) {
		if (!signal.aborted) ctx.ui.notify(error instanceof Error ? error.message : say("治理操作失败。", "Governance update failed."), "warning");
	}
}
