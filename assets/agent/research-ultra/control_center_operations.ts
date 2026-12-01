import { createHash } from "node:crypto";
import { lstat, open, realpath } from "node:fs/promises";
import { isAbsolute, join } from "node:path";
import { type Source, withReadOnlyDb } from "./control_center_data";
import { object, type Observation } from "./control_center_observation";

const KEY = "harness_operational_v1";
const STATES = ["retained", "reused", "no_gain", "rejected"];
const KINDS = ["acceptance", "decision", "evidence"];
const TASK_ID = /^[a-z0-9][a-z0-9_-]{0,71}$/;
const MAX_STATE = 524288;
const LIMIT = 64;
const TASK_STATES = ["queued", "running", "succeeded", "failed", "timeout", "interrupted", "uncertain", "invalid_evidence", "launch_failed"];

export interface OperationalEvidence {
	retained: number;
	reused: number;
	negative: number;
	discarded: number;
	events: Observation[];
}

export interface ReleaseHealth {
	partial: boolean;
	rows: { id: string; at: number; release: string; component: string; phase: string; code: string }[];
}

export async function releaseHealth(path: string): Promise<Source<ReleaseHealth>> {
	try {
		if (!isAbsolute(path) || !(await lstat(path)).isFile() || await realpath(path) !== path) return { state: "unavailable" };
		const file = await open(path, "r");
		let offset: number, data: string;
		try {
			const { size } = await file.stat();
			offset = Math.max(0, size - 65_536);
			const buffer = Buffer.alloc(size - offset);
			const { bytesRead } = await file.read(buffer, 0, buffer.length, offset);
			data = buffer.toString("utf8", 0, bytesRead);
		} finally { await file.close(); }
		const lines = data.split("\n");
		const tail = lines.pop();
		if (offset) lines.shift();
		let partial = Boolean(offset || tail);
		const rows: ReleaseHealth["rows"] = [];
		const seen = new Set<string>();
		const phaseNames = ["detected", "remediated", "recovered"];
		const safeCode = /^[a-z][a-z0-9-]{0,47}$/;
		for (const line of lines.reverse()) {
			let row: Record<string, unknown> | undefined;
			try { if (line.length <= 1024) row = object(JSON.parse(line)); } catch { /* torn line */ }
			if (!row || Object.keys(row).length !== 7 || row.schema !== 1 || typeof row.at !== "number" ||
				!Number.isFinite(row.at) || row.at <= 0 || row.at > 253402300799 ||
				typeof row.id !== "string" || !/^release-health:[a-f0-9]{32}$/.test(row.id) || seen.has(row.id) ||
				typeof row.phase !== "string" || !phaseNames.includes(row.phase) ||
				typeof row.release !== "string" || !/^\d+\.\d+\.\d+(?:-[a-z0-9.-]+)?$/.test(row.release) ||
				typeof row.component !== "string" || !safeCode.test(row.component) || typeof row.code !== "string" || !safeCode.test(row.code)) {
				partial = true;
				continue;
			}
			if (rows.length === 64) { partial = true; break; }
			seen.add(row.id);
			rows.push({ id: row.id, at: row.at, release: row.release, component: row.component, phase: row.phase, code: row.code });
		}
		return { state: "ready", value: { rows, partial } };
	} catch (error) {
		return { state: (error as NodeJS.ErrnoException).code === "ENOENT" ? "unset" : "unavailable" };
	}
}

function reviewGate(value: unknown): string | undefined {
	if (!Array.isArray(value) || value.length !== 2 || typeof value[0] !== "string" || !TASK_ID.test(value[0]) || !KINDS.includes(value[1])) return undefined;
	return `${value[0]}/${value[1]}`;
}

export async function operationalEvidence(cwd: string): Promise<Source<OperationalEvidence>> {
	let path: string, projectScope: string;
	try {
		const root = await realpath(cwd);
		path = join(root, ".ru-tasks", "state.sqlite");
		if (await realpath(path) !== path) return { state: "unavailable" };
		const key = process.platform === "win32" ? root.replaceAll("\\", "/").toLowerCase() : root;
		projectScope = createHash("sha256").update(key).digest("hex");
	} catch (error) {
		return { state: (error as NodeJS.ErrnoException).code === "ENOENT" ? "unset" : "unavailable" };
	}
	return withReadOnlyDb(path, db => {
		const output: OperationalEvidence = { retained: 0, reused: 0, negative: 0, discarded: 0, events: [] };
		if (db.query<{ user_version: number }, []>("PRAGMA user_version").get()?.user_version !== 1) throw new Error("task schema");
		const saved = db.query<{ data: string | null }, [number, string]>(
			"SELECT CASE WHEN length(data)<=? THEN data END AS data FROM settings WHERE key=?").get(MAX_STATE, KEY);
		if (!saved) return output;
		const state = object(JSON.parse(saved.data ?? "null"));
		if (state?.schema !== 1 || state.scope !== projectScope || !Array.isArray(state.trials) || state.trials.length > LIMIT ||
			typeof state.discarded !== "number" || !Number.isSafeInteger(state.discarded) || state.discarded < 0) throw new Error("invalid operational state");
		output.discarded = state.discarded;
		const taskState = db.query<{ state: string; accepted: number }, [string]>(
			"SELECT state,EXISTS(SELECT 1 FROM gates WHERE task=tasks.id AND kind='acceptance') AS accepted FROM tasks WHERE id=?");
		const reference = db.query<{ ok: number }, [number, number, number, string, string]>(`SELECT 1 AS ok FROM events w, events b
			WHERE w.seq=? AND w.at=? AND w.name='supervisor_stopped'
			AND b.seq=? AND b.task=? AND b.name='blocked' AND json_extract(b.data,'$.reason')=?`);
		let lastWave = 0;
		for (const value of state.trials) {
			const trial = object(value);
			const outcome = trial?.outcome, target = trial?.target, at = trial?.at, wave = trial?.wave, block = trial?.block;
			const count = trial?.oracle_count;
			if (typeof outcome !== "string" || !STATES.includes(outcome) || typeof target !== "string" || !TASK_ID.test(target) ||
				typeof at !== "number" || !Number.isFinite(at) || at <= 0 || typeof wave !== "number" || !Number.isSafeInteger(wave) || wave <= lastWave ||
				typeof block !== "number" || !Number.isSafeInteger(block) || block <= 0 || wave <= block ||
				typeof count !== "number" || !Number.isInteger(count) || count < 0 || count > 64 ||
				!Array.isArray(trial?.candidate) || trial.candidate.length > 64) throw new Error("invalid operational trial");
			lastWave = wave;
			const baseline = reviewGate(trial.baseline);
			const candidate = trial.candidate.map(reviewGate);
			if (!baseline || candidate.some(gate => gate === undefined)) throw new Error("invalid review gate reference");
			if (outcome !== "rejected" && (!candidate.includes(baseline) || new Set(candidate).size !== count || candidate.length !== count ||
				(count > 1) !== (outcome === "retained" || outcome === "reused"))) throw new Error("inconsistent operational result");
			const [parent, kind] = trial.baseline as [string, string];
			if (!reference.get(wave, at, block, target, `${kind}: ${parent} not signed or revoked`)) throw new Error("unlinked operational trial");
			if (outcome === "retained") output.retained++;
			else if (outcome === "reused") output.reused++;
			else output.negative++;
			const task = taskState.get(target);
			const from = typeof trial.from_task === "string" && TASK_ID.test(trial.from_task) && trial.from_task !== target &&
				typeof trial.from_wave === "number" && Number.isSafeInteger(trial.from_wave) && trial.from_wave > 0 && trial.from_wave < wave
				? `Earlier trial: ${trial.from_task} · wave ${trial.from_wave}` : undefined;
			if (outcome === "reused" && !from) throw new Error("invalid reuse source");
			const result = task && TASK_STATES.includes(task.state) ? task.state : "unknown";
			output.events.push({ id: `op-harness:${wave}`, at: at * 1000, kind: "harness", source: "ledger", label: `Review gates · ${target}`,
				state: outcome, task: target, origin: "native", level: outcome === "retained" ? "benefit" : outcome === "no_gain" ? "verified" : "executed", details: [
					`Wave ${wave} · baseline ledger event ${block}`,
					`Baseline: ${baseline} · candidate: ${candidate.length} review gaps`,
					`Existing gate check: ${count} missing direct review marks`,
					...candidate.map(gate => `${outcome === "reused" ? "Issued review advice" : "Proposed review gap"}: ${gate}`), ...(from ? [from] : []),
					`Current target: ${result} · acceptance mark ${task?.accepted === 1 ? "recorded" : "not recorded"}`,
					"Ledger marks only; advice adoption and evidence integrity were not measured.",
				] });
		}
		return output;
	});
}
