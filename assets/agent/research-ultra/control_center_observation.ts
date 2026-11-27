import { createHash } from "node:crypto";
import { basename, dirname, isAbsolute, relative, resolve, sep } from "node:path";
import { modelName, nonnegative, type ModelName, type Source, withReadOnlyDb } from "./control_center_data";

export const HOUR = 3_600_000;
export const DAY = 24 * HOUR;
const INDEX_LIMIT = 2048;
const TASK_LIMIT = 384;
const SESSION_NAME = /^[\w.-]{1,180}\.jsonl$/;
const EVENT_WORD = /^[a-z][a-z0-9_-]{0,63}$/i;
const TASK_ID = /^[a-z0-9][a-z0-9_-]{0,71}$/;

export type Lane = "main" | "subagent" | "advisor" | "unknown";
export type EventKind = "model" | "agent" | "advisor" | "context" | "memory" | "job" | "task" | "harness" | "science";
export type EventSource = "stats" | "journal" | "ledger" | "registry" | "jobs" | "bank" | "lab" | "receipt" | "project" | "live";
export interface Observation {
	id: string;
	at: number;
	kind: EventKind;
	source: EventSource;
	label: string;
	state: string;
	current?: boolean;
	session?: string;
	agent?: Lane;
	model?: ModelName;
	task?: string;
	link?: string;
	related?: readonly string[];
	details: readonly string[];
}

export function object(value: unknown): Record<string, unknown> | undefined {
	return value !== null && typeof value === "object" && !Array.isArray(value) ? value as Record<string, unknown> : undefined;
}

export function token(value: unknown): string | undefined {
	return typeof value === "string" && EVENT_WORD.test(value) ? value : undefined;
}

export function alias(prefix: string, value: string): string {
	return `${prefix}-${createHash("sha256").update(value).digest("hex").slice(0, 12)}`;
}

export function dateMs(value: unknown): number | undefined {
	if (typeof value !== "string" || value.length > 40) return undefined;
	const result = Date.parse(value);
	return Number.isFinite(result) && result > 0 ? result : undefined;
}

export function projectDirectory(rootFile: string | undefined, sessionsDir: string): string | undefined {
	if (!rootFile || !isAbsolute(rootFile) || !SESSION_NAME.test(basename(rootFile))) return undefined;
	const project = dirname(resolve(rootFile));
	const child = relative(sessionsDir, project);
	return child && child !== ".." && !isAbsolute(child) && !child.includes(sep) ? project : undefined;
}

function belongs(path: string, base: string): boolean {
	const child = relative(base, path);
	return Boolean(child && !isAbsolute(child) && child !== ".." && !child.startsWith(`..${sep}`) && SESSION_NAME.test(basename(child)));
}

export function sessionAlias(file: string): string {
	const path = resolve(file);
	return alias("s", process.platform === "win32" ? path.toLowerCase() : path);
}

export interface IndexedRequest {
	at: number;
	entry: string;
	session: string;
	current: boolean;
	lane: Lane;
	model?: ModelName;
	purpose?: string;
	stop: string;
	input?: number;
	read?: number;
	write?: number;
	output?: number;
	total?: number;
	estimate?: number;
	ttft?: number;
	duration?: number;
}
interface StatsRow {
	session_file: string; entry_id: string; timestamp: number; agent_type: string;
	model: string; provider: string; purpose: string | null; stop_reason: string;
	input: number; read: number; write: number; output: number; total: number;
	cost: number; cost_unpriced: number; ttft: number | null; duration: number | null;
}
export interface RequestIndex {
	requests: IndexedRequest[];
	capped: boolean;
}

const stops = ["stop", "length", "toolUse", "error", "aborted", "content_filter", "pause", "cancelled"];
const purposes = ["job-caption", "job-widget", "task-completion-probe", "task-label", "title", "title-fork", "discarded-turn",
	"recap", "compaction", "cache-warm", "commit", "judgment", "mnemopi", "memory-extraction", "memory-consolidation", "prewalk"];

export function indexedRequests(path: string | undefined, project: string | undefined, rootFile: string | undefined, now: number): Source<RequestIndex> {
	if (!project || !path) return { state: "unset" };
	const folder = basename(project).replace(/^--/, "/").replace(/--/g, "/");
	const children = rootFile?.replace(/\.jsonl$/, "");
	const prefix = `${project}${sep}`;
	return withReadOnlyDb(path, db => {
		const rows = db.query<StatsRow, [string, number, number, string, string, number]>(`
			SELECT session_file,entry_id,timestamp,agent_type,model,provider,purpose,stop_reason,
			input_tokens AS input,cache_read_tokens AS read,cache_write_tokens AS write,output_tokens AS output,
			total_tokens AS total,cost_total AS cost,cost_unpriced,ttft,duration FROM messages
			WHERE folder=? AND timestamp BETWEEN ? AND ? AND session_file>=? AND session_file<?
			ORDER BY timestamp DESC,id DESC LIMIT ?`).all(folder, now - 7 * DAY, now, prefix, `${project}${String.fromCharCode(sep.charCodeAt(0) + 1)}`, INDEX_LIMIT + 1);
		const requests: IndexedRequest[] = [];
		for (const row of rows.slice(0, INDEX_LIMIT)) {
			if (row.timestamp < now - 7 * DAY || row.timestamp > now || !isAbsolute(row.session_file) || !belongs(row.session_file, project)) continue;
			const session = sessionAlias(row.session_file);
			const lane = row.agent_type === "main" || row.agent_type === "advisor" || row.agent_type === "subagent" ? row.agent_type : "unknown";
			const basePurpose = row.purpose?.split(":", 1)[0];
			requests.push({ at: row.timestamp, entry: alias("e", row.entry_id), session,
				current: row.session_file === rootFile || Boolean(children && belongs(row.session_file, children)), lane,
				model: modelName(row.provider, row.model),
				purpose: row.purpose !== null ? basePurpose && purposes.includes(basePurpose) ? basePurpose : "other side call" : undefined,
				stop: stops.includes(row.stop_reason) ? row.stop_reason : "unknown",
				input: nonnegative(row.input), read: nonnegative(row.read), write: nonnegative(row.write), output: nonnegative(row.output),
				total: nonnegative(row.total), estimate: row.cost_unpriced === 0 ? nonnegative(row.cost) : undefined,
				ttft: nonnegative(row.ttft), duration: nonnegative(row.duration) });
		}
		return { requests, capped: rows.length > INDEX_LIMIT };
	});
}

export function requestObservation(row: IndexedRequest, source: "stats" | "journal" = "stats"): Observation {
	const prompt = (row.input ?? 0) + (row.read ?? 0) + (row.write ?? 0);
	return { id: `${row.session}:${row.entry}`, at: row.at, kind: "model", source,
		label: `${row.model ?? "Other model"} · ${row.purpose ?? "primary"}`, state: row.stop,
		session: row.session, current: row.current, agent: row.lane, model: row.model, link: `${row.session}:${row.entry}`,
		details: [`Ordinary ${row.input ?? "—"} · cache read ${row.read ?? "—"} · write ${row.write ?? "—"} · output ${row.output ?? "—"}`,
			`Provider total ${row.total ?? "—"} · cache read ${prompt > 0 ? (100 * (row.read ?? 0) / prompt).toFixed(1) + "%" : "—"}`,
			`TTFT ${row.ttft ?? "—"} ms · wall ${row.duration ?? "—"} ms`,
			`OMP estimate ${row.estimate === undefined ? "unavailable" : `$${row.estimate.toFixed(5)}`} · not a billed receipt`], };
}

const ledgerEvents = ["registered", "approved", "approval_withdrawn", "admitted", "spawned", "blocked", "external_adopted",
	"gate_attested", "gate_revoked", "succeeded", "failed", "timed_out", "timeout", "interrupted", "uncertain", "launch_failed",
	"recovered_without_replay", "supervisor_started", "supervisor_stopped", "queued", "fenced", "cancelled"];
const reasonClass = (value: unknown) => typeof value !== "string" ? "unrecorded" : /^gpu\b/i.test(value) ? "GPU" : /^cpu\b/i.test(value) ? "CPU"
	: /ram|memory/i.test(value) ? "RAM" : /dependency|prerequisite|gate/i.test(value) ? "dependency / gate"
		: /approval|approv/i.test(value) ? "approval" : /resource|budget|reservation/i.test(value) ? "resource / reservation" : "other (see ledger)";

export interface EventSlice { events: Observation[]; capped: boolean }
export function taskEvents(path: string): Source<EventSlice> {
	return withReadOnlyDb(path, db => {
		if (db.query<{ user_version: number }, []>("PRAGMA user_version").get()?.user_version !== 1) throw new Error("task schema");
		const rows = db.query<{ seq: number; at: number; task: string | null; name: string; data: string | null }, [number]>(`
			SELECT seq,at,task,name,CASE WHEN length(data)<=8192 THEN data END AS data FROM events ORDER BY seq DESC LIMIT ?`).all(TASK_LIMIT + 1);
		const events: Observation[] = [];
		for (const row of rows.slice(0, TASK_LIMIT)) {
			if (!ledgerEvents.includes(row.name) || !Number.isFinite(row.at) || row.at <= 0) continue;
			const task = row.task && TASK_ID.test(row.task) ? row.task : undefined;
			let data: Record<string, unknown> | undefined;
			try { data = row.data ? object(JSON.parse(row.data)) : undefined; } catch { /* Do not surface malformed bytes. */ }
			const details = [`Ledger sequence ${row.seq}`];
			if (data?.reason) details.push(`Wait / failure class: ${reasonClass(data.reason)}`);
			if (["acceptance", "decision", "evidence", "authorization"].includes(data?.kind as string)) details.push(`Gate: ${data!.kind}`);
			if (["critical", "serial", "fifo"].includes(data?.policy as string)) details.push(`Policy: ${data!.policy}`);
			for (const key of ["wait_s", "elapsed_s", "wall_s"] as const) {
				const seconds = nonnegative(data?.[key]);
				if (seconds !== undefined) details.push(`${key}: ${seconds}s`);
			}
			if (typeof data?.exit_code === "number" && Number.isInteger(data.exit_code)) details.push(`Exit: ${data.exit_code}`);
			const job = typeof data?.native_job === "string" ? alias("job", data.native_job) : undefined;
			events.push({ id: `t:${row.seq}`, at: row.at * 1000, kind: row.name.startsWith("gate_") ? "science" : "task",
				source: "ledger", label: task ?? "Project scheduler", state: row.name, task, link: job, details });
		}
		return { events, capped: rows.length > TASK_LIMIT };
	});
}

export interface EventFilter { since: number; currentOnly: boolean; query: string }
const facets = ["kind", "source", "session", "agent", "model", "task", "state", "link", "id"];
export function filterEvents(items: readonly Observation[], filter: EventFilter): Observation[] {
	const tags = filter.query.toLowerCase().trim().split(/\s+/).filter(Boolean).map(word => {
		const colon = word.indexOf(":");
		return colon > 0 && facets.includes(word.slice(0, colon)) ? [word.slice(0, colon), word.slice(colon + 1)] : ["", word];
	});
	return items.filter(item => Number.isFinite(item.at) && item.at <= 8.64e15 && item.at >= filter.since && (!filter.currentOnly || item.current === true) && tags.every(([key, value]) => {
		if (key) {
			if (key === "link" && item.related?.some(id => id.toLowerCase() === value)) return true;
			const field = item[key as keyof Observation];
			return typeof field === "string" && (value === "*" || field.toLowerCase() === value);
		}
		return [item.label, item.state, item.task, item.session, item.link, ...item.details].some(part => part?.toLowerCase().includes(value));
	})).sort((a, b) => (b.at - a.at) || a.id.localeCompare(b.id));
}
