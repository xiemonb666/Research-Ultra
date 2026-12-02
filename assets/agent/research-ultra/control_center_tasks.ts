import type { Row, Section } from "./control_center_view";
import { gpuAge, type GpuSample } from "./control_center_gpu";
import { eventText, language, term, tr } from "./control_center_i18n";

type TelemetrySource = "stdout" | "events" | "training" | "none";
export interface Metric { value: number; unit: string; trend: number[]; split?: string; name?: string }
export const taskStages = ["running", "dispatching", "ready", "blocked", "reconcile", "terminal"] as const;
export type TaskStage = typeof taskStages[number];
export interface Admission {
	phase: TaskStage;
	reason: { code: string; message: string; pools?: string[]; task?: string; require?: string; wave?: string } | null;
	observation?: { at: number; gpu_sample?: string | null; gpu_state?: "stale" | "unknown" | "verified" };
}

export interface TaskRow {
	id: string;
	title: string;
	kind: string;
	state: string;
	digest?: string;
	admission?: Admission;
	priority?: number;
	phase?: string | null;
	group?: boolean;
	revision?: number;
	owner?: string | null;
	assignee?: string | null;
	creator?: string | null;
	finisher?: string | null;
	blocked?: string | null;
	review?: string;
	creator_root?: string;
	owner_root?: string;
	assignee_root?: string;
	cancelled?: boolean;
	parent: string | null;
	reason: string | null;
	reference: string | null;
	created: number;
	started: number | null;
	stopped: number | null;
	ready: number | null;
	exit_code: number | null;
	demand: Record<string, number>;
	gpu_request?: { count: number; vram_mib: number; devices: string[]; slots?: number; shared?: boolean; strict?: boolean } | null;
	allocation: { resources: Record<string, number>; gpus: Record<string, { index?: number; slots: number; vram_mib: number }>;
		workstation_job?: string } | null;
	deps: { task: string; require: string; path?: string }[];
	attestations: string[];
	artifacts: { path: string; sha256: string }[];
	logs: string[];
	receipt: string | null;
	checkpoint: string | null;
	usage: { cpu_s?: number; cpu_pct_one_core?: number; peak_commit_mib?: number } | null;
	telemetry_source?: TelemetrySource | null;
	telemetry_sampled_at?: number;
	telemetry: {
		source?: Exclude<TelemetrySource, "none">;
		phase: string | null;
		progress: { done: number; total: number | null; unit: string; eta_s: number | null } | null;
		metrics: Record<string, Metric>;
		alerts: { at: number; level: string; code: string }[];
		phases: { at: number; phase: string }[];
		last_event: number | null;
		last_step?: number | null;
		invalid: number;
		skipped_windows: number;
	} | null;
}

export interface TaskSnapshot {
	schema: number;
	at: number;
	scheduler: { state: string; policy?: string; native_job?: string | null } | null;
	counts: Record<string, number>;
	capacity: { limits: Record<string, number> } | null;
	observation: {
		at?: number;
		gpu_sample?: GpuSample | null;
		critical_path?: { tasks: string[]; estimated_s: number | null; protected: string | null } | null;
	};
	tasks: TaskRow[];
	collaboration?: {
		members: { id: string; native: string; role: string; parent: string | null; depth: number; session?: string; root?: string }[];
		assignments: { task: string; owner: string | null; fence: number; work?: string | null;
			evidence?: readonly (readonly [id: string, version: number])[] }[];
		evidence: { id: string; version: number; category: string; subject: string; acquisition: string; unit: string }[];
		checkpoints: { task: string; revision: number; action: string }[];
	};
	trials?: { id: string; state: string; source: string | null; parent: string | null;
		arms: Record<string, { task: string; state: string; independently_accepted: boolean }> }[];
	blind_pairs?: { id: string; state: string; route: string | null }[];
	discovery?: { id: string; parent: string | null; experiments: number }[];
	knowledge?: { project: string; offered: number };
}

const active = (task: TaskRow) => task.state === "running" || task.state === "external" || task.state === "claimed";
const tone = (task: TaskRow) => task.state === "succeeded" || active(task) && taskStage(task) !== "dispatching" && taskStage(task) !== "reconcile"
	? "success" : task.state === "queued" || task.state === "running" || taskStage(task) === "reconcile" ? "warning" : "error";
const text = (s: string, limit = 160) => s.slice(0, limit).replace(/[\p{Cc}\p{Cf}\p{Cs}]/gu, "");
const time = (s: number) => s < 60 ? `${Math.max(0, s).toFixed(0)}s` : s < 3600 ? `${Math.floor(s / 60)}m ${Math.floor(s % 60)}s` : `${(s / 3600).toFixed(1)}h`;
const amountFormat = Intl.NumberFormat("en", { maximumSignificantDigits: 5 });
const countFormat = Intl.NumberFormat("en");
const amount = (n: number) => amountFormat.format(n);
const count = (n: number) => Number.isSafeInteger(n) ? countFormat.format(n) : amount(n);
const quant = (o: Record<string, number>) => Object.entries(o).map(([name, n]) => `${text(name)} ${amount(n)}`).join(" · ");
const section = (title: string, ...rows: (string | Row)[]): Section => ({ title, rows: rows.map(x => typeof x === "string" ? { text: x } : x) });
const say = (en: string, zh: string) => language() === "zh-CN" ? zh : en;
const STEP_FRESH_S = 15;
const LIVE_MARKS = "◐◓◑◒";
const expired = (at: number, now: number, limit: number) => now - at >= limit || at > now + 2;
export const telemetrySampleStale = (at: number, nowMs: number) => expired(at, nowMs / 1000, 5);

export function taskStage(task: Pick<TaskRow, "state" | "started" | "reason" | "admission">): TaskStage {
	if (task.state === "uncertain" || task.admission?.phase === "reconcile") return "reconcile";
	if (task.state === "running") return task.started == null ? "dispatching" : "running";
	if (task.state !== "queued") return "terminal";
	return task.admission?.phase ?? (task.reason && task.reason !== "ready; start the scheduler" ? "blocked" : "ready");
}

export function stageLabel(stage: TaskStage, state?: string) {
	switch (stage) {
		case "dispatching": return say("dispatching", "派发中");
		case "ready": return say("ready", "就绪");
		case "blocked": return say("blocked", "受阻");
		case "reconcile": return say("needs reconciliation", "待核对");
		case "terminal": return state === undefined ? say("history", "历史") : term(text(state));
		default: return term(stage);
	}
}

export function taskReason(task: Pick<TaskRow, "reason" | "admission" | "cancelled">) {
	const detail = task.admission?.reason;
	const reason = detail?.message ?? task.reason;
	if (!reason || reason === "ready; start the scheduler") return undefined;
	if (task.cancelled) return text(reason);
	if (task.admission?.observation?.gpu_state === "stale") return say("GPU sample expired", "GPU 采样已过期");
	if (detail?.code === "reservation") return say("Resources reserved; waiting for process start", "资源已预约，等待进程启动");
	if (detail?.code === "planning") return say("awaiting first admission check", "等待首次准入检查");
	return eventText(text(reason));
}

export function taskDevice(task: Pick<TaskRow, "allocation" | "gpu_request">) {
	const devices = Object.entries(task.allocation?.gpus ?? {});
	if (devices.length) return devices.map(([uuid, dev]) => `GPU ${dev.index ?? text(uuid)}`).join(", ");
	const request = task.gpu_request;
	return request ? request.count > 1 ? `GPU ×${request.count}` : "GPU" : "CPU";
}

function progress(p: NonNullable<TaskRow["telemetry"]>["progress"], compact: boolean) {
	if (!p) return tr("No declared progress");
	const unit = p.unit === "optimizer steps" ? say(p.unit, "优化器步") : text(p.unit);
	if (p.total === null) return tr`${count(p.done)} ${unit} · total unknown`;
	const fraction = p.done / p.total;
	const percent = p.done === p.total ? 100 : Math.min(99, Math.floor(100 * fraction));
	const filled = Math.max(0, Math.min(12, Math.floor(12 * fraction)));
	const bar = compact ? "" : `${"█".repeat(filled)}${"░".repeat(12 - filled)} `;
	return `${bar}${percent}% ${count(p.done)}/${count(p.total)} ${unit}`;
}

function metricText(name: string, metric: Metric, compact = false) {
	const label = text(metric.split ? `${metric.split}/${metric.name ?? name}` : metric.name ?? name);
	const unit = metric.unit ? ` ${text(metric.unit)}` : "";
	const latest = `${label} ${amount(metric.value)}${unit}`;
	if (!metric.trend.length) return latest;
	const low = Math.min(...metric.trend), high = Math.max(...metric.trend);
	const curve = metric.trend.map(n => low === high ? "▄" : "▁▂▃▄▅▆▇█"[Math.round(7 * (n - low) / (high - low))]).join("");
	return `${latest} ${curve}${compact ? "" : ` · ${say("window min/max", "窗口最小/最大")} ${amount(low)} / ${amount(high)}${unit}`}`;
}

function headlineMetrics(metrics: Record<string, Metric>) {
	const featured = new Map<string, [string, Metric]>();
	const other: [string, Metric][] = [];
	for (const [name, metric] of Object.entries(metrics)) {
		const label = metric.name ?? name;
		const top1 = /(?:^|[ ./_-])(?:top[ _.-]?1(?:[ _.-]?(?:acc|accuracy))?|acc(?:uracy)?[ _.-]?1)$/i.test(label);
		const suffix = /(?:^|[ ./_-])(loss|nll|accuracy|acc)$/i.exec(label)?.[1]?.toLowerCase();
		const key = top1 ? "top1" : suffix === "acc" ? "accuracy" : suffix;
		if (!key) {
			if (other.length < 3) other.push([name, metric]);
			continue;
		}
		const preferred = key === "loss" ? "train" : "validation";
		const prior = featured.get(key);
		if (!prior || prior[1].split !== preferred && metric.split === preferred) featured.set(key, [name, metric]);
	}
	const ordered = [featured.get("loss"), featured.get("top1"), featured.get("nll"), featured.get("accuracy")];
	return ordered.filter((entry): entry is [string, Metric] => entry !== undefined).concat(other).slice(0, 3)
		.map(([name, metric]) => metricText(name, metric, true)).join(" · ");
}

export function progressRows(task: Pick<TaskRow, "state" | "started" | "stopped" | "telemetry" | "telemetry_source" | "usage">,
	now: number, stale: boolean, mode: "detail" | "compact" | "work" | "metrics" = "detail", animate = false): Row[] {
	const disabled = task.telemetry_source === "none";
	const data = disabled ? null : task.telemetry;
	const live = task.state === "running" && task.started != null;
	const clock = now / 1000;
	const lastEvent = data?.last_event;
	const lastStep = data?.last_step;
	const silent = live && lastEvent != null && expired(lastEvent, clock, STEP_FRESH_S);
	const stepExpired = lastStep != null && expired(lastStep, clock, STEP_FRESH_S);
	const stalled = live && stepExpired && data?.progress != null && data.progress.done !== data.progress.total;
	const freshness = stale && live ? say("stale sample", "采样过期") : silent ? say("events stale", "事件过期") :
		stalled ? say("no fresh step", "步数未更新") : undefined;
	const rows: Row[] = [];
	if (mode !== "metrics" && (live || data || task.started != null && task.telemetry_source != null)) {
		const observed = disabled ? say("Telemetry disabled", "遥测已关闭") : lastEvent == null
			? live ? say("Awaiting first telemetry event", "等待首条遥测事件") : say("No telemetry events recorded", "未记录遥测事件")
			: progress(data?.progress ?? null, mode === "compact");
		const leading = mode === "compact" ? headlineMetrics(data?.metrics ?? {}) : data?.phase ? text(data.phase) : undefined;
		const moving = animate && live && task.started != null && !freshness &&
			(!data?.progress || data.progress.total === null || data.progress.done < data.progress.total);
		rows.push({ text: [moving ? LIVE_MARKS[Math.floor(clock) % LIVE_MARKS.length] : undefined, observed, leading, freshness]
			.filter(Boolean).join(" · "), tone: freshness ? "dim" : undefined });
	}
	if (mode === "compact") return rows;
	if (mode !== "metrics") {
		const p = data?.progress;
		if (live && !freshness && lastStep != null && p?.eta_s != null && p.done !== p.total) {
			rows.push({ text: tr`Estimated remaining: ${time(p.eta_s)} (observed pace)` });
		}
		if (lastEvent != null && data) rows.push({ text: tr`Last event ${time((task.stopped ?? clock) - lastEvent)} ago${data.invalid || data.skipped_windows ? tr`  ·  ${data.invalid} invalid / ${data.skipped_windows} skipped windows` : ""}`, tone: silent ? "warning" : "dim" });
		if (task.started != null) {
			const started = new Date(task.started * 1000).toISOString();
			rows.push({ text: say(`Attempt started ${started}`, `本次进程启动于 ${started}`), tone: "dim" });
		}
		if (task.usage?.cpu_s != null) rows.push({ text: tr`Owned tree: ${amount(task.usage.cpu_s)} CPU-s${task.usage.peak_commit_mib != null ? tr`  ·  ${amount(task.usage.peak_commit_mib)} MiB peak committed` : ""}${live && !stale && task.usage.cpu_pct_one_core != null ? tr`  ·  ${task.usage.cpu_pct_one_core}% of one CPU` : ""}` });
	}
	if (mode === "detail" || mode === "metrics") {
		for (const [name, metric] of Object.entries(data?.metrics ?? {})) rows.push({ text: metricText(name, metric), tone: freshness ? "dim" : undefined });
		for (const phase of data?.phases.slice(-4) ?? []) rows.push({ text: tr`Phase: ${text(phase.phase)}`, tone: "dim" });
		for (const alert of data?.alerts ?? []) rows.push({ text: `${term(text(alert.level))}: ${text(alert.code)}`, tone: "warning" });
	}
	return rows;
}

export function taskBadge(view: TaskSnapshot | undefined) {
	if (!view) return tr("Task snapshot unavailable");
	const c = view.counts;
	const running = (c.running ?? 0) + (c.external ?? 0) + (c.claimed ?? 0);
	const other = view.tasks.length - running - (c.queued ?? 0) - (c.succeeded ?? 0);
	const extra = other ? tr` · ${other} other` : "";
	return tr`${running} active · ${c.queued ?? 0} waiting · ${c.succeeded ?? 0} succeeded${extra}`;
}

export function taskSections(view: TaskSnapshot | undefined, selected: string | undefined, now: number, animate = false) {
	if (!view) return [section(tr("Project tasks"), tr("No readable task ledger yet. Register a plan with research_ultra.py tasks submit."))];
	const selectedIndex = Math.max(0, view.tasks.findIndex(task => task.id === selected));
	const tasks = view.tasks.slice(Math.max(0, selectedIndex - 1), Math.max(0, selectedIndex - 1) + 6);
	const task = view.tasks[selectedIndex];
	const assignment = view.collaboration?.assignments.find(item => item.task === task?.id);
	const stale = Math.max(0, now / 1000 - view.at);
	const running = view.scheduler?.state === "running";
	const obs = view.observation;
	const chain = obs.critical_path;
	const schedulerState = view.scheduler?.state ?? "not started";
	const queue = section(tr("Project queue"), taskBadge(view), ...tasks.map(row => {
		const cause = taskReason(row);
		return { text: `${row === task ? "▸ " : "  "}${text(row.id)}  [${stageLabel(taskStage(row), row.state)}]${row.admission ? ` · ${taskDevice(row)}` : ""}${cause ? ` · ${cause}` : row.telemetry?.phase ? ` · ${text(row.telemetry.phase)}` : ""}`,
			tone: tone(row) };
	}), ...(view.tasks.length > 1 ? [tr`${selectedIndex + 1}/${view.tasks.length}  ·  7/8 select task`] : []));
	const schedule = section(tr("Scheduling / reservations"),
		tr`${schedulerState === "fenced" ? tr("fenced") : term(text(schedulerState))}  ·  ${term(text(view.scheduler?.policy ?? "—"))}  ·  snapshot ${time(stale)} old`,
		...(view.scheduler?.native_job ? [tr`Native wake owner job: ${text(view.scheduler.native_job)}`] : []),
		...(running && stale > 4 ? [{ text: tr("Last recorded state only; supervisor liveness unverified."), tone: "warning" as const }] : []),
		...(view.capacity ? [tr`Budget: ${quant(view.capacity.limits)}`] : []),
		...(chain ? [tr`Candidate critical path: ${chain.tasks.slice(0, 10).map(x => text(x)).join(" → ")}${chain.tasks.length > 10 ? " → …" : ""}`,
			tr`Duration: ${chain.estimated_s === null ? tr("not estimated") : tr`${time(chain.estimated_s)} estimated`}${chain.protected ? tr`  ·  preserving resources for ${text(chain.protected)}` : ""}`] : []),
		...(obs.gpu_sample ? [tr`Scheduler GPU sample #${obs.gpu_sample.id}${gpuAge(obs.gpu_sample, now).stale ? tr(" · stale") : ""}`] : []));
	if (!task) return [queue, schedule];
	const reading = task.telemetry_source === "none" ? null : task.telemetry;
	const sampledAt = task.telemetry_sampled_at ?? view.at;
	const sampleStale = taskStage(task) === "reconcile" || telemetrySampleStale(sampledAt, now);
	const liveAt = task.state === "running" && !sampleStale ? now / 1000 : sampledAt;
	const since = task.started === null ? null : (task.stopped ?? liveAt) - task.started;
	const waited = task.ready === null ? null : task.started !== null ? task.started - task.ready : view.at - task.ready;
	const cause = taskReason(task);
	const body = section(`${text(task.title)}  ·  ${term(text(task.kind))}`,
		{ text: `${text(task.id)}  [${stageLabel(taskStage(task), task.state)}]${since !== null ? tr`  ·  elapsed ${time(since)}` : ""}${waited !== null ? tr`  ·  ready wait ${time(waited)}` : ""}`, tone: tone(task) },
		...(cause ? [{ text: cause, tone: "warning" as const }] : []),
		...(task.parent ? [tr`Parent: ${text(task.parent)}`] : []), ...(task.reference ? [tr`Native handoff: ${text(task.reference)}`] : []),
		...(assignment?.owner ? [tr`Research claim ${assignment.fence} · ${text(assignment.owner)}`] : []),
		...(assignment?.work ? [tr`Work: ${text(assignment.work, assignment.work.length)}`] : []),
		tr`Request: ${quant(task.demand) || tr("no local reservation")}`,
		...(task.allocation ? Object.entries(task.allocation.gpus).map(([uuid, g]) => tr`GPU ${g.index ?? text(uuid)}: ${g.vram_mib} MiB reserved, ${g.slots} compute slot(s)`) : []),
		...progressRows(task, now, sampleStale, "work", animate));
	const gates = section(tr("Dependency graph / evidence"),
		...task.deps.slice(0, 20).map(dep => `${text(task.id)} ← ${text(dep.task)} [${term(text(dep.require))}]${dep.path ? `  ${text(dep.path)}` : ""}`),
		...(task.deps.length > 20 ? [tr`${task.deps.length - 20} more edges · tasks inspect ${text(task.id)}`] : []),
		...(!task.deps.length ? [tr("No prerequisites.")] : []),
		...(assignment?.evidence?.map(([id, version]) => tr`Required evidence: ${text(id)}@${version}`) ?? []),
		...(task.receipt ? [tr`Run receipt: ${term(text(task.receipt))}`] : []),
		...(task.state === "succeeded" ? [tr`Attestations recorded: ${task.attestations.map(x => term(text(x))).join(", ") || tr("none (process success is not acceptance)")}`] : []),
		...(task.checkpoint ? [tr`Checkpoint: ${text(task.checkpoint)}`] : []),
		...task.artifacts.slice(0, 8).map(item => tr`Artifact ${text(item.path)}  ·  ${text(item.sha256, 12)}…`),
		...(task.exit_code != null ? [tr`Process exit: ${task.exit_code}`] : []),
		...(task.logs.length ? [tr`Local logs: tasks log ${text(task.id)} [${task.logs.join(" | ")}]`] : []));
	const metrics = Object.entries(reading?.metrics ?? {});
	const metricRows = progressRows(task, now, sampleStale, "metrics");
	return [queue, body, schedule, gates, ...(metricRows.length ? [section(tr("Task metrics / recent events"), ...metricRows,
		...view.tasks.filter(other => other !== task && active(other) && other.telemetry_source !== "none" && other.telemetry).slice(0, 4).flatMap(other =>
			Object.entries(other.telemetry!.metrics).filter(([name, metric]) => metrics.some(([ownName, own]) =>
				(own.name ?? ownName) === (metric.name ?? name) && own.split === metric.split && own.unit === metric.unit)).slice(0, 2)
				.map(([name, metric]) => `${text(other.id)} · ${metricText(name, metric)}`)))] : [])];
}

export function collaborationSections(view: TaskSnapshot | undefined, page: string): Section[] {
	const project = view?.collaboration;
	if (!project) return [];
	if (page === "Team") return [section(tr("Project participants and claims"), ...project.members.slice(0, 16).map(member => {
		const work = project.assignments.find(item => item.owner === member.id);
		return tr`${text(member.native)} · ${term(text(member.role))} · depth ${member.depth} · ${text(member.id)}${member.parent ? ` ← ${text(member.parent)}` : ""}` +
			(work ? ` · ${text(work.task)} [${work.fence}]` : "");
	})), ...(view.blind_pairs?.length ? [section(tr("Independent review pairs"), ...view.blind_pairs.map(pair =>
		`${text(pair.id)} · ${term(text(pair.state))}${pair.route ? tr` · route ${text(pair.route)}` : ""}`))] : [])];
	if (page === "Project" && view.discovery?.length) return [section(tr("Scientific questions"), ...view.discovery.map(question =>
		tr`${text(question.id)} · ${question.experiments} preregistered experiments${question.parent ? tr` · revised from ${text(question.parent)}` : ""}`))];
	if (page === "Memory") return [section(tr("Current project evidence"), ...project.evidence.map(item =>
		`${text(item.id)}@${item.version} · ${term(text(item.category))} · ${text(item.subject)} · ${text(item.acquisition)} [${text(item.unit)}]`)),
		...(view?.knowledge ? [section(tr("RU-SKB · released knowledge"),
			tr`${text(view.knowledge.project)} · ${view.knowledge.offered} items offered at project snapshot`,
			tr("Use knowledge_search and knowledge_open to verify current sources."))] : [])];
	if (page === "Context") return [section(tr("Versioned work checkpoints"), ...project.checkpoints.map(item =>
		tr`${text(item.task)}#${item.revision} · ${term(text(item.action))} · recorded decision`))];
	if (page === "Harness") return (view.trials ?? []).slice(0, 6).map(trial => section(tr`Development episode ${text(trial.id)}`,
		language() === "en" ? text(trial.state.replaceAll("_", " ")) : term(text(trial.state)),
		...(trial.parent ? [tr`Previous round ${text(trial.parent)}`] : []),
		...(trial.source ? [tr`Prior experience ${text(trial.source)} offered`] : []),
		...Object.entries(trial.arms).map(([lane, arm]) => `${term(text(lane))} · ${text(arm.task)} · ${term(text(arm.state))}` +
			(arm.independently_accepted ? tr(" · acceptance mark recorded") : ""))));
	return [];
}
