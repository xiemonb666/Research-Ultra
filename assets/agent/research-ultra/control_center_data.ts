import { Database } from "bun:sqlite";
import { lstat, readFile } from "node:fs/promises";
import { isAbsolute } from "node:path";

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
	input?: number;
	read?: number;
	write?: number;
	output?: number;
	lastMinute: number;
	tokensMinute?: number;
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
		let minuteMeasured = 0, inputMeasured = 0, readMeasured = 0, writeMeasured = 0, outputMeasured = 0;
		let promptInput = 0, promptRead = 0, promptWrite = 0;
		const ttft: number[] = [];
		const recent: number[] = [];
		for (const row of samples) {
			if (row.model !== model) continue;
			recorded++;
			if (row.failed) failed++;
			const { input: normal, read: cached, write: stored, output: completion } = row;
			const prompt = normal !== undefined && cached !== undefined && stored !== undefined;
			const measured = prompt && completion !== undefined;
			if (normal !== undefined) { input += normal; inputMeasured++; }
			if (cached !== undefined) { read += cached; readMeasured++; }
			if (stored !== undefined) { write += stored; writeMeasured++; }
			if (completion !== undefined) { output += completion; outputMeasured++; }
			if (measured) metered++;
			if (now - row.at < MINUTE) {
				lastMinute++;
				if (measured) { tokensMinute += normal + cached + stored + completion; minuteMeasured++; }
			}
			if (prompt) { promptInput += normal; promptRead += cached; promptWrite += stored; }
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
			const ratio = prompt ? cacheShare(normal, cached, stored) : undefined;
			if (ratio !== undefined) recent.push(ratio);
		}
		return { model, recorded, failed, metered, input: inputMeasured ? input : undefined, read: readMeasured ? read : undefined,
			write: writeMeasured ? write : undefined, output: outputMeasured ? output : undefined, lastMinute,
			tokensMinute: minuteMeasured === lastMinute && lastMinute > 0 ? tokensMinute : undefined,
			priced, estimate, cache: cacheShare(promptInput, promptRead, promptWrite), trend: recent.slice(-18),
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

export interface DailyRow {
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

export function withReadOnlyDb<T>(path: string | undefined, query: (db: Database) => T): Source<T> {
	if (!path) return unset;
	if (!isAbsolute(path)) return unavailable;
	try {
		const db = new Database(path, { readonly: true, create: false });
		try {
			db.exec("PRAGMA query_only=ON; PRAGMA busy_timeout=0; PRAGMA trusted_schema=OFF");
			db.exec("BEGIN");
			return ready(query(db));
		} finally {
			db.close(true);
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

