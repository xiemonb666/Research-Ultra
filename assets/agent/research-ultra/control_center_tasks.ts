import type { Row, Section } from "./control_center_view";
import { gpuAge, type GpuSample } from "./control_center_gpu";

export interface Metric { value: number; unit: string; trend: number[] }
export interface TaskRow {
	id: string;
	title: string;
	kind: string;
	state: string;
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
}

const active = (task: TaskRow) => task.state === "running" || task.state === "external";
const tone = (task: TaskRow) => active(task) || task.state === "succeeded" ? "success" : task.state === "queued" ? "warning" : "error";
const text = (s: string, limit = 160) => s.slice(0, limit).replace(/[\p{Cc}\p{Cf}\p{Cs}]/gu, "");
const time = (s: number) => s < 60 ? `${Math.max(0, s).toFixed(0)}s` : s < 3600 ? `${Math.floor(s / 60)}m ${Math.floor(s % 60)}s` : `${(s / 3600).toFixed(1)}h`;
const amount = (n: number) => Intl.NumberFormat("en", { maximumSignificantDigits: 5 }).format(n);
const quant = (o: Record<string, number>) => Object.entries(o).map(([name, n]) => `${text(name)} ${amount(n)}`).join(" · ");
const section = (title: string, ...rows: (string | Row)[]): Section => ({ title, rows: rows.map(x => typeof x === "string" ? { text: x } : x) });

function progress(task: TaskRow) {
	const p = task.telemetry?.progress;
	if (!p) return "No declared progress";
	if (p.total === null) return `${amount(p.done)} ${text(p.unit)} · total unknown`;
	const fractional = p.done / p.total;
	const elapsed = Math.max(0, Math.min(12, Math.floor(12 * fractional)));
	return `${"█".repeat(elapsed)}${"░".repeat(12 - elapsed)} ${(100 * fractional).toFixed(0)}%  ${amount(p.done)}/${amount(p.total)} ${text(p.unit)}`;
}

function trend(values: number[]) {
	const low = Math.min(...values), high = Math.max(...values);
	return values.map(n => low === high ? "▄" : "▁▂▃▄▅▆▇█"[Math.round(7 * (n - low) / (high - low))]).join("");
}

export function taskBadge(view: TaskSnapshot | undefined) {
	if (!view) return "No project tasks yet";
	const c = view.counts;
	const running = (c.running ?? 0) + (c.external ?? 0);
	const other = view.tasks.length - running - (c.queued ?? 0) - (c.succeeded ?? 0);
	return `${running} active · ${c.queued ?? 0} waiting · ${c.succeeded ?? 0} succeeded${other ? ` · ${other} other` : ""}`;
}

export function taskSections(view: TaskSnapshot | undefined, selected: string | undefined, now: number) {
	if (!view) return [section("Project tasks", "No readable task ledger yet. Register a plan with research_ultra.py tasks submit.")];
	const selectedIndex = Math.max(0, view.tasks.findIndex(task => task.id === selected));
	const tasks = view.tasks.slice(Math.max(0, selectedIndex - 1), Math.max(0, selectedIndex - 1) + 6);
	const task = view.tasks[selectedIndex];
	const stale = Math.max(0, now / 1000 - view.at);
	const running = view.scheduler?.state === "running";
	const obs = view.observation;
	const chain = obs.critical_path;
	const queue = section(`Project queue  ·  ${taskBadge(view)}`, ...tasks.map(row => ({
		text: `${row === task ? "▸ " : "  "}${text(row.id)}  [${text(row.state)}]${row.telemetry?.phase ? `  ${text(row.telemetry.phase)}` : ""}${row.reason ? `  ·  ${text(row.reason)}` : ""}`,
		tone: tone(row),
	})), ...(view.tasks.length > 1 ? [`${selectedIndex + 1}/${view.tasks.length}  ·  Alt+7/8 select task`] : []));
	const schedule = section("Scheduling / reservations",
		`${text(view.scheduler?.state ?? "not started")}  ·  ${text(view.scheduler?.policy ?? "—")}  ·  snapshot ${time(stale)} old`,
		...(view.scheduler?.native_job ? [`Native wake owner job: ${text(view.scheduler.native_job)}`] : []),
		...(running && stale > 4 ? [{ text: "Last recorded state only; supervisor liveness unverified.", tone: "warning" as const }] : []),
		...(view.capacity ? [`Budget: ${quant(view.capacity.limits)}`] : []),
		...(chain ? [`Candidate critical path: ${chain.tasks.slice(0, 10).map(x => text(x)).join(" → ")}${chain.tasks.length > 10 ? " → …" : ""}`,
			`Duration: ${chain.estimated_s === null ? "not estimated" : `${time(chain.estimated_s)} estimated`}${chain.protected ? `  ·  preserving resources for ${text(chain.protected)}` : ""}`] : []),
		...(obs.gpu_sample ? [`Scheduler GPU sample #${obs.gpu_sample.id}${gpuAge(obs.gpu_sample, now).stale ? " · stale" : ""}`] : []));
	if (!task) return [queue, schedule];
	const reading = task.telemetry;
	const since = task.started === null ? null : (task.stopped ?? view.at) - task.started;
	const waited = task.ready === null ? null : task.started !== null ? task.started - task.ready : view.at - task.ready;
	const body = section(`${text(task.title)}  ·  ${text(task.kind)}`,
		{ text: `${text(task.id)}  [${text(task.state)}]${since !== null ? `  ·  elapsed ${time(since)}` : ""}${waited !== null ? `  ·  ready wait ${time(waited)}` : ""}`, tone: tone(task) },
		...(task.parent ? [`Parent: ${text(task.parent)}`] : []), ...(task.reference ? [`Native handoff: ${text(task.reference)}`] : []),
		`Request: ${quant(task.demand) || "no local reservation"}`,
		...(task.allocation ? Object.entries(task.allocation.gpus).map(([uuid, g]) => `GPU ${g.index ?? text(uuid)}: ${g.vram_mib} MiB reserved, ${g.slots} compute slot(s)`) : []),
		...(reading || active(task) ? [`${reading?.phase ? `${text(reading.phase)}  ·  ` : ""}${progress(task)}`] : []),
		...(active(task) && stale < 4 && reading?.progress?.eta_s != null ? [`Estimated remaining: ${time(reading.progress.eta_s)} (observed pace)`] : []),
		...(reading?.last_event != null ? [`Last event ${time(now / 1000 - reading.last_event)} ago${reading.invalid || reading.skipped_windows ? `  ·  ${reading.invalid} invalid / ${reading.skipped_windows} skipped windows` : ""}`] : []),
		...(task.usage?.cpu_s != null ? [`Owned tree: ${amount(task.usage.cpu_s)} CPU-s${task.usage.peak_commit_mib != null ? `  ·  ${amount(task.usage.peak_commit_mib)} MiB peak committed` : ""}${task.usage.cpu_pct_one_core != null && stale < 4 ? `  ·  ${task.usage.cpu_pct_one_core}% of one CPU` : ""}`] : []));
	const gates = section("Dependency graph / evidence",
		...task.deps.slice(0, 20).map(dep => `${text(task.id)} ← ${text(dep.task)} [${text(dep.require)}]${dep.path ? `  ${text(dep.path)}` : ""}`),
		...(task.deps.length > 20 ? [`${task.deps.length - 20} more edges · tasks inspect ${text(task.id)}`] : []),
		...(!task.deps.length ? ["No prerequisites."] : []),
		...(task.receipt ? [`Run receipt: ${text(task.receipt)}`] : []),
		...(task.state === "succeeded" ? [`Attestations recorded: ${task.attestations.map(x => text(x)).join(", ") || "none (process success is not acceptance)"}`] : []),
		...(task.checkpoint ? [`Checkpoint: ${text(task.checkpoint)}`] : []),
		...task.artifacts.slice(0, 8).map(item => `Artifact ${text(item.path)}  ·  ${text(item.sha256, 12)}…`),
		...(task.exit_code != null ? [`Process exit: ${task.exit_code}`] : []),
		...(task.logs.length ? [`Local logs: tasks log ${text(task.id)} [${task.logs.join(" | ")}]`] : []));
	const metrics = Object.entries(reading?.metrics ?? {});
	return [queue, body, schedule, gates, ...(metrics.length || reading?.alerts.length || reading?.phases.length ? [section("Task metrics / recent events",
		...metrics.map(([name, m]) => `${text(name)}  ${amount(m.value)} ${text(m.unit)}  ${trend(m.trend)}`),
		...view.tasks.filter(other => other !== task && active(other) && other.telemetry).slice(0, 4).flatMap(other =>
			Object.entries(other.telemetry!.metrics).filter(([name]) => Object.hasOwn(reading?.metrics ?? {}, name)).slice(0, 2)
				.map(([name, m]) => `${text(other.id)} · ${text(name)}  ${amount(m.value)} ${text(m.unit)}  ${trend(m.trend)}`)),
		...(reading?.phases.slice(-4).map(p => `Phase: ${text(p.phase)}`) ?? []),
		...(reading?.alerts.map(a => ({ text: `${text(a.level)}: ${text(a.code)}`, tone: "warning" as const })) ?? []))] : [])];
}
