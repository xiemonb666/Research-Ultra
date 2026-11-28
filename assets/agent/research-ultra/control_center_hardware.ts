import { dlopen, ptr } from "bun:ffi";
import { cpus, freemem, totalmem, type CpuInfo } from "node:os";
import type { GpuRead, GpuView } from "./control_center_gpu";
import { gpuAge } from "./control_center_gpu";
import { term, tr } from "./control_center_i18n";
import type { Section } from "./control_center_view";

const POINTS = 32;
const GIB = 1024 ** 3;
const CHARS = "▁▂▃▄▅▆▇█";
const period = 1000;
type Point = number | undefined;
interface CpuTimes { idle: number; total: number }
interface HostPoint { cpu: Point; ram: Point; rss: number; total: number; free: number; frequency: Point; cores: number }

function push(series: Point[], value: Point) {
	series.push(value);
	if (series.length > POINTS) series.shift();
}

function graph(series: readonly Point[]) {
	let value = "";
	for (const point of series) value += point === undefined ? "·" : CHARS[Math.max(0, Math.min(7, Math.round(point * 7)))];
	return value || "—";
}

function bar(point: Point) {
	if (point === undefined || point < 0 || point > 1) return term("unavailable");
	const fill = Math.round(point * 16);
	return `${"█".repeat(fill)}${"░".repeat(16 - fill)} ${(point * 100).toFixed(1)}%`;
}

interface DeviceSeries { busy: Point[]; vram: Point[]; thermal: Point[] }

let readWindowsTimes: (() => CpuTimes | undefined) | null | undefined;

function windowsTimes(): CpuTimes | undefined {
	if (readWindowsTimes === undefined) {
		try {
			const api = dlopen("kernel32.dll", { GetSystemTimes: { args: ["ptr", "ptr", "ptr"], returns: "i32" } });
			const ticks = new BigUint64Array(3);
			const address = ptr(ticks);
			readWindowsTimes = () => {
				if (!api.symbols.GetSystemTimes(address, address + 8, address + 16)) return undefined;
				// GetSystemTimes includes idle in kernel ticks.
				return { idle: Number(ticks[0]), total: Number(ticks[1] + ticks[2]) };
			};
		} catch {
			readWindowsTimes = null;
		}
	}
	return readWindowsTimes?.();
}

export class HardwareMonitor {
	#host?: HostPoint;
	#times?: CpuTimes;
	#windowsProcessors?: CpuInfo[];
	#hostAt?: number;

	get host(): HostPoint | undefined { return this.#host; }
	#hostTrend: { cpu: Point[]; ram: Point[] } = { cpu: [], ram: [] };
	#lastGpu?: string;
	#lastGpuAt?: number;
	#gpus = new Map<string, DeviceSeries>();

	sample() {
		const now = performance.now();
		if (this.#hostAt !== undefined && now - this.#hostAt < period) return;
		const windows = process.platform === "win32";
		const list = windows ? (this.#windowsProcessors ??= cpus()) : cpus();
		let idle = 0, total = 0, frequency = 0, known = 0;
		for (const { times, speed } of list) {
			if (!windows) {
				idle += times.idle;
				total += times.user + times.nice + times.sys + times.idle + times.irq;
			}
			if (Number.isFinite(speed) && speed > 0) { frequency += speed; known++; }
		}
		const counters = windows ? windowsTimes() : { idle, total };
		const prior = this.#times;
		let cpu: Point;
		if (counters && prior && this.#hostAt !== undefined && now - this.#hostAt <= period * 3) {
			const elapsed = counters.total - prior.total;
			const inactive = counters.idle - prior.idle;
			if (elapsed > 0 && inactive >= 0 && inactive <= elapsed) cpu = 1 - inactive / elapsed;
		}
		const memory = totalmem(), free = freemem();
		const ram = memory > 0 && free <= memory ? 1 - free / memory : undefined;
		this.#times = counters;
		this.#hostAt = now;
		this.#host = { cpu, ram, rss: process.memoryUsage.rss(), total: memory, free, cores: list.length, frequency: known ? frequency / known : undefined };
		push(this.#hostTrend.cpu, cpu);
		push(this.#hostTrend.ram, ram);
	}

	acceptGpu(view: GpuView, now: number) {
		const sample = view.gpu_sample;
		if (sample.id === this.#lastGpu || gpuAge(sample, now).stale) return;
		this.#lastGpu = sample.id;
		const at = sample.started_at * 1000;
		const gap = this.#lastGpuAt !== undefined && at - this.#lastGpuAt > 6000;
		this.#lastGpuAt = at;
		const visible = Object.keys(view.gpus).slice(0, 16);
		for (const uuid of this.#gpus.keys()) if (!visible.includes(uuid)) this.#gpus.delete(uuid);
		for (const uuid of visible) {
			const gpu = view.gpus[uuid]!;
			let series = this.#gpus.get(uuid);
			if (!series) this.#gpus.set(uuid, series = { busy: [], vram: [], thermal: [] });
			if (gap) { push(series.busy, undefined); push(series.vram, undefined); push(series.thermal, undefined); }
			const complete = sample.queries.device.state === "ok";
			push(series.busy, complete && gpu.busy_pct !== null ? gpu.busy_pct / 100 : undefined);
			push(series.vram, complete && gpu.total_mib && gpu.used_mib !== null ? gpu.used_mib / gpu.total_mib : undefined);
			push(series.thermal, complete && gpu.temperature_c !== null ? gpu.temperature_c / 100 : undefined);
		}
	}

	sections(gpu: GpuRead | undefined, now: number): Section[] {
		const host = this.#host;
		const reading = gpu?.state === "ready" ? gpu.value.cpu_clock : undefined;
		const cpuClock = reading?.state === "ok" && now / 1000 - reading.at >= 0 && now / 1000 - reading.at < 7 ? reading : undefined;
		const sections: Section[] = [
			{ title: tr("CPU · host"), rows: host ? [{ text: `${process.platform === "win32" && host.cores > 64 ? tr("CPU busy (thread group)") : tr("CPU busy")}  ${bar(host.cpu)}`, tone: "accent" },
				{ text: tr`Load history  ${graph(this.#hostTrend.cpu)}` },
				{ text: tr`${host.cores} logical processors · ${host.frequency === undefined ? tr("nominal clock unavailable") : tr`${(host.frequency / 1000).toFixed(2)} GHz OS-reported nominal`}` },
				{ text: cpuClock ? tr`${cpuClock.current_mhz ?? "—"} MHz current mean · ${cpuClock.max_mhz ?? "—"} MHz max · Windows Power API` : tr`Current clock ${term(reading?.state === "ok" ? "stale" : reading?.state ?? "pending")}`, tone: "dim" },
				{ text: tr("CPU temperature unavailable"), tone: "dim" }] : [{ text: tr("Host sample pending"), tone: "dim" }] },
			{ title: tr("RAM · host"), rows: host ? [{ text: bar(host.ram), tone: "accent" },
				{ text: tr`Usage history  ${graph(this.#hostTrend.ram)}` },
				{ text: tr`${(host.total / GIB).toFixed(1)} GiB total · ${(host.free / GIB).toFixed(1)} GiB free` },
				{ text: tr`${((host.total - host.free) / GIB).toFixed(1)} GiB used · OMP resident ${(host.rss / 1024 ** 2).toFixed(0)} MiB`, tone: "dim" }] : [{ text: tr("Host sample pending"), tone: "dim" }] },
		];
		if (gpu?.state !== "ready") {
			sections.push({ title: tr("GPU · NVIDIA"), rows: [{ text: gpu?.state === "unset" ? tr("Sampler not configured") : gpu ? tr("Sampler unavailable") : tr("Sample pending"), tone: "warning" }] });
			return sections;
		}
		const { gpus, gpu_sample, clock_sample } = gpu.value;
		const { age, stale } = gpuAge(gpu_sample, now);
		const clockAge = clock_sample ? now / 1000 - clock_sample.at : undefined;
		for (const [uuid, d] of Object.entries(gpus).slice(0, 16)) {
			const series = this.#gpus.get(uuid);
			const clocks = clock_sample?.devices[uuid];
			const interactiveClock = clockAge !== undefined && clockAge >= 0 && clockAge <= 7 && clock_sample?.state === "ok";
			const fresh = !stale && gpu_sample.queries.device.state === "ok";
			const name = d.name?.replace(/[\p{Cc}\p{Cf}\p{Cs}]/gu, "").slice(0, 52) || tr("NVIDIA device");
			const panel: Section = { title: `GPU ${d.index ?? "—"} · ${name}`, rows: [
				{ text: tr`Engine  ${bar(fresh && d.busy_pct !== null ? d.busy_pct / 100 : undefined)}`, tone: "accent" },
				{ text: tr`Engine history  ${graph(series?.busy ?? [])}` },
				{ text: tr`VRAM  ${bar(fresh && d.total_mib && d.used_mib !== null ? d.used_mib / d.total_mib : undefined)}`, tone: "accent" },
				{ text: tr`VRAM history  ${graph(series?.vram ?? [])}` },
				{ text: `${d.used_mib ?? "—"} / ${d.total_mib ?? "—"} MiB · ${d.temperature_c ?? "—"} °C · ${d.watts ?? "—"} W${stale ? tr(" · STALE") : ""}` },
				{ text: tr`Thermal history (0–100 °C)  ${graph(series?.thermal ?? [])}` },
				{ text: tr`GPU clock ${interactiveClock ? clocks?.graphics_mhz ?? "—" : "—"} MHz · VRAM clock ${interactiveClock ? clocks?.memory_mhz ?? "—" : "—"} MHz` },
				{ text: tr`nvidia-smi #${gpu_sample.id} · ${Number.isFinite(age) ? age.toFixed(1) + "s" : tr("unknown age")} · clocks ${interactiveClock ? `${clockAge!.toFixed(1)}s` : term(clock_sample?.state === "ok" ? "stale" : clock_sample?.state ?? "pending")}`, tone: fresh ? "dim" : "warning" },
			] };
			if (sections.length === 2) sections.splice(1, 0, panel);
			else sections.push(panel);
		}
		if (!Object.keys(gpus).length) sections.push({ title: tr("GPU · NVIDIA"), rows: [{ text: tr`Device query: ${term(gpu_sample.queries.device.state)} · no readings` }] });
		return sections;
	}
}
