import { lstat, open, realpath } from "node:fs/promises";
import { dirname, join } from "node:path";
import { indexedHistory, withReadOnlyDb } from "./control_center_data";
import { indexedRequests, ledgerScope, taskEvents } from "./control_center_observation";
import { labEvidence, memoryEvidence, projectEvidence } from "./control_center_evidence";
import { operationalEvidence } from "./control_center_operations";
import { nativeEvidence } from "./control_center_native";
import { researchEvidence } from "./control_center_research";
import { linkedProjects, projectScope } from "./control_center_scope";
import { knowledgeEvidence } from "./control_center_knowledge";

export type DiskKind = "history" | "requests" | "lab" | "operations" | "project" | "memory" | "ledger" | "tasks" | "scope" | "research" | "native" | "linked" | "knowledge";
export interface DiskRequest { id: number; kind: DiskKind; path: string; now: number; scope?: string; rootFile?: string; session?: string }

const MAX_VIEW = 4 * 1024 * 1024;
let previous: { path: string; fingerprint: string } | undefined;

async function tasks(path: string) {
	const stat = await lstat(path, { bigint: true });
	if (!stat.isFile() || stat.size > MAX_VIEW) return { state: "unavailable" };
	const root = dirname(dirname(path));
	const ledger = join(root, ".ru-tasks", "state.sqlite");
	const ledgerStat = await lstat(ledger, { bigint: true });
	if (!ledgerStat.isFile() || await realpath(ledger) !== ledger) return { state: "unavailable" };
	const fingerprint = `${stat.mtimeNs}:${stat.ino}:${stat.size}:${ledgerStat.ino}`;
	if (previous?.path === path && previous.fingerprint === fingerprint) return { state: "same" };
	previous = undefined;
	const authority = withReadOnlyDb(ledger, db => ledgerScope(db, root));
	if (authority.state !== "ready") return { state: "unavailable" };
	const file = await open(path, "r");
	let snapshot;
	try {
		if ((await file.stat()).size > MAX_VIEW) return { state: "unavailable" };
		const bytes = Buffer.alloc(Number(stat.size) + 1);
		const { bytesRead } = await file.read(bytes, 0, bytes.length, 0);
		if (bytesRead !== Number(stat.size)) return { state: "unavailable" };
		snapshot = JSON.parse(bytes.toString("utf8", 0, bytesRead));
	} finally { await file.close(); }
	if (snapshot?.schema !== 1 || !Array.isArray(snapshot.tasks) || snapshot.tasks.length > 512 ||
		snapshot.tasks.some((row: { id?: unknown }) => !row || typeof row.id !== "string")) return { state: "unavailable" };
	if (Boolean(snapshot.collaboration) !== (authority.value === "project")) return { state: "unavailable" };
	previous = { path, fingerprint };
	return { state: "ready", value: snapshot };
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
			case "tasks": value = await realpath(path) === path ? await tasks(path) : { state: "unavailable" }; break;
			case "scope": value = await projectScope(path, scope); break;
			case "research": value = scope && session && await realpath(path) === path ? researchEvidence(path, scope, session, rootFile) : { state: "unavailable" }; break;
			case "native": value = scope ? await nativeEvidence(path, scope, now, rootFile) : { state: "unset" }; break;
			case "linked": value = await linkedProjects(path, scope); break;
			case "knowledge": value = scope ? await knowledgeEvidence(path, scope) : { state: "unset" }; break;
		}
		self.postMessage({ id, value });
	} catch (error) {
		self.postMessage({ id, value: { state: (error as NodeJS.ErrnoException).code === "ENOENT" ? "unset" : "unavailable" } });
	}
};
