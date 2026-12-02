import type { Source } from "./control_center_data";
import { gpuAge, gpuSection, type GpuRead } from "./control_center_gpu";
import { language, term } from "./control_center_i18n";
import type { PanelBrowser, PanelItem } from "./control_center_panels";
import { progressRows, stageLabel, taskDevice, taskReason, taskStage, taskStages, telemetrySampleStale,
	type TaskRow, type TaskSnapshot, type TaskStage } from "./control_center_tasks";
import type { Section } from "./control_center_view";

type ComputeTask = Pick<TaskRow, "id" | "title" | "kind" | "state" | "reason" | "started" | "stopped" | "demand" | "allocation" |
	"telemetry" | "telemetry_source" | "usage" | "digest" | "admission" | "priority" | "gpu_request"> & {
	ready?: number | null;
	exit_code?: number | null;
};
export interface QueueWave {
	id: string;
	project: string;
	label: string;
	owner: string | null;
	native_job: string | null;
	state: "waiting" | "running" | "finished" | "withdrawn" | "fenced";
	priority: number;
	at: number;
	created: number;
	data: { targets: string[]; tasks: ComputeTask[]; task_count?: number; outcome?: string; allocations: NonNullable<TaskRow["allocation"]>[];
		next_task?: string | null; offer?: { task: string }[] | null; last_observed?: number; task_priorities?: Record<string, number> };
}
export interface QueueSnapshot { schema: 1; waves: QueueWave[] }
export type QueueMove = "top" | "up" | "down" | "bottom";
export type QueueChange = QueueMove | "withdraw" | number;
export interface QueueFocus { wave: string; task?: string }
export interface QueueTaskTarget { task: string; digest: string; priority: number }

/** Overlay only observations of the exact started process from the currently scoped project. */
export function withLiveTelemetry(snapshot: TaskSnapshot | undefined, waves: QueueSnapshot | undefined,
	project: string | undefined, nowMs: number): TaskSnapshot | undefined {
	if (!snapshot || !waves || !project) return snapshot;
	const active = new Map(snapshot.tasks.filter(row => row.state === "running" && row.started != null).map(row => [row.id, row]));
	if (!active.size) return snapshot;
	const observed = new Map<string, { wave: QueueWave; task: ComputeTask }>();
	for (const wave of waves.waves) {
		if (wave.project !== project || (wave.state !== "running" && wave.state !== "fenced") || wave.at > nowMs / 1000 + 2) continue;
		for (const task of wave.data.tasks) {
			const row = active.get(task.id);
			const ticket = row?.allocation?.workstation_job;
			if (!row || task.state !== "running" || row.started !== task.started || ticket && ticket !== wave.id ||
				row.digest && task.digest && row.digest !== task.digest) continue;
			if ((observed.get(task.id)?.wave.at ?? -Infinity) < wave.at) observed.set(task.id, { wave, task });
		}
	}
	let tasks: TaskRow[] | undefined;
	for (const [index, row] of snapshot.tasks.entries()) {
		const reading = observed.get(row.id);
		if (!reading) continue;
		const reconcile = queueStage(reading.wave, reading.task, nowMs) === "reconcile";
		const newer = (row.telemetry?.last_event ?? -Infinity) > (reading.task.telemetry?.last_event ?? -Infinity);
		if (newer && !reconcile) continue;
		const source = row.telemetry_source ?? reading.task.telemetry_source;
		const message = reconcile ? queueCause(reading.wave, reading.task, "reconcile") : undefined;
		(tasks ??= snapshot.tasks.slice())[index] = { ...row, telemetry_source: source,
			telemetry: source === "none" ? null : newer ? row.telemetry : reading.task.telemetry,
			usage: newer ? row.usage : reading.task.usage ?? row.usage, telemetry_sampled_at: reading.wave.at,
			admission: message ? { phase: "reconcile", reason: { code: "reconcile", message } } : row.admission };
	}
	return tasks ? { ...snapshot, tasks } : snapshot;
}

const clean = (value: string) => value.replace(/[\p{Cc}\p{Cf}\p{Cs}]/gu, "");
const elapsed = (seconds: number) => seconds < 60 ? `${Math.max(0, Math.floor(seconds))}s` : seconds < 3600 ? `${Math.floor(seconds / 60)}m ${Math.floor(seconds % 60)}s` : `${(seconds / 3600).toFixed(1)}h`;
const say = (en: string, cn: string) => language() === "zh-CN" ? cn : en;
const liveWave = (wave: QueueWave) => wave.state === "running" || wave.state === "waiting";
const staleWave = (wave: QueueWave, now: number) => wave.state === "fenced" || liveWave(wave) && telemetrySampleStale(wave.at, now);
const clock = (wave: QueueWave, now: number) => liveWave(wave) && !staleWave(wave, now) ? now / 1000 : wave.at;
const waveState = ({ state, data }: QueueWave) => term(state === "finished" && data.outcome && data.outcome !== "quiescent" ? data.outcome : state);
const amount = (resources: Record<string, number>) => Object.entries(resources).map(([resource, count]) => `${clean(resource)} ${count}`).join(" · ");
const stamp = (at: number) => new Date(at * 1000).toISOString();

function queueStage(wave: QueueWave, task: ComputeTask, now: number): TaskStage {
	const phase = taskStage(task);
	if (phase === "terminal") return phase;
	if (staleWave(wave, now)) return "reconcile";
	return liveWave(wave) ? phase : "terminal";
}

export function queueTaskTarget(source: Source<QueueSnapshot> | undefined, focus: QueueFocus, now: number): QueueTaskTarget | undefined {
	if (source?.state !== "ready" || focus.task === undefined) return;
	const wave = source.value.waves.find(item => item.id === focus.wave);
	if (!wave || !liveWave(wave) || staleWave(wave, now) || wave.data.task_priorities === undefined) return;
	const task = wave.data.tasks.find(item => item.id === focus.task);
	if (!task || task.state !== "queued" || task.started != null || task.allocation || !task.digest || task.priority === undefined) return;
	const phase = queueStage(wave, task, now);
	if (phase === "ready" || phase === "blocked") return { task: task.id, digest: task.digest, priority: task.priority };
}

export function admissionGpuSample(admission?: TaskRow["admission"]): string | undefined {
	const sample = admission?.observation?.gpu_sample;
	return sample ? `${say("Admission GPU sample", "准入 GPU 采样")} #${clean(sample)}` : undefined;
}

function queueCause(wave: QueueWave, task: ComputeTask, phase: TaskStage) {
	if (phase === "reconcile" && taskStage(task) !== "reconcile") return wave.state === "fenced"
		? say("Worker ownership unconfirmed", "监督进程归属待核对") : say("stale sample · worker liveness unverified", "采样过期 · 监督进程状态待核对");
	return taskReason(task) ?? (phase === "dispatching" ? say("Resources reserved; waiting for process start", "资源已预约，等待进程启动") : undefined);
}

function queueTaskLabel(wave: QueueWave, task: ComputeTask, phase: TaskStage) {
	return phase === "terminal" && task.state === "queued" ? waveState(wave) : stageLabel(phase, task.state);
}

function batchBrowser(wave: QueueWave | undefined, focus: QueueFocus, now: number, rank?: number): PanelBrowser {
	const browser = { stacked: true, hint: say("Tasks in this batch", "本批次任务"),
		empty: say("No task rows have been published for this batch.", "此批次尚无已发布的任务行。") };
	if (!wave) return { ...browser, rows: [], empty: "", sections: [{ title: `${say("Queue ID", "队列编号")} ${clean(focus.wave)}`,
		rows: [{ text: say("Batch no longer in the current queue snapshot · b / Esc back", "本次队列快照未包含该批次 · b / Esc 返回"), tone: "warning" }] }] };
	const stale = staleWave(wave, now);
	const scope: Section = { title: `${say("Queue ID", "队列编号")} ${wave.id} · ${say("priority", "优先级")} ${wave.priority} · ${waveState(wave)}`,
		rows: [
			{ text: `${clean(wave.project)} · ${wave.owner ? `${say("session", "会话")} ${clean(wave.owner)}` : say("local CLI", "本机 CLI")}${wave.native_job ? ` · OMP /jobs ${clean(wave.native_job)}` : ""}` },
			...(stale ? [{ text: say("Last sampled state · worker liveness unverified", "上次采样 · 监督进程状态待核对"), tone: "warning" as const }] : []),
		] };
	if (focus.task !== undefined) {
		const task = wave.data.tasks.find(record => record.id === focus.task);
		scope.rows.push({ text: say("b / Esc Back to batch", "b / Esc 返回批次"), tone: "dim" });
		const title = `${say("Task", "任务")} ${clean(focus.task)}`;
		if (!task) return { ...browser, sections: [scope, { title, rows: [{ text: say("Task is outside the current batch projection.", "本次批次快照未包含该任务。"), tone: "warning" }] }], rows: [], empty: "" };
		const age = task.started == null ? undefined : elapsed((task.stopped ?? clock(wave, now)) - task.started);
		const request = task.gpu_request;
		const resources = [amount(task.demand)];
		if (request) {
			resources.push(`GPU ×${request.count} · ${request.vram_mib} MiB/GPU${request.slots ? ` · ${request.slots} ${say("slot(s) per GPU", "每卡计算槽")}` : ""}`);
			if (request.strict) resources.push(say("strict idle admission", "严格空闲准入"));
			else if (request.shared) resources.push(say("shared", "共享"));
			if (request.devices.length) resources.push(request.devices.map(clean).join(", "));
		}
		const allocation = task.allocation;
		const phase = queueStage(wave, task, now);
		const cause = queueCause(wave, task, phase);
		const decision = task.admission;
		const sample = admissionGpuSample(decision);
		const observed = progressRows(task, now, phase !== "running", "work", true);
		const metrics = progressRows(task, now, phase !== "running", "metrics");
		const sections: Section[] = [scope, { title: `${title} · ${queueTaskLabel(wave, task, phase)}${age === undefined ? "" : ` · ${say("elapsed", "耗时")} ${age}`}`,
			rows: [
				{ text: `${clean(task.title)} · ${term(task.kind)} · ${taskDevice(task)}${task.exit_code == null ? "" : ` · ${say("process exit", "退出码")} ${task.exit_code}`}` },
				...(cause ? [{ text: `${say("Reason", "原因")} · ${cause}`, tone: "warning" as const }] : []),
				...(decision?.reason?.pools?.length ? [{ text: `${say("Involved pools", "涉及资源池")} · ${decision.reason.pools.map(clean).join(", ")}` }] : []),
				...(decision?.reason?.task ? [{ text: `${say("Related task", "相关任务")} · ${clean(decision.reason.task)}${decision.reason.require ? ` [${term(clean(decision.reason.require))}]` : ""}${decision.reason.wave ? ` · ${say("Queue ID", "队列编号")} ${clean(decision.reason.wave)}` : ""}` }] : []),
				...(sample ? [{ text: sample }] : []),
				...(phase === "reconcile" ? [{ text: `${say("Last observation", "最后观测")} ${stamp(wave.data.last_observed ?? wave.at)}`, tone: "dim" as const }] : []),
				...(allocation?.workstation_job && task.started != null ? [{ text: `${say("Attempt", "尝试")} ${clean(allocation.workstation_job)}:${clean(task.id)}`, tone: "dim" as const }] : []),
				...observed,
				...(task.ready == null ? [] : [{ text: `${say("Ready wait", "就绪后等待")} ${elapsed((task.started ?? clock(wave, now)) - task.ready)}`, tone: "dim" as const }]),
				...(task.stopped == null ? [] : [{ text: `${say("Attempt stopped", "本次进程结束于")} ${stamp(task.stopped)}`, tone: "dim" as const }]),
				{ text: `${say("Requested", "资源请求")} · ${resources.filter(Boolean).join(" · ") || "—"}` },
				...(allocation ? [{ text: `${say("Recorded allocation", "已记录资源预约")} · ${amount(allocation.resources) || "—"}` },
					...Object.entries(allocation.gpus).map(([uuid, gpu]) => ({ text: `${clean(uuid)} · ${gpu.vram_mib} MiB · ${gpu.slots} ${say("slot(s)", "计算槽")}` }))] : []),
			],
		}];
		if (metrics.length) sections.push({ title: say("Metrics · latest and window range", "指标 · 最新值和窗口范围"), rows: metrics });
		return { ...browser, rows: [], sections, empty: "" };
	}
	const count = wave.data.task_count ?? wave.data.tasks.length;
	scope.rows.push(
		{ text: `${say("Submitted", "提交于")} ${stamp(wave.created)} · ${say("elapsed", "耗时")} ${elapsed(clock(wave, now) - wave.created)}${rank ? ` · ${say("Pending rank", "待派发排名")} #${rank}` : ""}` },
		{ text: say("↑↓ Select task · Enter exact task · b / Esc back", "↑↓ 选择任务 · Enter 查看单任务 · b / Esc 返回"), tone: "dim" },
	);
	if (count > wave.data.tasks.length) scope.rows.push({ text: say(`${wave.data.tasks.length}/${count} task rows kept in queue · open project Work for the full list`,
		`队列保留 ${wave.data.tasks.length}/${count} 项任务 · 完整清单见所属项目作业页`), tone: "dim" });
	return { ...browser, sections: [scope], rows: wave.data.tasks.map(task => {
		const phase = queueStage(wave, task, now);
		return { id: `queue:${wave.id}:${task.id}`, queue: { wave: wave.id, task: task.id }, task: task.id,
			label: `${clean(task.id)} · ${queueTaskLabel(wave, task, phase)}${task.title === task.id ? "" : ` · ${clean(task.title)}`}`,
			subtitle: (phase === "running" || phase === "terminal" ? progressRows(task, now, stale, "compact", phase === "running")[0]?.text : undefined)
				?? queueCause(wave, task, phase),
			wrapLabel: true };
	}) };
}

export function queueBrowser(source: Source<QueueSnapshot> | undefined, now: number, host: Section, reading: GpuRead | undefined,
	focus?: QueueFocus): PanelBrowser {
	const waves = source?.state === "ready" ? source.value.waves : [];
	const ranks = new Map<string, { position: number; nextTask: string | null | undefined }>();
	for (const { id, state, data } of waves) {
		if (state !== "waiting" && state !== "running") continue;
		const nextTask = data.next_task === undefined
			? data.offer?.[0]?.task ?? data.tasks.find(task => task.state === "queued")?.id
			: data.next_task;
		if (state === "waiting" || nextTask != null) ranks.set(id, { position: ranks.size + 1, nextTask });
	}
	if (focus) return batchBrowser(waves.find(wave => wave.id === focus.wave), focus, now, ranks.get(focus.wave)?.position);
	const grouped: Record<TaskStage, PanelItem[]> = { running: [], dispatching: [], ready: [], blocked: [], reconcile: [], terminal: [] };
	let cpu = 0, ram = 0;
	const gpu = new Set<string>();
	for (const wave of waves) {
		if (liveWave(wave)) for (const allocation of wave.data.allocations) {
			cpu += allocation.resources.cpu ?? 0;
			ram += allocation.resources.ram_mib ?? 0;
			for (const uuid of Object.keys(allocation.gpus)) gpu.add(uuid);
		}
		const stale = staleWave(wave, now);
		const rank = ranks.get(wave.id);
		const pending = rank && !stale ? { rank: rank.position, priority: wave.priority, canWithdraw: wave.state === "waiting" } : undefined;
		const project = clean(wave.label), session = wave.owner ? clean(wave.owner) : say("local CLI", "本机 CLI");
		for (const task of wave.data.tasks) {
			const phase = queueStage(wave, task, now);
			const nextRank = rank?.nextTask === task.id ? rank?.position : undefined;
			const cause = queueCause(wave, task, phase);
			const progress = phase === "running" || phase === "terminal" ? progressRows(task, now, stale, "compact", phase === "running")[0]?.text : undefined;
			const timing = phase === "running" && task.started != null ? elapsed(clock(wave, now) - task.started)
				: phase === "ready" && task.ready != null ? `${say("ready wait", "就绪后等待")} ${elapsed(clock(wave, now) - task.ready)}` : undefined;
			const state = queueTaskLabel(wave, task, phase), device = taskDevice(task);
			grouped[phase].push({ id: `queue:${wave.id}:${task.id}`, task: task.id, queue: { wave: wave.id, task: task.id, ...(nextRank && pending ? { pending } : {}) },
				label: `[${state}] ${clean(task.title)} · ${device}${nextRank ? ` · #${nextRank}` : ""} · ${project}`,
				subtitle: [(phase === "running" || phase === "terminal") ? progress : cause, timing,
					(phase === "running" || phase === "terminal") ? cause : undefined,
					nextRank ? `${say("batch priority", "批次优先级")} ${wave.priority}` : undefined,
					task.priority ? `${say("task priority", "任务优先级")} ${task.priority}` : undefined, session].filter(Boolean).join(" · "),
				search: [wave.project, session, wave.native_job, wave.id, device, ...Object.keys(task.allocation?.gpus ?? {}),
					...(task.gpu_request?.devices ?? []), ...(task.admission?.reason?.pools ?? [])].join(" "),
				tone: phase === "running" ? "success" : phase === "blocked" || phase === "reconcile" ? "warning" : undefined, wrapLabel: true });
		}
		if (!wave.data.tasks.length || rank?.nextTask && !wave.data.tasks.some(task => task.id === rank.nextTask)) {
			// A legacy/live batch may be between snapshots or have truncated task rows.
			const phase = stale ? "reconcile" : liveWave(wave) ? "blocked" : "terminal";
			const target = rank?.nextTask ?? (wave.data.targets.join(", ") || say("Batch", "批次"));
			grouped[phase].push({ id: `queue:${wave.id}`, queue: { wave: wave.id, pending },
				label: `[${phase === "terminal" ? waveState(wave) : stageLabel(phase)}] ${clean(target)}${rank ? ` · #${rank.position}` : ""} · ${project}`,
				subtitle: [phase === "reconcile" ? say("Worker liveness unverified", "监督进程状态待核对") : liveWave(wave) ? say("Awaiting task snapshot", "等待任务快照") : undefined, session].filter(Boolean).join(" · "),
				search: [wave.project, session, wave.native_job, wave.id].join(" "), wrapLabel: true });
		}
	}
	const headline: Section = { title: say("Workstation queue", "本机调度队列"), rows: [] };
	if (source && source.state !== "unavailable") {
		headline.rows.push(
			{ text: taskStages.map(stage => `${grouped[stage].length} ${stageLabel(stage)}`).join(" · "), tone: grouped.reconcile.length ? "warning" : "accent" },
			{ text: say(`Managed reservations: ${cpu} CPU · ${ram} MiB RAM · ${gpu.size} GPU`, `托管预约 ${cpu} CPU · ${ram} MiB RAM · ${gpu.size} GPU`) },
		);
	}
	let compute = reading ? say("unknown", "未知") : say("sampling…", "采样中…");
	let desktopCount = 0;
	if (reading?.state === "ready") {
		const { gpus, gpu_sample: sample } = reading.value;
		if (gpuAge(sample, now).stale) compute = say("sample expired", "采样已过期");
		else {
			const pids = new Set<number>();
			const desktop = new Set<number>();
			let complete = sample.queries.device.state === "ok" && sample.queries.compute.state === "ok" &&
				(sample.queries.processes?.state ?? "ok") === "ok";
			for (const { processes, process_state } of Object.values(gpus)) {
				if (!processes || process_state === "partial") complete = false;
				for (const { pid, state } of processes ?? []) {
					if (state === "desktop" || state === "idle_context") desktop.add(pid);
					else if (state === "unknown" || state === "stale") complete = false;
					else pids.add(pid);
				}
			}
			desktopCount = desktop.size;
			if (complete) compute = String(pids.size);
			else if (pids.size) compute = say(`≥${pids.size} (partial sample)`, `≥${pids.size}（采样不全）`);
		}
	}
	headline.rows.push(
		{ text: say(`Local NVIDIA GPU compute processes ${compute}${desktopCount ? ` · desktop contexts ${desktopCount}` : ""} · g Hardware`,
			`本机 NVIDIA GPU 计算进程 ${compute}${desktopCount ? ` · 桌面上下文 ${desktopCount}` : ""} · g 硬件`) },
		{ text: say("Enter task · d batch · / filter · [ ] move batch · { } first / last · p task priority · x withdraw task", "Enter 任务 · d 批次 · / 筛选 · [ ] 批次移位 · { } 置顶/移底 · p 任务优先级 · x 撤回任务"), tone: "dim" },
	);
	const rows = taskStages.flatMap(stage => grouped[stage]);
	return { sections: rows.length ? [headline] : [headline, host, gpuSection(reading, now)], rows,
		stacked: true, hint: say("Managed tasks · all local sessions", "托管任务 · 本机所有会话"),
		empty: source?.state === "unavailable" ? say("Workstation queue unreadable", "本机队列暂不可读") : !source ? say("Reading workstation queue…", "读取本机队列…") : say("No managed jobs yet. Use /research run <task>.", "暂无托管作业，可用 /research run <任务ID> 入队。") };
}
