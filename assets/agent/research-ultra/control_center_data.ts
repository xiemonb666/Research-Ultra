import { Database } from "bun:sqlite";
import { cpus, freemem, totalmem } from "node:os";
import { lstat, readdir, readFile } from "node:fs/promises";
import { isAbsolute, join } from "node:path";

export const MODELS = ["Sol", "Astra"] as const;
export type ModelName = (typeof MODELS)[number];

export function modelName(provider: string | undefined, id: string | undefined): ModelName | undefined {
	if (provider !== "pixel") return undefined;
	if (id === "gpt-6.2-sol") return "Sol";
	if (id === "gpt-6.2-astra") return "Astra";
	return undefined;
}

export function nonnegative(value: unknown): number | undefined {
	return typeof value === "number" && Number.isFinite(value) && value >= 0 ? value : undefined;
}

export function cacheShare(input: number, read: number, write: number): number | undefined {
	const total = input + read + write;
	return total > 0 ? read / total : undefined;
}

export interface RequestSample {
	at: number;
	model: ModelName;
	input?: number;
	read?: number;
	write?: number;
	output?: number;
	estimate?: number;
	ttft?: number;
	duration?: number;
	failed: boolean;
}

export interface UsageSummary {
	model: ModelName;
	recorded: number;
	failed: number;
	metered: number;
	input: number;
	read: number;
	write: number;
	output: number;
	lastMinute: number;
	tokensMinute: number;
	priced: number;
	estimate: number;
	cache?: number;
	trend: number[];
	ttftMedian?: number;
	ttftP95?: number;
	ttftN: number;
	generationRate?: number;
}

const SAMPLE_LIMIT = 2048;
const MINUTE = 60_000;
const last = (a: number[], quantile: number) => a.sort((x, y) => x - y)[Math.max(0, Math.ceil(a.length * quantile) - 1)];

export function usageSummary(samples: readonly RequestSample[], now: number): UsageSummary[] {
	return MODELS.map(model => {
		let recorded = 0, failed = 0, metered = 0, input = 0, read = 0, write = 0, output = 0;
		let lastMinute = 0, tokensMinute = 0, priced = 0, estimate = 0, generationTokens = 0, generationMs = 0;
		const ttft: number[] = [];
		const recent: number[] = [];
		for (const row of samples) {
			if (row.model !== model) continue;
			recorded++;
			if (row.failed) failed++;
			const tokens = (row.input ?? 0) + (row.read ?? 0) + (row.write ?? 0) + (row.output ?? 0);
			if (now - row.at < MINUTE) {
				lastMinute++;
				tokensMinute += tokens;
			}
			if (tokens > 0) {
				metered++;
				input += row.input ?? 0;
				read += row.read ?? 0;
				write += row.write ?? 0;
				output += row.output ?? 0;
			}
			if (row.estimate !== undefined && row.estimate > 0) {
				priced++;
				estimate += row.estimate;
			}
			if (row.ttft !== undefined && row.ttft > 0) {
				ttft.push(row.ttft);
				if (row.duration !== undefined && row.duration > row.ttft && (row.output ?? 0) > 0) {
					generationTokens += row.output!;
					generationMs += row.duration - row.ttft;
				}
			}
			const ratio = cacheShare(row.input ?? 0, row.read ?? 0, row.write ?? 0);
			if (ratio !== undefined) recent.push(ratio);
		}
		return { model, recorded, failed, metered, input, read, write, output, lastMinute, tokensMinute,
			priced, estimate, cache: cacheShare(input, read, write), trend: recent.slice(-18),
			ttftMedian: last(ttft, 0.5), ttftP95: last(ttft, 0.95), ttftN: ttft.length,
			generationRate: generationMs > 0 ? 1000 * generationTokens / generationMs : undefined };
	});
}

export class UsageLog {
	#rows: RequestSample[] = [];
	#cached: UsageSummary[] | undefined;
	#sampledAt = 0;
	dropped = 0;

	add(row: RequestSample) {
		this.#rows.push(row);
		if (this.#rows.length > SAMPLE_LIMIT) {
			this.#rows.shift();
			this.dropped++;
		}
		this.#cached = undefined;
	}

	snapshot(now: number) {
		if (!this.#cached || now - this.#sampledAt >= 1000) {
			this.#sampledAt = now;
			this.#cached = usageSummary(this.#rows, now);
		}
		return this.#cached;
	}
}

export type Source<T> = { state: "ready"; value: T } | { state: "unset" | "unavailable" };
const ready = <T>(value: T): Source<T> => ({ state: "ready", value });
const unset = { state: "unset" } as const;
const unavailable = { state: "unavailable" } as const;
const DAY = 86_400_000;
const HISTORY_LIMIT = 10_000;

interface DailyRow {
	day: number;
	model: "gpt-6.2-sol" | "gpt-6.2-astra";
	records: number;
	input: number;
	read: number;
	write: number;
	output: number;
	estimate: number;
	unpriced: number;
}

function withReadOnlyDb<T>(path: string | undefined, query: (db: Database) => T): Source<T> {
	if (!path) return unset;
	if (!isAbsolute(path)) return unavailable;
	try {
		const db = new Database(path, { readonly: true });
		try {
			db.exec("PRAGMA query_only=ON; PRAGMA busy_timeout=0");
			return ready(query(db));
		} finally {
			db.close();
		}
	} catch {
		return unavailable;
	}
}

export function indexedHistory(path: string | undefined, now: number) {
	const endDay = Math.floor(now / DAY);
	return withReadOnlyDb(path, db => {
		const rows = db.query<DailyRow, [number, number, number]>(`
			WITH latest AS (
				SELECT timestamp, model, input_tokens, cache_read_tokens, cache_write_tokens,
				       output_tokens, cost_total, cost_unpriced
				FROM messages WHERE timestamp>=? AND timestamp<=? AND provider='pixel'
				AND model IN ('gpt-6.2-sol','gpt-6.2-astra')
				ORDER BY timestamp DESC LIMIT ?
			)
			SELECT CAST(timestamp/86400000 AS INTEGER) AS day, model, count(*) AS records,
			       coalesce(sum(input_tokens),0) AS input, coalesce(sum(cache_read_tokens),0) AS read,
			       coalesce(sum(cache_write_tokens),0) AS write, coalesce(sum(output_tokens),0) AS output,
			       coalesce(sum(cost_total),0) AS estimate, coalesce(sum(cost_unpriced),0) AS unpriced
			FROM latest GROUP BY day,model ORDER BY day,model`).all((endDay - 6) * DAY, now, HISTORY_LIMIT);
		return { rows, endDay, capped: rows.reduce((total, row) => total + row.records, 0) >= HISTORY_LIMIT };
	});
}

export function labProgress(path: string | undefined) {
	return withReadOnlyDb(path, db => {
		if (db.query<{ user_version: number }, []>("PRAGMA user_version").get()?.user_version !== 1) {
			throw new Error("unsupported Lab schema");
		}
		const counts = db.query<{ status: string; n: number }, []>(`
			SELECT c.status,count(*) AS n FROM contrasts c JOIN suites s ON s.id=c.suite
			WHERE s.split='dev' GROUP BY c.status`).all();
		const lessons = db.query<{ n: number }, []>(`
			SELECT count(*) AS n FROM experience e JOIN contrasts c ON c.id=e.contrast
			JOIN suites s ON s.id=c.suite WHERE s.split='dev' AND c.status='complete'`).get()?.n ?? 0;
		const stable = db.query<{ model: string; revision: number }, []>("SELECT model,revision FROM stable ORDER BY model").all();
		return { complete: counts.find(row => row.status === "complete")?.n ?? 0,
			incomplete: counts.find(row => row.status === "incomplete")?.n ?? 0,
			running: counts.find(row => row.status === "running")?.n ?? 0, lessons, stable };
	});
}

async function smallJson(path: string, maxBytes: number): Promise<unknown> {
	const info = await lstat(path);
	if (!info.isFile() || info.size > maxBytes) throw new Error("unsupported report");
	return JSON.parse(await readFile(path, "utf8"));
}

export interface BillingModel { model: ModelName; receipts: number; usd: number }

export async function recordedBilling(path: string | undefined): Promise<Source<{ rows: BillingModel[]; modified: number }>> {
	if (!path) return unset;
	if (!isAbsolute(path)) return unavailable;
	try {
		const report = await smallJson(path, 2 * 1024 * 1024) as {
			source?: unknown;
			models?: Record<string, { receipts?: unknown; gross_quota?: unknown }>;
		};
		if (report?.source !== "pixel-api-log-token" || !report.models || typeof report.models !== "object") return unavailable;
		const rows: BillingModel[] = [];
		for (const id of ["gpt-6.2-sol", "gpt-6.2-astra"]) {
			const item = report.models[id];
			if (!item) continue;
			const receipts = nonnegative(item.receipts);
			const quota = nonnegative(item.gross_quota);
			if (!Number.isSafeInteger(receipts) || !Number.isSafeInteger(quota)) return unavailable;
			rows.push({ model: modelName("pixel", id)!, receipts: receipts!, usd: quota! / 500_000 });
		}
		return ready({ rows, modified: (await lstat(path)).mtimeMs });
	} catch {
		return unavailable;
	}
}

export async function projectReceipts(cwd: string) {
	const root = join(cwd, "research");
	let stateModified: number | undefined;
	try {
		if (!(await lstat(root)).isDirectory()) return { stateModified, sampled: 0, succeeded: 0, failed: 0, skipped: 0 };
		const handoff = await lstat(join(root, "STATE.md")).catch(() => undefined);
		stateModified = handoff?.isFile() ? handoff.mtimeMs : undefined;
		const entries = (await readdir(root, { withFileTypes: true })).filter(entry => entry.isDirectory() && /^e\d/i.test(entry.name));
		const receiptFiles: string[] = [];
		for (const entry of entries.slice(0, 12)) {
			const runs = join(root, entry.name, "runs");
			if (!(await lstat(runs).catch(() => undefined))?.isDirectory()) continue;
			for (const run of (await readdir(runs, { withFileTypes: true })).filter(item => item.isDirectory()).slice(0, 12)) {
				receiptFiles.push(join(runs, run.name, "result.json"));
			}
		}
		let succeeded = 0, failed = 0, skipped = 0;
		for (let start = 0; start < receiptFiles.length; start += 12) {
			await Promise.all(receiptFiles.slice(start, start + 12).map(async file => {
				const value = await smallJson(file, 65_536).catch(() => undefined) as { status?: unknown; exit_code?: unknown } | undefined;
				if (value?.status === "succeeded" && value.exit_code === 0) succeeded++;
				else if (typeof value?.status === "string") failed++;
				else skipped++;
			}));
		}
		return { stateModified, sampled: receiptFiles.length, succeeded, failed, skipped };
	} catch {
		return { stateModified, sampled: 0, succeeded: 0, failed: 0, skipped: 0, unavailable: true };
	}
}

export class HostSampler {
	#previous: { total: number; idle: number } | undefined;
	sample() {
		const cores = cpus();
		let idle = 0, total = 0;
		for (const { times } of cores) {
			idle += times.idle;
			total += times.user + times.nice + times.sys + times.idle + times.irq;
		}
		const before = this.#previous;
		this.#previous = { total, idle };
		const delta = before ? total - before.total : 0;
		const busy = before && delta > 0 ? Math.max(0, Math.min(1, 1 - (idle - before.idle) / delta)) : undefined;
		return { cores: cores.length, busy, totalMemory: totalmem(), freeMemory: freemem(), rss: process.memoryUsage.rss() };
	}
}

export interface GpuReading { index: number; busy: number; used: number; total: number }

export function parseGpuOutput(text: string): GpuReading[] {
	return text.trim().split(/\r?\n/u).filter(Boolean).flatMap(line => {
		const parts = line.split(",").map(s => s.trim());
		if (parts.length !== 4 || !parts.every(part => /^\d+$/.test(part))) return [];
		const [index, busy, used, total] = parts.map(Number);
		return busy <= 100 && used <= total && total > 0 ? [{ index, busy, used, total }] : [];
	});
}

export async function gpuSnapshot(signal: AbortSignal): Promise<Source<GpuReading[]>> {
	const command = Bun.which("nvidia-smi");
	if (!command || (process.platform === "win32" && !command.toLowerCase().endsWith(".exe"))) return unset;
	try {
		const child = Bun.spawn([command, "--query-gpu=index,utilization.gpu,memory.used,memory.total", "--format=csv,noheader,nounits"], {
			stdin: "ignore", stdout: "pipe", stderr: "ignore", signal: AbortSignal.any([signal, AbortSignal.timeout(2500)]),
			env: { PATH: process.env.PATH, SystemRoot: process.env.SystemRoot },
		});
		const [code, lines] = await Promise.all([child.exited, new Response(child.stdout).text()]);
		const rows = parseGpuOutput(lines);
		return code === 0 && rows.length ? ready(rows) : unavailable;
	} catch {
		return unavailable;
	}
}
