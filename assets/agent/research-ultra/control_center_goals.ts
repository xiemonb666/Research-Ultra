import type { ExtensionContext } from "@oh-my-pi/pi-coding-agent";
import { randomUUID } from "node:crypto";
import type { Source } from "./control_center_data";
import { language } from "./control_center_i18n";
import type { PanelBrowser, PanelItem } from "./control_center_panels";
import type { Section } from "./control_center_view";
import { inProject, projectDriver, projectGoal } from "./research_project_client";

const modes = [
	["exploration", "探索", "Exploration"],
	["investigation", "机制研究", "Investigation"],
	["confirmation", "科学确证", "Confirmation"],
] as const;
type Mode = typeof modes[number][0];

const experimentStates = {
	awaiting_scientific_review: { priority: 0, label: ["待科学验收", "Awaiting scientific review"], next: ["登记独立科学评审", "Record an independent scientific review"] },
	queued: { priority: 1, label: ["已排队", "Queued"], next: ["启动已登记任务", "Start the registered task"] },
	awaiting_approval: { priority: 2, label: ["待批准", "Awaiting approval"], next: ["批准任务", "Approve the task"] },
	blocked: { priority: 3, label: ["受阻", "Blocked"], next: ["打开任务并解除阻碍", "Open the task and resolve the blocker"] },
	running: { priority: 4, label: ["运行中", "Running"], next: ["查看任务运行进度", "Monitor the task"] },
	failed: { priority: 5, label: ["失败", "Failed"], next: ["检查失败原因后再登记实验", "Inspect the failure before registering another experiment"] },
	scored: { priority: 6, label: ["已计分", "Scored"], next: ["查阅已核实的开发证据", "Inspect the verified development evidence"] },
} as const;

interface Score {
	correct: number;
	total: number;
	accuracy: string;
	candidate: string;
	experiment: string;
	task: string;
	acceptance: string;
	artifact: string;
	sha256: string;
}
interface Experiment {
	id: string;
	mode: Mode;
	task: string;
	revision: number;
	status: keyof typeof experimentStates;
	blocker: string | null;
	score?: Score;
}
interface Candidate {
	id: string;
	title: string;
	owner?: string | null;
	nextAction?: string | null;
	baseline?: boolean;
	latest?: Score | null;
	best?: Score | null;
	funnel: { registered: number; queued: number; running: number; succeeded: number; awaitingReview: number; accepted: number; scored: number; blocked: number; failed: number };
	blockers: readonly (string | { task?: string; reason?: string })[];
	pendingTrain?: { owner?: string | null; nextAction?: string | null } | null;
	experiments: Experiment[];
}
interface Proposal { id: number | string; expected: number; actor: string; changes: Record<string, unknown>; reason?: string; status: string }
interface Note { id?: number; event?: number; text?: string; candidate?: string | null; actor?: string; sources?: readonly (readonly [string, number])[] }
export interface Goal {
	id: string;
	revision: number;
	activeRevision: number;
	title: string;
	target: string;
	protocol: { metric: "accuracy"; cohort: string; artifact?: string };
	owner?: string | null;
	nextAction?: string | null;
	baseline?: Score | null;
	development: { best?: Score | null; latest?: Score | null; distance?: string | null; deltaFromBaseline?: string | null };
	candidates: Candidate[];
	proposals: Proposal[];
	notes: Note[];
	breakthroughs: { score: Score; previous: string; improvement: string }[];
	reveals: (Pick<Score, "correct" | "total" | "accuracy" | "candidate" | "experiment"> & { target: string; revision: number; cohort: string })[];
}
export interface GoalView { goals: Goal[]; cursor?: string }
const say = (zh: string, en: string) => language() === "zh-CN" ? zh : en;
const section = (title: string, rows: string[]): Section => ({ title, rows: rows.filter(Boolean).map(text => ({ text, raw: true })) });
function number(value: string | null | undefined) {
	if (value == null) return undefined;
	const [a, b = "1"] = value.split("/");
	const n = Number(a) / Number(b);
	return Number.isFinite(n) ? n * 100 : undefined;
}
function percentage(value: string | null | undefined, points = false) {
	const n = number(value);
	if (n === undefined) return "—";
	return points ? `${n.toFixed(2)} ${say("个百分点", "pp")}` : `${n.toFixed(2)}%`;
}
const scoreText = (score: Pick<Score, "correct" | "total" | "accuracy" | "candidate"> | null | undefined) => score ? `${percentage(score.accuracy)}  ${score.correct}/${score.total}  ·  ${score.candidate}` : "—";
const scoreDetail = (score: Score) => `${score.experiment} · ${score.task} · ${score.artifact} · ${say("凭据", "proof")} ${score.acceptance.slice(0, 12)}`;
function validationCount(goal: Goal) {
	let count = 0;
	for (const candidate of goal.candidates) {
		const { queued, running, awaitingReview } = candidate.funnel;
		if (candidate.pendingTrain || queued + running + awaitingReview > 0) count++;
	}
	return `${count} / ${goal.candidates.length}`;
}

function runDetails(run: Experiment, blocker = run.blocker) {
	const state = experimentStates[run.status];
	return [`${say("状态", "Status")}: ${say(...state.label)}`,
		blocker ? `${say("阻碍", "Blocker")}: ${blocker}` : "",
		`${say("下一步", "Next")}: ${say(...state.next)}`, `${say("任务", "Task")}: ${run.task}`];
}

function modeCandidateRows(rows: PanelItem[], parent: string, goal: Goal, candidate: Candidate, runs: Experiment[]) {
	const id = `${parent}:candidate:${candidate.id}`;
	let focus = runs[0]!;
	let nBlocked = 0;
	let firstBlocker: Experiment | undefined;
	for (const run of runs) {
		if (experimentStates[run.status].priority < experimentStates[focus.status].priority) focus = run;
		if (run.blocker) {
			firstBlocker ??= run;
			nBlocked++;
		}
	}
	const state = experimentStates[focus.status];
	const counts = say(`实验 ${runs.length} · 受阻 ${nBlocked}`, `Experiments: ${runs.length} · Blocked: ${nBlocked}`);
	const affected = focus.blocker ? focus : firstBlocker;
	const owner = candidate.owner || goal.owner || "—";
	const detail = runDetails(focus, affected ? `${affected.blocker} · ${affected.task}` : null);
	detail.push(counts, `${say("负责人", "Owner")}: ${owner}`);
	if (candidate.nextAction) detail.push(`${say("候选计划", "Candidate plan")}: ${candidate.nextAction}`);
	rows.push({ id, parent, label: candidate.title, task: focus.task, subtitle: `${say(...state.label)} · ${counts}`,
		detail: [section(`${candidate.title} · ${candidate.id}`, detail)],
	});
	for (const run of runs) {
		const state = experimentStates[run.status];
		const detail = runDetails(run);
		detail.push(`${say("冻结目标", "Frozen goal")}: ${goal.id}@${run.revision}`);
		if (run.score) detail.push(`${say("开发集成绩", "Development score")}: ${scoreText(run.score)}`,
			`${say("制品", "Artifact")}: ${run.score.artifact} · SHA-256 ${run.score.sha256}`,
			`${say("验收凭据", "Acceptance proof")}: ${run.score.acceptance}`);
		rows.push({ id: `${id}:experiment:${run.id}`, parent: id, label: run.id, task: run.task,
			subtitle: `${say(...state.label)} · ${run.task}`, detail: [section(run.id, detail)] });
	}
}

function goalModeRows(rows: PanelItem[], root: string, goal: Goal) {
	const groups = new Map<Mode, Map<Candidate, Experiment[]>>();
	const pending: Candidate[] = [];
	for (const candidate of goal.candidates) {
		if (!candidate.experiments.length) pending.push(candidate);
		for (const run of candidate.experiments) {
			let group = groups.get(run.mode);
			if (!group) groups.set(run.mode, group = new Map());
			let runs = group.get(candidate);
			if (!runs) group.set(candidate, runs = []);
			runs.push(run);
		}
	}
	for (const [mode, zh, en] of modes) {
		const id = `${root}:mode:${mode}`;
		const label = say(zh, en);
		const group = groups.get(mode);
		let runCount = 0;
		if (group) for (const runs of group.values()) runCount += runs.length;
		const subtitle = group ? say(`候选 ${group.size} · 实验 ${runCount}`, `Candidates: ${group.size} · Experiments: ${runCount}`)
			: say("此模式无已登记实验", "No registered experiments in this mode");
		rows.push({ id, parent: root, label, subtitle, detail: [section(label, [subtitle])] });
		if (group) for (const [candidate, runs] of group) modeCandidateRows(rows, id, goal, candidate, runs);
	}
	if (!pending.length) return;
	const id = `${root}:pending`;
	const label = say("待登记实验", "Pending registration");
	rows.push({ id, parent: root, label, subtitle: say(`候选 ${pending.length}`, `Candidates: ${pending.length}`), initialOpen: true });
	for (const candidate of pending) {
		const next = candidate.nextAction || say("登记训练实验", "Register a training experiment");
		const owner = candidate.pendingTrain?.owner || candidate.owner || goal.owner || "—";
		rows.push({ id: `${id}:candidate:${candidate.id}`, parent: id, label: candidate.title, subtitle: next,
			detail: [section(`${candidate.title} · ${candidate.id}`, [`${say("状态", "Status")}: ${label}`,
				`${say("负责人", "Owner")}: ${owner}`, `${say("下一步", "Next")}: ${next}`])] });
	}
}

export function goalHeadline(view: Source<GoalView> | undefined) {
	return section(say("科研目标", "Research goal"), view?.state === "ready" && view.value.goals.length ? view.value.goals.slice(0, 3).map(goal =>
		`${goal.title} · ${percentage(goal.development.best?.accuracy)} / ${percentage(goal.target)} · ${say("差距", "gap")} ${percentage(goal.development.distance, true)} · ${say("待验证", "in validation")} ${validationCount(goal)}`)
		: [view?.state === "unavailable" ? say("项目目标暂不可读", "Project goals unavailable") : say("查看或设置项目目标 · b", "View or set a project goal · b")]);
}

export function goalBrowser(view: Source<GoalView> | undefined): PanelBrowser {
	const rows: PanelItem[] = [];
	for (const goal of view?.state === "ready" ? view.value.goals : []) {
		const root = `goal:${goal.id}`;
		const validation = validationCount(goal);
		const { development: progress } = goal;
		const detail = [
			section(`${goal.title} · ${goal.id}@${goal.revision}`, [
				`${say("目标准确率", "Accuracy target")} ${percentage(goal.target)} · ${say("距目标", "Gap")} ${percentage(progress.distance, true)}`,
				`${say("开发集最佳", "Best development")} ${scoreText(progress.best)} · ${say("相对基线", "vs baseline")} ${percentage(progress.deltaFromBaseline, true)}`,
				`${say("开发集最新", "Latest development")} ${scoreText(progress.latest)}`,
				`${say("基线", "Baseline")} ${scoreText(goal.baseline)}`,
				`${say("待验证", "In validation")} ${validation} · ${say("待审修订", "Pending edits")} ${goal.proposals.filter(p => p.status === "pending").length}`,
				`${say("负责人", "Owner")} ${goal.owner || "—"} · ${say("下一步", "Next")} ${goal.nextAction || "—"}`,
				`${say("评估口径", "Evaluation cohort")} ${goal.protocol.cohort}`,
				progress.best ? scoreDetail(progress.best) : "",
			]),
		];
		if (goal.reveals.length) detail.push(section(say("已公布确证", "Released confirmation"), goal.reveals.map(score => {
			const [a, b = "1"] = score.target.split("/");
			const met = BigInt(score.correct) * BigInt(b) >= BigInt(score.total) * BigInt(a!);
			const status = met ? say("已达到目标", "Target met") : say("尚未达标", "Below target");
			return `${scoreText(score)} · ${status} ${percentage(score.target)} · ${score.experiment} · ${goal.id}@${score.revision}`;
		})));
		if (goal.breakthroughs.length) detail.push(section(say("已验收成绩突破", "Accepted score improvements"), goal.breakthroughs.slice(0, 8).map(({ score, previous, improvement }) =>
			`${scoreText(score)} · ${percentage(improvement, true)} (${previous}) · ${scoreDetail(score)}`)));
		if (goal.notes.length) detail.push(section(say("协作记录", "Contributions"), goal.notes.slice(0, 8).map(note =>
			`#${note.event ?? note.id ?? "—"} ${note.actor ?? ""} · ${note.text ?? ""}${note.sources?.length ? ` · ${note.sources.map(([id, version]) => `${id}@${version}`).join(", ")}` : ""}`)));
		rows.push({ id: root, label: goal.title, subtitle: `${percentage(progress.best?.accuracy)} / ${percentage(goal.target)} · ${say("差距", "gap")} ${percentage(progress.distance, true)} · ${say("待验证", "in validation")} ${validation}`, initialOpen: true, detail });
		goalModeRows(rows, root, goal);
	}
	return { sections: [], rows, stacked: true,
		hint: say("科研目标 · Enter 展开 · d 详情 · t 任务 · z 管理", "Research goals · Enter expand · d details · t task · z manage"),
		empty: view?.state === "unavailable" ? say("项目目标读取失败。", "Could not read project goals.")
			: view ? say("当前项目暂无科研目标。", "No research goal in this project.") : say("正在读取科研目标。", "Reading project goals."),
	};
}

export async function editGoal(ctx: ExtensionContext, signal: AbortSignal, selection?: string) {
	const project = projectDriver();
	const session = ctx.sessionManager.getSessionId();
	const live = async () => !signal.aborted && ctx.sessionManager.getSessionId() === session && !!project && await inProject(project, ctx);
	if (!project || !await live()) return ctx.ui.notify(say("请从项目主会话管理目标。", "Open a bound main project session to manage goals."), "warning");
	const options = { signal };
	const input = (zh: string, en: string, placeholder?: string) => ctx.ui.input(say(zh, en), placeholder, options);
	try {
		const { goals } = await projectGoal<GoalView>(project, "view", {}, signal);
		if (!await live()) return;
		const selectedId = selection?.split(":")[1];
		const create = say("新建目标", "Create goal");
		const choices = goals.map(goal => `${goal.id} · ${goal.title}`);
		const selected = goals.findIndex(goal => goal.id === selectedId);
		if (selected > 0) choices.unshift(...choices.splice(selected, 1));
		const choice = await ctx.ui.select(say("管理科研目标", "Manage research goals"), [...choices, create], options);
		if (choice === undefined) return;
		const goal = goals.find(item => `${item.id} · ${item.title}` === choice);
		if (choice === create) {
			const id = (await input("目标 ID", "Goal ID", "architecture-accuracy"))?.trim();
			if (!id) return;
			const title = (await input("目标名称", "Goal title"))?.trim();
			if (!title) return;
			const target = (await input("目标准确率（例如 90%）", "Target accuracy (e.g. 90%)", "90%"))?.trim();
			if (!target) return;
			const cohort = (await input("冻结评估口径的 SHA-256", "Frozen evaluation cohort SHA-256"))?.trim();
			if (!cohort || !await live()) return;
			await projectGoal(project, "create", { id, title, target: parseTarget(target), protocol: { metric: "accuracy", cohort }, key: randomUUID() }, signal);
		} else if (goal) {
			const fields = [say("名称", "Title"), say("目标阈值", "Target"), say("下一步", "Next action"), say("负责人", "Owner")];
			const review = say("审阅待审修订", "Review pending edits");
			const pending = goal.proposals.filter(proposal => proposal.status === "pending" && proposal.expected === goal.revision);
			const field = await ctx.ui.select(`${goal.title} · ${goal.id}@${goal.revision}`, [...fields, ...(pending.length ? [review] : [])], options);
			if (!field) return;
			let patch: Record<string, unknown>;
			if (field === review) {
				const labels = pending.map(p => `#${p.id} · ${p.actor} · ${Object.keys(p.changes).join(", ")}`);
				const choice = await ctx.ui.select(review, labels, options);
				const proposal = choice ? pending[labels.indexOf(choice)] : undefined;
				if (!proposal || !await ctx.ui.confirm(review, JSON.stringify(proposal.changes, null, 2), options)) return;
				patch = { proposal: proposal.id };
			} else {
				const index = fields.indexOf(field);
				const current = [goal.title, percentage(goal.target), goal.nextAction, goal.owner][index];
				const text = (await ctx.ui.input(field, current ?? undefined, options))?.trim();
				if (text === undefined) return;
				patch = { changes: { [["title", "target", "nextAction", "owner"][index]!]: index === 1 ? parseTarget(text) : text || null } };
			}
			if (!await live()) return;
			await projectGoal(project, "patch", { id: goal.id, expected: goal.revision, key: randomUUID(), ...patch }, signal);
		} else return;
		ctx.ui.notify(say("科研目标已保存。", "Research goal saved."), "info");
	} catch (error) {
		if (!signal.aborted) ctx.ui.notify(error instanceof Error ? error.message : say("目标更新失败。", "Goal update failed."), "warning");
	}
}

function parseTarget(raw: string) {
	const match = /^(\d{1,3})(?:\.(\d{1,6}))?%$/.exec(raw);
	if (!match) return raw;
	const fraction = match[2] ?? "";
	return `${Number(match[1] + fraction)}/${100 * 10 ** fraction.length}`;
}
