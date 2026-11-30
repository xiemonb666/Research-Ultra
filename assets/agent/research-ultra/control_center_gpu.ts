import { dirname, isAbsolute, join } from "node:path";
import { language, term, tr } from "./control_center_i18n";
import type { Row, Section } from "./control_center_view";

interface Query {
	state: string;
	exit_code?: number | null;
	elapsed_ms?: number;
}

export interface GpuSample {
	schema: number;
	id: string;
	source: string;
	started_at: number;
	age_s?: number | null;
	stale?: boolean;
	max_age_s: number;
	queries: { device: Query; compute: Query; processes?: Query };
}

interface Device {
	index: number | null;
	name: string | null;
	driver_model: string | null;
	driver_version: string | null;
	pstate: string | null;
	busy_pct: number | null;
	used_mib: number | null;
	free_mib: number | null;
	total_mib: number | null;
	temperature_c: number | null;
	watts: number | null;
	power_limit_w: number | null;
	process_state?: string;
	processes: { pid: number; used_mib: number | null; memory_state: string; state?: string }[] | null;
}

export interface GpuView {
	gpus: Record<string, Device>;
	gpu_sample: GpuSample;
	clock_sample?: { at: number; state: string; devices: Record<string, { graphics_mhz: number | null; memory_mhz: number | null }> };
	cpu_clock?: { at: number; state: string; count?: number; current_mhz: number | null; max_mhz: number | null };
}
export type GpuRead = { state: "ready"; value: GpuView } | { state: "unset" | "unavailable"; exit?: number };

// Transport only: the Python collector owns the vendor environment, schema and cache.
const PASSTHROUGH = /^(?:PATH|PATHEXT|SYSTEMROOT|WINDIR|SYSTEMDRIVE|PROGRAMFILES(?:\(X86\))?|PROGRAMW6432|PROGRAMDATA|TEMP|TMP|TMPDIR|HOME|USERPROFILE|HOMEDRIVE|HOMEPATH)$/i;

export async function readGpu(clocks: boolean, lifetime: AbortSignal): Promise<GpuRead> {
	const python = process.env.OMP_RU_TASK_PYTHON;
	const driver = process.env.OMP_RU_TASK_DRIVER;
	if (!python || !driver || !isAbsolute(python) || !isAbsolute(driver)) return { state: "unset" };
	try {
		const env = Object.fromEntries(Object.entries(process.env).filter(([name]) => PASSTHROUGH.test(name)));
		const child = Bun.spawn([python, "-I", "-B", join(dirname(driver), "gpu_telemetry.py"), ...(clocks ? ["--clocks"] : [])], {
			stdin: "ignore", stdout: "pipe", stderr: "ignore", env, signal: AbortSignal.any([lifetime, AbortSignal.timeout(clocks ? 8000 : 6500)]),
		});
		const [exit, text] = await Promise.all([child.exited, new Response(child.stdout).text()]);
		if (exit !== 0 || text.length > 1024 * 1024) return { state: "unavailable", exit };
		const value = JSON.parse(text) as GpuView;
		return value.gpu_sample?.schema === 1 && value.gpus ? { state: "ready", value } : { state: "unavailable" };
	} catch {
		return { state: "unavailable" };
	}
}

const val = (n: number | null) => n === null ? "—" : String(n);
const label = (x: string | null) => x?.replace(/[\p{Cc}\p{Cf}\p{Cs}]/gu, "") || "—";
function caption(q: Query) {
	const state = language() === "en" ? q.state.replaceAll("_", " ") : term(q.state);
	return q.exit_code == null ? state : tr`${state}, exit ${q.exit_code}`;
}

export function gpuAge(sample: GpuSample, now: number) {
	const elapsed = now / 1000 - sample.started_at;
	const age = elapsed < 0 ? elapsed : Math.max(elapsed, sample.age_s ?? 0);
	return { age, stale: sample.stale === true || age < 0 || age >= sample.max_age_s };
}

export function gpuSection(reading: GpuRead | undefined, now: number): Section {
	const title = tr("GPU / physical devices");
	if (!reading || reading.state !== "ready") {
		const text = !reading ? tr("Reading the shared local sampler…") : reading.state === "unset"
			? tr("Sampler not configured; launch from Research Ultra.")
			: tr`Sampler unavailable${reading.exit == null ? "" : tr` (exit ${reading.exit})`}. Use tasks resources for diagnostics.`;
		return { title, rows: [{ text, tone: "warning" }] };
	}
	const { gpus, gpu_sample: sample } = reading.value;
	const { age, stale } = gpuAge(sample, now);
	const rows: Row[] = [{ text: `${sample.source} · #${sample.id} · ${age < 0 ? tr("clock changed") : tr`${age.toFixed(1)}s old`}${stale ? tr(" · STALE") : ""}`,
		tone: stale ? "warning" : "dim" }];
	if (sample.queries.device.state !== "ok") rows.push({ text: tr`Device query: ${caption(sample.queries.device)}`, tone: "warning" });
	if (sample.queries.compute.state !== "ok") rows.push({ text: tr`Compute roster: ${caption(sample.queries.compute)}; not verified empty`, tone: "warning" });
	if (sample.queries.processes && sample.queries.processes.state !== "ok") {
		rows.push({ text: tr`Process types: ${caption(sample.queries.processes)}`, tone: "warning" });
	}
	const labels: Record<string, string> = {
		compute: tr("Compute context"), ru_compute: tr("RU compute"), desktop: tr("Desktop graphics"),
		idle_context: tr("Verified idle desktop context"), unknown: tr("Unverified process"), stale: tr("Exited process in driver roster"),
	};
	for (const [uuid, d] of Object.entries(gpus).slice(0, 16)) {
		const driver = `${label(d.driver_model)}${d.driver_version ? ` ${label(d.driver_version)}` : ""}`;
		const wddmGap = d.driver_model?.toUpperCase() === "WDDM" && d.processes?.some(p => p.used_mib === null);
		rows.push({ text: `GPU ${val(d.index)} · ${label(d.name)}${wddmGap ? "" : ` · ${driver}`}`, tone: "accent" },
			{ text: uuid }, { text: tr`${val(d.busy_pct)}% busy · ${val(d.used_mib)}/${val(d.total_mib)} MiB used · ${val(d.free_mib)} MiB free` },
			{ text: `${val(d.temperature_c)}°C · ${val(d.watts)}/${val(d.power_limit_w)} W · ${label(d.pstate)}` });
		if (d.process_state === "partial") rows.push({ text: tr("Driver process queries disagree for this GPU"), tone: "warning" });
		if (d.processes?.length) {
			if (wddmGap) {
				const note = d.processes.some(p => p.used_mib !== null) ? tr("per-process VRAM unavailable for some PIDs") : tr("per-process VRAM unavailable");
				rows.push({ text: `${driver} · ${note}`, tone: "dim" });
			}
			for (const p of d.processes.slice(0, 8)) {
				const memory = p.used_mib === null ? (wddmGap ? "" : tr("VRAM N/A")) : tr`${p.used_mib} MiB VRAM`;
				const state = p.state && Object.hasOwn(labels, p.state) ? labels[p.state] : undefined;
				rows.push({ text: [`PID ${p.pid}`, memory, state].filter(Boolean).join(" · ") });
			}
			if (d.processes.length > 8) rows.push({ text: tr`${d.processes.length - 8} more; use tasks resources`, tone: "dim" });
		} else if (d.processes && sample.queries.compute.state === "ok") {
			rows.push({ text: stale ? tr("Last sample: no GPU processes") : tr("Known empty GPU roster") });
		}
	}
	if (sample.queries.device.state === "ok" && !Object.keys(gpus).length) rows.push({ text: tr("No physical NVIDIA devices in the sample.") });
	return { title, rows };
}
