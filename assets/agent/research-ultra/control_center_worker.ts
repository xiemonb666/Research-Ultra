import { lstat, open } from "node:fs/promises";
import { indexedHistory, labProgress } from "./control_center_data";

const MAX_VIEW = 4 * 1024 * 1024;
let previous: { path: string; fingerprint: string } | undefined;

async function tasks(path: string) {
	const stat = await lstat(path, { bigint: true });
	if (!stat.isFile() || stat.size > MAX_VIEW) return { state: "unavailable" };
	const fingerprint = `${stat.mtimeNs}:${stat.ino}:${stat.size}`;
	if (previous?.path === path && previous.fingerprint === fingerprint) return { state: "same" };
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
	previous = { path, fingerprint };
	return { state: "ready", value: snapshot };
}

self.onmessage = async ({ data }: MessageEvent<{ id: number; kind: "history" | "lab" | "tasks"; path: string; now: number }>) => {
	try {
		const value = data.kind === "history" ? indexedHistory(data.path, data.now)
			: data.kind === "lab" ? labProgress(data.path) : await tasks(data.path);
		self.postMessage({ id: data.id, value });
	} catch {
		self.postMessage({ id: data.id, value: { state: "unavailable" } });
	}
};
