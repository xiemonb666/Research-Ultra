import { Database } from "bun:sqlite";
import { lstat, realpath } from "node:fs/promises";
import { dirname, isAbsolute } from "node:path";
import { indexedHistory } from "./control_center_data";
import { indexedRequests, taskEvents } from "./control_center_observation";
import { labEvidence, memoryEvidence, projectEvidence } from "./control_center_evidence";
import { operationalEvidence, releaseHealth } from "./control_center_operations";
import { nativeEvidence } from "./control_center_native";
import { researchEvidence } from "./control_center_research";
import { linkedProjects, projectScope } from "./control_center_scope";
import { knowledgeEvidence } from "./control_center_knowledge";
import type { QueueSnapshot, QueueWave } from "./control_center_queue";
import { projectBehavior, projectDriver, projectGoal, projectTodos } from "./research_project_client";
import type { GoalView } from "./control_center_goals";
import type { BehaviorView } from "./control_center_governance";

export type DiskKind = "history" | "requests" | "lab" | "operations" | "release-health" | "project" | "memory" | "ledger" | "tasks" | "scope" | "research" | "native" | "linked" | "knowledge" | "queue" | "goals" | "behavior";
export interface DiskRequest { id: number; kind: DiskKind; path: string; now: number; scope?: string; rootFile?: string; session?: string }

interface Observed { path: string; inode: bigint; db: Database; stamp?: string; at?: number }
const observed = new Map<string, Observed>();

async function observe(slot: string, path: string) {
	const stat = await lstat(path, { bigint: true }).catch((error: NodeJS.ErrnoException) => {
		if (error.code !== "ENOENT") throw error;
	});
	const prior = observed.get(slot);
	if (!stat || !stat.isFile() || await realpath(path) !== path) {
		prior?.db.close();
		observed.delete(slot);
		if (stat) throw new Error("database unavailable");
		return;
	}
	if (prior?.path === path && prior.inode === stat.ino) return prior;
	prior?.db.close();
	observed.delete(slot);
	const db = new Database(path, { readonly: true, create: false });
	try {
		db.exec("PRAGMA query_only=ON; PRAGMA trusted_schema=OFF; PRAGMA busy_timeout=0");
	} catch (error) { db.close(); throw error; }
	const next = { path, inode: stat.ino, db };
	observed.set(slot, next);
	return next;
}

function databaseVersion(source: Observed) {
	const row = source.db.query<{ data_version: number }, []>("PRAGMA data_version").get();
	if (!row) throw new Error("database version unavailable");
	return `${source.inode}:${row.data_version}`;
}

async function authorityVersion() {
	let stamp = "";
	for (const key of ["OMP_RU_NETWORK_DB", "OMP_RU_KNOWLEDGE_DB", "OMP_RU_ASSETS_DB"] as const) {
		const path = process.env[key];
		if (!path || !isAbsolute(path)) continue;
		const source = await observe(key, path);
		stamp += source === undefined ? "/missing" : `/${databaseVersion(source)}`;
	}
	return stamp;
}

async function tasks(path: string, now: number) {
	const turn = await observe("tasks", path);
	if (!turn) return { state: "unset" };
	const driver = projectDriver(true);
	if (!driver) return { state: "unset" };
	const stamp = databaseVersion(turn) + await authorityVersion();
	if (turn.stamp === stamp && turn.at !== undefined && now - turn.at < 15_000) return { state: "same" };
	turn.stamp = undefined;
	const snapshot = await projectTodos({ ...driver, root: dirname(dirname(path)) }, AbortSignal.timeout(5000));
	if (!snapshot || observed.get("tasks") !== turn || snapshot.schema !== 1 || !Array.isArray(snapshot.tasks) || snapshot.tasks.length > 512) {
		return { state: "unavailable" };
	}
	turn.stamp = stamp;
	turn.at = now;
	return { state: "ready", value: snapshot };
}

async function goals(path: string, now: number) {
	const turn = await observe("goals", path);
	const driver = projectDriver();
	if (!turn || !driver || driver.root !== dirname(dirname(path))) return { state: "unset" };
	const stamp = databaseVersion(turn) + await authorityVersion();
	if (turn.stamp === stamp && turn.at !== undefined && now - turn.at < 15_000) return { state: "same" };
	turn.stamp = undefined;
	const value = await projectGoal<GoalView>(driver, "view", {}, AbortSignal.timeout(5000));
	if (observed.get("goals") !== turn || !Array.isArray(value.goals)) return { state: "unavailable" };
	turn.stamp = stamp;
	turn.at = now;
	return { state: "ready", value };
}

async function behavior(path: string, now: number, session: string | undefined) {
	const turn = await observe("behavior", path);
	const driver = projectDriver();
	if (!turn || !driver || !session || driver.root !== dirname(dirname(path))) return { state: "unset" };
	const stamp = `${databaseVersion(turn)}${await authorityVersion()}/${session}`;
	if (turn.stamp === stamp && turn.at !== undefined && now - turn.at < 15_000) return { state: "same" };
	turn.stamp = undefined;
	const value = await projectBehavior<BehaviorView>(driver, "view", { session }, AbortSignal.timeout(5000));
	if (observed.get("behavior") !== turn || !value.state || !value.effective) return { state: "unavailable" };
	turn.stamp = stamp;
	turn.at = now;
	return { state: "ready", value };
}

async function workstationQueue(path: string) {
	if (!(await lstat(path)).isFile() || await realpath(path) !== path) return { state: "unavailable" };
	const db = new Database(path, { readonly: true, create: false });
	try {
		db.exec("PRAGMA query_only=ON; PRAGMA trusted_schema=OFF; PRAGMA busy_timeout=100");
		const version = db.query<{ user_version: number }, []>("PRAGMA user_version").get()?.user_version;
		if (version === 0) return { state: "unset" };
		if (version !== 1) return { state: "unavailable" };
		const rows = db.query<Omit<QueueWave, "data"> & { data: string }, []>(`SELECT * FROM waves
			WHERE state IN ('waiting','running','fenced') OR id IN (SELECT id FROM waves WHERE state IN ('finished','withdrawn') ORDER BY at DESC LIMIT 12)
			ORDER BY CASE WHEN state IN ('waiting','running') THEN 0 WHEN state='fenced' THEN 1 ELSE 2 END,
			CASE WHEN state IN ('waiting','running') THEN position END, at DESC, id LIMIT 96`).all();
		const waves = rows.map(row => ({ ...row, data: JSON.parse(row.data) }));
		return { state: "ready", value: { schema: 1, waves } satisfies QueueSnapshot };
	} finally { db.close(); }
}

self.onmessage = async ({ data }: MessageEvent<DiskRequest>) => {
	const { id, kind, path, now, scope, rootFile, session } = data;
	try {
		let value;
		switch (kind) {
			case "history": value = indexedHistory(path, now); break;
			case "requests": value = indexedRequests(path, scope, rootFile, now); break;
			case "lab": value = await labEvidence(path, scope); break;
			case "operations": value = await operationalEvidence(path); break;
			case "release-health": value = await releaseHealth(path); break;
			case "project": value = await projectEvidence(path); break;
			case "memory": value = memoryEvidence(path, now); break;
			case "ledger": value = await realpath(path) === path ? taskEvents(path, dirname(dirname(path))) : { state: "unavailable" }; break;
			case "tasks": value = await tasks(path, now); break;
			case "scope": value = await projectScope(path, scope); break;
			case "research": value = scope && session && await realpath(path) === path ? researchEvidence(path, scope, session, rootFile) : { state: "unavailable" }; break;
			case "native": value = scope ? await nativeEvidence(path, scope, now, rootFile) : { state: "unset" }; break;
			case "linked": value = await linkedProjects(path, scope); break;
			case "knowledge": value = scope ? await knowledgeEvidence(path, scope) : { state: "unset" }; break;
			case "queue": value = await workstationQueue(path); break;
			case "goals": value = await goals(path, now); break;
			case "behavior": value = await behavior(path, now, session); break;
		}
		self.postMessage({ id, value });
	} catch (error) {
		self.postMessage({ id, value: { state: (error as NodeJS.ErrnoException).code === "ENOENT" ? "unset" : "unavailable" } });
	}
};
