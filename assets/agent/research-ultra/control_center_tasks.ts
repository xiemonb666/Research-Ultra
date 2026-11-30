import type { Row, Section } from "./control_center_view";
import { gpuAge, type GpuSample } from "./control_center_gpu";
import { eventText, language, term, tr } from "./control_center_i18n";

export interface Metric { value: number; unit: string; trend: number[] }
export interface TaskRow {
	id: string;
	title: string;
	kind: string;
	state: string;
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
	allocation: { resources: Record<string, number>; gpus: Record<string, { index?: number; slots: number; vram_mib: number }> } | null;
	deps: { task: string; require: string; path?: string }[];
	attestations: string[];
	artifacts: { path: string; sha256: string }[];
	logs: string[];
	receipt: string | null;
	checkpoint: string | null;
	usage: { cpu_s?: number; cpu_pct_one_core?: number; peak_commit_mib?: number } | null;
	telemetry: {
		phase: string | null;
		progress: { done: number; total: number | null; unit: string; eta_s: number | null } | null;
		metrics: Record<string, Metric>;
		alerts: { at: number; level: string; code: string }[];
		phases: { at: number; phase: string }[];
		last_event: number | null;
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
const tone = (task: TaskRow) => active(task) || task.state === "succeeded" ? "success" : task.state === "queued" ? "warning" : "error";
const text = (s: string, limit = 160) => s.slice(0, limit).replace(/[\p{Cc}\p{Cf}\p{Cs}]/gu, "");
const time = (s: number) => s < 60 ? `${Math.max(0, s).toFixed(0)}s` : s < 3600 ? `${Math.floor(s / 60)}m ${Math.floor(s % 60)}s` : `${(s / 3600).toFixed(1)}h`;
const amount = (n: number) => Intl.NumberFormat("en", { maximumSignificantDigits: 5 }).format(n);
const quant = (o: Record<string, number>) => Object.entries(o).map(([name, n]) => `${text(name)} ${amount(n)}`).join(" · ");
const section = (title: string, ...rows: (string | Row)[]): Section => ({ title, rows: rows.map(x => typeof x === "string" ? { text: x } : x) });

function progress(task: Pick<TaskRow, "telemetry">) {
	const p = task.telemetry?.progress;
	if (!p) return tr("No declared progress");
	if (p.total === null) return tr`${amount(p.done)} ${text(p.unit)} · total unknown`;
	const fractional = p.done / p.total;
	const elapsed = Math.max(0, Math.min(12, Math.floor(12 * fractional)));
	return `${"█".repeat(elapsed)}${"░".repeat(12 - elapsed)} ${(100 * fractional).toFixed(0)}%  ${amount(p.done)}/${amount(p.total)} ${text(p.unit)}`;
}

function trend(values: number[]) {
	const low = Math.min(...values), high = Math.max(...values);
	return values.map(n => low === high ? "▄" : "▁▂▃▄▅▆▇█"[Math.round(7 * (n - low) / (high - low))]).join("");
}

export function progressRows(task: Pick<TaskRow, "state" | "telemetry" | "usage">, now: number, stale: boolean, compact = false): Row[] {
	const data = task.telemetry;
	const live = task.state === "running";
	const silent = live && data?.last_event != null && now / 1000 - data.last_event >= 15;
	const rows: Row[] = [];
	if (data || live) rows.push({ text: `${data?.phase ? `${text(data.phase)} · ` : ""}${progress(task)}`, tone: stale || silent ? "dim" : undefined });
	if (compact) return rows;
	if (live && !stale && !silent && data?.progress?.eta_s != null) rows.push({ text: tr`Estimated remaining: ${time(data.progress.eta_s)} (observed pace)` });
	if (data?.last_event != null) rows.push({ text: tr`Last event ${time(now / 1000 - data.last_event)} ago${data.invalid || data.skipped_windows ? tr`  ·  ${data.invalid} invalid / ${data.skipped_windows} skipped windows` : ""}`, tone: silent ? "warning" : "dim" });
	if (task.usage?.cpu_s != null) rows.push({ text: tr`Owned tree: ${amount(task.usage.cpu_s)} CPU-s${task.usage.peak_commit_mib != null ? tr`  ·  ${amount(task.usage.peak_commit_mib)} MiB peak committed` : ""}${live && !stale && task.usage.cpu_pct_one_core != null ? tr`  ·  ${task.usage.cpu_pct_one_core}% of one CPU` : ""}` });
	for (const [name, metric] of Object.entries(data?.metrics ?? {})) rows.push({ text: `${text(name)}  ${amount(metric.value)} ${text(metric.unit)}  ${trend(metric.trend)}`, tone: stale || silent ? "dim" : undefined });
	for (const alert of data?.alerts ?? []) rows.push({ text: `${term(text(alert.level))}: ${text(alert.code)}`, tone: "warning" });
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

export function taskSections(view: TaskSnapshot | undefined, selected: string | undefined, now: number) {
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
	const queue = section(tr("Project queue"), taskBadge(view), ...tasks.map(row => ({
		text: `${row === task ? "▸ " : "  "}${text(row.id)}  [${term(text(row.state))}]${row.telemetry?.phase ? `  ${text(row.telemetry.phase)}` : ""}${row.reason ? `  ·  ${row.cancelled ? text(row.reason) : eventText(text(row.reason))}` : ""}`,
		tone: tone(row),
	})), ...(view.tasks.length > 1 ? [tr`${selectedIndex + 1}/${view.tasks.length}  ·  7/8 select task`] : []));
	const schedule = section(tr("Scheduling / reservations"),
		tr`${schedulerState === "fenced" ? tr("fenced") : term(text(schedulerState))}  ·  ${term(text(view.scheduler?.policy ?? "—"))}  ·  snapshot ${time(stale)} old`,
		...(view.scheduler?.native_job ? [tr`Native wake owner job: ${text(view.scheduler.native_job)}`] : []),
		...(running && stale > 4 ? [{ text: tr("Last recorded state only; supervisor liveness unverified."), tone: "warning" as const }] : []),
		...(view.capacity ? [tr`Budget: ${quant(view.capacity.limits)}`] : []),
		...(chain ? [tr`Candidate critical path: ${chain.tasks.slice(0, 10).map(x => text(x)).join(" → ")}${chain.tasks.length > 10 ? " → …" : ""}`,
			tr`Duration: ${chain.estimated_s === null ? tr("not estimated") : tr`${time(chain.estimated_s)} estimated`}${chain.protected ? tr`  ·  preserving resources for ${text(chain.protected)}` : ""}`] : []),
		...(obs.gpu_sample ? [tr`Scheduler GPU sample #${obs.gpu_sample.id}${gpuAge(obs.gpu_sample, now).stale ? tr(" · stale") : ""}`] : []));
	if (!task) return [queue, schedule];
	const reading = task.telemetry;
	const since = task.started === null ? null : (task.stopped ?? view.at) - task.started;
	const waited = task.ready === null ? null : task.started !== null ? task.started - task.ready : view.at - task.ready;
	const body = section(`${text(task.title)}  ·  ${term(text(task.kind))}`,
		{ text: `${text(task.id)}  [${term(text(task.state))}]${since !== null ? tr`  ·  elapsed ${time(since)}` : ""}${waited !== null ? tr`  ·  ready wait ${time(waited)}` : ""}`, tone: tone(task) },
		...(task.parent ? [tr`Parent: ${text(task.parent)}`] : []), ...(task.reference ? [tr`Native handoff: ${text(task.reference)}`] : []),
		...(assignment?.owner ? [tr`Research claim ${assignment.fence} · ${text(assignment.owner)}`] : []),
		...(assignment?.work ? [tr`Work: ${text(assignment.work, assignment.work.length)}`] : []),
		tr`Request: ${quant(task.demand) || tr("no local reservation")}`,
		...(task.allocation ? Object.entries(task.allocation.gpus).map(([uuid, g]) => tr`GPU ${g.index ?? text(uuid)}: ${g.vram_mib} MiB reserved, ${g.slots} compute slot(s)`) : []),
		...(reading || active(task) ? [`${reading?.phase ? `${text(reading.phase)}  ·  ` : ""}${progress(task)}`] : []),
		...(active(task) && stale < 4 && reading?.progress?.eta_s != null ? [tr`Estimated remaining: ${time(reading.progress.eta_s)} (observed pace)`] : []),
		...(reading?.last_event != null ? [tr`Last event ${time(now / 1000 - reading.last_event)} ago${reading.invalid || reading.skipped_windows ? tr`  ·  ${reading.invalid} invalid / ${reading.skipped_windows} skipped windows` : ""}`] : []),
		...(task.usage?.cpu_s != null ? [tr`Owned tree: ${amount(task.usage.cpu_s)} CPU-s${task.usage.peak_commit_mib != null ? tr`  ·  ${amount(task.usage.peak_commit_mib)} MiB peak committed` : ""}${task.usage.cpu_pct_one_core != null && stale < 4 ? tr`  ·  ${task.usage.cpu_pct_one_core}% of one CPU` : ""}`] : []));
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
	return [queue, body, schedule, gates, ...(metrics.length || reading?.alerts.length || reading?.phases.length ? [section(tr("Task metrics / recent events"),
		...metrics.map(([name, m]) => `${text(name)}  ${amount(m.value)} ${text(m.unit)}  ${trend(m.trend)}`),
		...view.tasks.filter(other => other !== task && active(other) && other.telemetry).slice(0, 4).flatMap(other =>
			Object.entries(other.telemetry!.metrics).filter(([name]) => Object.hasOwn(reading?.metrics ?? {}, name)).slice(0, 2)
				.map(([name, m]) => `${text(other.id)} · ${text(name)}  ${amount(m.value)} ${text(m.unit)}  ${trend(m.trend)}`)),
		...(reading?.phases.slice(-4).map(p => tr`Phase: ${text(p.phase)}`) ?? []),
		...(reading?.alerts.map(a => ({ text: `${term(text(a.level))}: ${text(a.code)}`, tone: "warning" as const })) ?? []))] : [])];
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
