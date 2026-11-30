import type { Source } from "./control_center_data";
import { gpuAge, gpuSection, type GpuRead } from "./control_center_gpu";
import { eventText, language, term } from "./control_center_i18n";
import type { PanelBrowser, PanelItem } from "./control_center_panels";
import { progressRows, telemetrySampleStale, type TaskRow, type TaskSnapshot } from "./control_center_tasks";
import type { Section } from "./control_center_view";

type ComputeTask = Pick<TaskRow, "id" | "title" | "kind" | "state" | "reason" | "started" | "stopped" | "demand" | "allocation" | "telemetry" | "telemetry_source" | "usage"> & {
	gpu_request?: { count: number; vram_mib: number; devices: string[] } | null;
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
		next_task?: string | null; offer?: { task: string }[] | null };
}
export interface QueueSnapshot { schema: 1; waves: QueueWave[] }
export type QueueMove = "top" | "up" | "down" | "bottom";

/** Overlay only observations of the exact started process from the currently scoped project. */
export function withLiveTelemetry(snapshot: TaskSnapshot | undefined, waves: QueueSnapshot | undefined,
	project: string | undefined, nowMs: number): TaskSnapshot | undefined {
	if (!snapshot || !waves || !project) return snapshot;
	const observed = new Map<string, { at: number; task: ComputeTask }>();
	for (const wave of waves.waves) {
		if (wave.project !== project || wave.state !== "running" || wave.at > nowMs / 1000 + 2) continue;
		for (const task of wave.data.tasks) {
			if (task.state !== "running" || task.started == null) continue;
			const identity = `${task.id}\0${task.started}`;
			if ((observed.get(identity)?.at ?? -Infinity) < wave.at) observed.set(identity, { at: wave.at, task });
		}
	}
	let tasks: TaskRow[] | undefined;
	for (const [index, row] of snapshot.tasks.entries()) {
		if (row.state !== "running" || row.started == null) continue;
		const reading = observed.get(`${row.id}\0${row.started}`);
		if (!reading || (row.telemetry?.last_event ?? -Infinity) > (reading.task.telemetry?.last_event ?? -Infinity)) continue;
		const source = row.telemetry_source ?? reading.task.telemetry_source;
		(tasks ??= snapshot.tasks.slice())[index] = { ...row, telemetry_source: source,
			telemetry: source === "none" ? null : reading.task.telemetry, usage: reading.task.usage ?? row.usage,
			telemetry_sampled_at: reading.at };
	}
	return tasks ? { ...snapshot, tasks } : snapshot;
}

const clean = (value: string) => value.replace(/[\p{Cc}\p{Cf}\p{Cs}]/gu, "");
const elapsed = (seconds: number) => seconds < 60 ? `${Math.max(0, Math.floor(seconds))}s` : seconds < 3600 ? `${Math.floor(seconds / 60)}m ${Math.floor(seconds % 60)}s` : `${(seconds / 3600).toFixed(1)}h`;

export function queueBrowser(source: Source<QueueSnapshot> | undefined, now: number, host: Section, reading: GpuRead | undefined): PanelBrowser {
	const zh = language() === "zh-CN";
	const say = (en: string, cn: string) => zh ? cn : en;
	const waves = source?.state === "ready" ? source.value.waves : [];
	const live = waves.filter(w => w.state === "running" || w.state === "waiting");
	const reservations = live.flatMap(w => w.data.allocations);
	let cpu = 0, ram = 0;
	const gpu = new Set<string>();
	for (const allocation of reservations) {
		cpu += allocation.resources.cpu ?? 0;
		ram += allocation.resources.ram_mib ?? 0;
		for (const uuid of Object.keys(allocation.gpus)) gpu.add(uuid);
	}
	const ranks = new Map<string, { position: number; nextTask: string | null | undefined }>();
	for (const { id, state, data } of live) {
		const nextTask = data.next_task === undefined
			? data.offer?.[0]?.task ?? data.tasks.find(task => task.state === "queued")?.id
			: data.next_task;
		if (state === "waiting" || nextTask) ranks.set(id, { position: ranks.size + 1, nextTask });
	}
	const running = live.filter(w => w.state === "running").length;
	const fenced = waves.filter(w => w.state === "fenced").length;
	const headline: Section = { title: say("Workstation queue", "本机调度队列"), rows: [] };
	if (source && source.state !== "unavailable") {
		headline.rows.push(
			{ text: say(`Managed waves · ${running} running · ${ranks.size} ranked for dispatch · ${fenced} need reconciliation`, `托管批次 · ${running} 运行 · ${ranks.size} 待派发 · ${fenced} 待核对`), tone: fenced ? "warning" : "accent" },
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
		{ text: say("Pending rank: [ up · ] down · { top · } bottom · Enter details", "待派发排名 [ 上移 · ] 下移 · { 置顶 · } 移底 · Enter 详情"), tone: "dim" },
	);
	const rows: PanelItem[] = [];
	for (const wave of [...live.filter(w => w.state === "running"), ...waves.filter(w => w.state !== "running")]) {
		const { id, label, state, priority, data } = wave;
		const stale = state === "fenced" || (state === "waiting" || state === "running") && telemetrySampleStale(wave.at, now);
		const task = data.tasks.find(task => task.state === "running") ??
			(state === "finished" || state === "fenced" ? data.tasks.find(task => task.started != null && task.state !== "succeeded") : undefined) ??
			data.tasks.find(task => data.targets.includes(task.id)) ?? data.tasks[0];
		const name = task?.title || data.targets.join(", ") || say("Approved task wave", "已审批作业批次");
		const rank = ranks.get(id);
		const position = rank?.position;
		const disposition = state === "finished" && data.outcome && data.outcome !== "quiescent" ? data.outcome : state;
		const taskState = task?.started != null && task.state !== state ? ` [${term(task.state)}]` : "";
		const identity = `${position === undefined || state === "running" ? term(disposition) : `#${position}`} · ${clean(label)} / ${clean(name)}${taskState}`;
		const nextRank = state === "running" && rank?.nextTask
			? `#${rank.position} · ${say("Next", "待派发")} ${clean(rank.nextTask)}` : undefined;
		const reason = state === "waiting" && task?.reason ? ` · ${eventText(clean(task.reason))}` : "";
		const progress = task ? progressRows(task, now, stale, "compact")[0]?.text : undefined;
		const claims = task ? Object.entries(task.demand).map(([resource, count]) => `${clean(resource)} ${count}`) : [];
		if (task?.gpu_request) claims.push(`GPU ×${task.gpu_request.count} · ${task.gpu_request.vram_mib} MiB/GPU`);
		const detail: Section[] = [{ title: identity, rows: [
			{ text: `${say("Queue ID", "队列编号")} ${id} · ${say("priority", "优先级")} ${priority} · ${term(disposition)}` },
			...(nextRank ? [{ text: nextRank }] : []),
			{ text: `${clean(wave.project)} · ${wave.owner ? `${say("session", "会话")} ${clean(wave.owner)}` : say("local CLI", "本机 CLI")}` },
			...(wave.native_job ? [{ text: `OMP /jobs ${clean(wave.native_job)}` }] : []),
			{ text: `${say("Time since submission", "提交后耗时")} ${elapsed(((stale || position === undefined && state !== "running") ? wave.at : now / 1000) - wave.created)}` },
			...(stale ? [{ text: say("Last sampled state · worker liveness unverified", "上次采样 · 监督进程状态待核对"), tone: "warning" as const }] : []),
			...(claims.length ? [{ text: `${say("Requested", "资源请求")} ${claims.join(" · ")}` }] : []),
			...(reason ? [{ text: reason.slice(3), tone: "warning" as const }] : []),
		] }];
		for (const record of data.tasks.slice(0, 8)) {
			const allocation = record.allocation;
			const timing = record.started === null ? "" : ` · ${elapsed((record.stopped ?? (stale ? wave.at : now / 1000)) - record.started)}`;
			detail.push({ title: `${clean(record.id)} · ${term(record.state)}${timing}`, rows: [
				...(record.reason && record !== task ? [{ text: eventText(clean(record.reason)) }] : []),
				...Object.entries(allocation?.gpus ?? {}).map(([uuid, amount]) => ({ text: `${uuid} · ${amount.vram_mib} MiB ${say("reserved", "已预约")}` })),
				...progressRows(record, now, stale),
			] });
		}
		if ((data.task_count ?? 0) > 8) detail.push({ title: say("More tasks", "更多任务"), rows: [{ text: say("Open the project Work page for the full task list.", "完整任务清单见所属项目作业页。") }] });
		rows.push({ id: `queue:${id}`, label: identity, queueRank: position,
			subtitle: `${progress ? `${progress} · ` : ""}${nextRank ? `${nextRank} · ` : ""}${say("priority", "优先级")} ${priority} · ${id}${stale && !progress ? ` · ${say("stale", "采样过期")}` : reason}`,
			detail, search: [label, wave.owner, wave.native_job, ...data.targets, ...data.tasks.map(t => t.id)].join(" "),
			tone: stale || state === "fenced" ? "warning" : state === "running" ? "success" : undefined, wrapLabel: true });
	}
	const hardware = [host, gpuSection(reading, now)];
	return { sections: [headline, ...(!rows.length ? hardware : [])], rows: rows.map(row => ({ ...row, detail: [...row.detail!, ...hardware] })),
		stacked: true, hint: say("Managed jobs · all local sessions", "托管作业 · 本机所有会话"),
		empty: source?.state === "unavailable" ? say("Workstation queue unreadable", "本机队列暂不可读") : !source ? say("Reading workstation queue…", "读取本机队列…") : say("No managed jobs yet. Use /research run <task>.", "暂无托管作业，可用 /research run <任务ID> 入队。") };
}
