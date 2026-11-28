import type { SessionEntry } from "@oh-my-pi/pi-coding-agent";
import { constants } from "node:fs";
import { lstat, open, opendir, realpath, type FileHandle } from "node:fs/promises";
import { basename, dirname, isAbsolute, join, relative, resolve } from "node:path";
import type { Source } from "./control_center_data";
import { journalProjection } from "./control_center_journal";
import { alias, DAY, object, projectDirectory, sessionAlias, type EventSlice, type Lane } from "./control_center_observation";

const PREFIX_BYTES = 128 * 1024;
const ROOT_BYTES = 2 * 1024 * 1024;
const CHILD_BYTES = 512 * 1024;
const MAX_ENTRIES = 2049;
const MAX_EVENTS = 2048;
const MAX_FILES = 32;
const MAX_NAMES = 384;
const MAX_DEPTH = 8;
const NL = 10;
const TRANSCRIPT = /^[\w.-]{1,180}\.jsonl$/;
const ENTRY_ID = /^[\w-]{1,128}$/;
const ADVISOR = /^__advisor(?:\.[\w-]+)?\.jsonl$/;
const PROTECTED_NAME = /(?:^|[._-])(?:blind|sealed|holdout|falsifier|custodian|evaluator)(?:[._-]|$)/i;
// These are the roles permitted to participate in the ordinary RU project tool scope.
const PROJECT_ROLES = { "research-collaborator": true, "research-challenger": true };
const INIT = Buffer.from('{"type":"session_init",');
const MESSAGE = Buffer.from('{"type":"message",');
const CUSTOM_MESSAGE = Buffer.from('{"type":"custom_message",');
const READ_ONLY = constants.O_RDONLY | (process.platform === "win32" ? 0 : constants.O_NOFOLLOW | constants.O_NONBLOCK);

interface HistoricalJournal {
	events: EventSlice["events"];
	capped: boolean;
	advisor: boolean;
}

function jsonLine(buffer: Buffer, start: number, end: number) {
	try { return object(JSON.parse(buffer.toString("utf8", start, end))); }
	catch { return undefined; }
}

async function readWindow(file: FileHandle, buffer: Buffer, length: number, position: number): Promise<number> {
	let offset = 0;
	while (offset < length) {
		const { bytesRead } = await file.read(buffer, offset, length - offset, position + offset);
		if (!bytesRead) break;
		offset += bytesRead;
	}
	return offset;
}

function allowedPrefix(buffer: Buffer, length: number, lane: Lane, workspace?: string): string | undefined {
	let start = 0, header: string | undefined;
	for (let i = 0; i < 48; i++) {
		const end = buffer.indexOf(NL, start);
		if (end < 0 || end >= length) break;
		if (!header) {
			const record = jsonLine(buffer, start, end);
			start = end + 1;
			if (i === 0 && record?.type === "title") continue;
			if (record?.type !== "session" || !entryId(record.id)) return undefined;
			if (workspace && lane === "main" && (typeof record.cwd !== "string" || !isAbsolute(record.cwd) || relative(workspace, record.cwd) !== "")) return undefined;
			if (lane !== "subagent") return record.id;
			header = record.id;
			continue;
		}
		const row = buffer.subarray(start, end);
		start = end + 1;
		if (row.subarray(0, INIT.length).equals(INIT)) {
			// Unknown roles never reach suffix parsing. Check the serialized role before decoding this record.
			if (!row.includes('"agent":"research-collaborator"') && !row.includes('"agent":"research-challenger"')) return undefined;
			const agent = jsonLine(row, 0, row.length)?.agent;
			return typeof agent === "string" && Object.hasOwn(PROJECT_ROLES, agent) ? header : undefined;
		}
		if (row.subarray(0, MESSAGE.length).equals(MESSAGE) || row.subarray(0, CUSTOM_MESSAGE.length).equals(CUSTOM_MESSAGE)) break;
	}
	return undefined;
}

function entryId(value: unknown): value is string {
	return typeof value === "string" && ENTRY_ID.test(value);
}

function replaySuffix(buffer: Buffer, length: number, offset: number): { branch: SessionEntry[]; capped: boolean } {
	const ordered: SessionEntry[] = [];
	const byId = new Map<string, SessionEntry | undefined>();
	let capped = offset !== 0;
	// The first line can begin before the read window. A partial line is never evidence.
	const floor = offset === 0 ? 0 : buffer.indexOf(NL, 0) + 1;
	if (offset !== 0 && (!floor || floor >= length)) return { branch: [], capped: true };
	let end = buffer[length - 1] === NL ? length - 1 : length;
	while (end > floor && ordered.length < MAX_ENTRIES) {
		const separator = buffer.lastIndexOf(NL, end - 1);
		const start = Math.max(floor, separator + 1);
		const record = jsonLine(buffer, start, end);
		end = separator;
		if (record?.type === "session" || record?.type === "title") continue;
		if (!record || !entryId(record.id) || typeof record.type !== "string" ||
			(record.parentId !== null && !entryId(record.parentId)) ||
			(record.activeLeafId !== undefined && record.activeLeafId !== null && !entryId(record.activeLeafId))) {
			capped = true;
			continue;
		}
		const entry = record as unknown as SessionEntry;
		ordered.push(entry);
		if (byId.has(entry.id)) { byId.set(entry.id, undefined); capped = true; }
		else byId.set(entry.id, entry);
	}
	if (end > floor) capped = true;
	const last = ordered[0];
	let leaf = last?.activeLeafId === undefined ? last?.id : last.activeLeafId;
	// If the recorded cursor is outside this suffix, do not substitute a neighboring leaf.
	if (leaf && !byId.get(leaf) && !capped) {
		leaf = ordered.find(entry => entry.activeLeafId === undefined || entry.activeLeafId === entry.id)?.id;
	}
	const chain = new Set<string>();
	while (leaf) {
		const entry = byId.get(leaf);
		if (!entry || chain.has(leaf)) { capped = true; break; }
		chain.add(leaf);
		if (entry.type === "reset_boundary") break;
		leaf = entry.parentId;
	}
	const branch: SessionEntry[] = [];
	for (let i = ordered.length - 1; i >= 0; i--) {
		const entry = ordered[i]!;
		if (byId.get(entry.id) !== entry) continue;
		// A late native usage record can be written beside the selected branch.
		if (chain.has(entry.id) || (entry.type === "model_usage" && entry.activeLeafId && entry.parentId && chain.has(entry.parentId))) {
			branch.push(entry);
		}
	}
	return { branch, capped };
}

async function journal(file: string, lane: Lane, buffer: Buffer, workspace?: string): Promise<HistoricalJournal | undefined> {
	const before = await lstat(file);
	if (!before.isFile() || before.nlink !== 1 || relative(file, await realpath(file)) !== "") return undefined;
	const handle = await open(file, READ_ONLY);
	try {
		const snapshot = await handle.stat();
		const after = await lstat(file);
		if (!snapshot.isFile() || snapshot.nlink !== 1 || !after.isFile() || after.nlink !== 1 ||
			before.dev !== snapshot.dev || before.ino !== snapshot.ino || after.dev !== snapshot.dev || after.ino !== snapshot.ino ||
			relative(file, await realpath(file)) !== "") return undefined;
		const prefix = await readWindow(handle, buffer, Math.min(snapshot.size, PREFIX_BYTES), 0);
		const nativeId = allowedPrefix(buffer, prefix, lane, workspace);
		if (!nativeId) return undefined;
		const length = Math.min(snapshot.size, lane === "main" ? ROOT_BYTES : CHILD_BYTES);
		const offset = snapshot.size - length;
		const bytes = offset === 0 && length === prefix ? prefix : await readWindow(handle, buffer, length, offset);
		const { branch, capped } = replaySuffix(buffer, bytes, offset);
		const session = sessionAlias(file);
		const advisor = lane === "advisor";
		const actor = lane === "main" ? "Main" : advisor ? "Advisor" : alias("agent", basename(file, ".jsonl"));
		const projection = journalProjection(branch, session, { agent: lane, current: false, actor, actorSession: advisor ? undefined : alias("native", nativeId) });
		return { events: projection.events, capped: capped || projection.capped || bytes !== length, advisor };
	} finally {
		await handle.close();
	}
}

/** Read the exact OMP root supplied by the UI and its explicitly scoped artifacts tree. */
export async function nativeEvidence(rootFile: string, sessionBase: string, now: number, workspace?: string): Promise<Source<EventSlice>> {
	if (!rootFile || !sessionBase) return { state: "unset" };
	if (!Number.isFinite(now) || !isAbsolute(sessionBase) || !projectDirectory(rootFile, sessionBase)) return { state: "unavailable" };
	const root = resolve(rootFile);
	const from = now - 7 * DAY;
	const buffer = Buffer.allocUnsafe(ROOT_BYTES);
	const events: EventSlice["events"] = [];
	let capped = false, journals = 0, files = 0, names = 0;
	function collect(snapshot: HistoricalJournal, currentTree: boolean) {
		journals++;
		capped ||= snapshot.capped;
		for (const event of snapshot.events) if (event.at >= from && event.at <= now) {
			event.tree = currentTree;
			events.push(event);
		}
		if (events.length > MAX_EVENTS) {
			events.sort((a, b) => b.at - a.at || a.id.localeCompare(b.id));
			events.length = MAX_EVENTS;
			capped = true;
		}
	}
	async function descend(owner: string, depth: number) {
		const dir = owner.slice(0, -".jsonl".length);
		try {
			const stat = await lstat(dir);
			if (!stat.isDirectory() || relative(dir, await realpath(dir)) !== "") { capped = true; return; }
			if (depth >= MAX_DEPTH) { capped = true; return; }
			for await (const entry of await opendir(dir)) {
				if (++names > MAX_NAMES || files === MAX_FILES) { capped = true; break; }
				const { name } = entry;
				if (!TRANSCRIPT.test(name) || name.startsWith(".") || name.includes(".bak") || PROTECTED_NAME.test(name)) continue;
				if (!entry.isFile()) { if (entry.isSymbolicLink()) capped = true; continue; }
				files++;
				const path = join(dir, name);
				try {
					const snapshot = await journal(path, ADVISOR.test(name) ? "advisor" : "subagent", buffer);
					if (!snapshot) continue;
					collect(snapshot, true);
					if (!snapshot.advisor) await descend(path, depth + 1);
				} catch { capped = true; }
			}
		} catch (error) {
			if ((error as NodeJS.ErrnoException)?.code !== "ENOENT") capped = true;
		}
	}
	try {
		const snapshot = await journal(root, "main", buffer);
		if (!snapshot) return { state: "unavailable" };
		collect(snapshot, true);
		await descend(root, 0);
	} catch (error) {
		return { state: (error as NodeJS.ErrnoException)?.code === "ENOENT" ? "unset" : "unavailable" };
	}
	if (workspace && isAbsolute(workspace)) {
		try {
			let inspected = 0, opened = 0;
			for await (const entry of await opendir(dirname(root))) {
				if (++inspected > MAX_NAMES || opened === 12) { capped = true; break; }
				if (!entry.isFile() || !TRANSCRIPT.test(entry.name) || PROTECTED_NAME.test(entry.name) || ADVISOR.test(entry.name) || entry.name.startsWith(".")) continue;
				const path = join(dirname(root), entry.name);
				if (path === root) continue;
				const stat = await lstat(path);
				if (stat.mtimeMs < from || stat.mtimeMs > now) continue;
				opened++;
				// The OMP bucket can collide. Verify the recorded checkout before reading its suffix.
				const other = await journal(path, "main", buffer, workspace);
				if (other) collect(other, false);
			}
		} catch { capped = true; }
	}
	events.sort((a, b) => b.at - a.at || a.id.localeCompare(b.id));
	const value = { events, capped, coverage: { scope: "root-and-descendants", from, to: now, journals, historical: true } } as const;
	return { state: "ready", value };
}
