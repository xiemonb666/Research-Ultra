import { Database } from "bun:sqlite";
import { lstat, realpath } from "node:fs/promises";
import { dirname, isAbsolute } from "node:path";
import { indexedHistory } from "./control_center_data";
import { indexedRequests, taskEvents } from "./control_center_observation";
import { labEvidence, memoryEvidence, projectEvidence } from "./control_center_evidence";
import { operationalEvidence } from "./control_center_operations";
import { nativeEvidence } from "./control_center_native";
import { researchEvidence } from "./control_center_research";
import { linkedProjects, projectScope } from "./control_center_scope";
import { knowledgeEvidence } from "./control_center_knowledge";
import type { QueueSnapshot, QueueWave } from "./control_center_queue";

export type DiskKind = "history" | "requests" | "lab" | "operations" | "project" | "memory" | "ledger" | "tasks" | "scope" | "research" | "native" | "linked" | "knowledge" | "queue";
export interface DiskRequest { id: number; kind: DiskKind; path: string; now: number; scope?: string; rootFile?: string; session?: string }

let observed: { path: string; inode: bigint; db: Database; version?: number } | undefined;

async function tasks(path: string) {
	const stat = await lstat(path, { bigint: true });
	if (!stat.isFile() || await realpath(path) !== path) return { state: "unavailable" };
	if (!observed || observed.path !== path || observed.inode !== stat.ino) {
		observed?.db.close();
		observed = undefined;
		const db = new Database(path, { readonly: true, create: false });
		observed = { path, inode: stat.ino, db };
		db.exec("PRAGMA query_only=ON; PRAGMA trusted_schema=OFF; PRAGMA busy_timeout=0");
	}
	const turn = observed;
	const version = turn.db.query<{ data_version: number }, []>("PRAGMA data_version").get()?.data_version;
	if (version === undefined) return { state: "unavailable" };
	if (turn.version === version) return { state: "same" };
	const { OMP_RU_TASK_DRIVER: driver, OMP_RU_TASK_PYTHON: python } = process.env;
	if (!driver || !python || !isAbsolute(driver) || !isAbsolute(python)) return { state: "unset" };
	const root = dirname(dirname(path));
	const child = Bun.spawn([python, "-B", driver, "--project", root, "todo"], {
		cwd: root, stdin: "ignore", stdout: "pipe", stderr: "ignore", signal: AbortSignal.timeout(5000),
		env: { PATH: process.env.PATH, SYSTEMROOT: process.env.SYSTEMROOT, HOME: process.env.HOME,
			USERPROFILE: process.env.USERPROFILE, TEMP: process.env.TEMP, TMP: process.env.TMP,
			OMP_RU_KNOWLEDGE_DB: process.env.OMP_RU_KNOWLEDGE_DB, PYTHONIOENCODING: "utf-8" },
	});
	const [status, stdout] = await Promise.all([child.exited, new Response(child.stdout).text()]);
	if (status !== 0 || stdout.length > 8 * 1024 * 1024 || observed !== turn) return { state: "unavailable" };
	const snapshot = JSON.parse(stdout);
	if (snapshot?.schema !== 1 || !Array.isArray(snapshot.tasks) || snapshot.tasks.length > 512 ||
		snapshot.tasks.some((row: { id?: unknown }) => !row || typeof row.id !== "string")) return { state: "unavailable" };
	turn.version = version;
	return { state: "ready", value: snapshot };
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
			case "project": value = await projectEvidence(path); break;
			case "memory": value = memoryEvidence(path, now); break;
			case "ledger": value = await realpath(path) === path ? taskEvents(path, dirname(dirname(path))) : { state: "unavailable" }; break;
			case "tasks": value = await tasks(path); break;
			case "scope": value = await projectScope(path, scope); break;
			case "research": value = scope && session && await realpath(path) === path ? researchEvidence(path, scope, session, rootFile) : { state: "unavailable" }; break;
			case "native": value = scope ? await nativeEvidence(path, scope, now, rootFile) : { state: "unset" }; break;
			case "linked": value = await linkedProjects(path, scope); break;
			case "knowledge": value = scope ? await knowledgeEvidence(path, scope) : { state: "unset" }; break;
			case "queue": value = await workstationQueue(path); break;
		}
		self.postMessage({ id, value });
	} catch (error) {
		self.postMessage({ id, value: { state: (error as NodeJS.ErrnoException).code === "ENOENT" ? "unset" : "unavailable" } });
	}
};
