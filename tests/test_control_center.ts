import { Database } from "bun:sqlite";
import { afterEach, expect, test } from "bun:test";
import { mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { indexedHistory, labProgress, recordedBilling, usageSummary } from "../assets/agent/research-ultra/control_center_data";
import { gpuSection, type GpuView } from "../assets/agent/research-ultra/control_center_gpu";

const now = Date.UTC(2026, 0, 8, 0, 0, 30);
const dirs: string[] = [];
afterEach(() => { for (const dir of dirs.splice(0)) rmSync(dir, { force: true, recursive: true }); });
function privateFile(name: string) {
	const dir = mkdtempSync(join(tmpdir(), "ru-center-test-"));
	dirs.push(dir);
	return join(dir, name);
}

test("usage uses whole prompt denominator and omits missing latency and pricing", () => {
	const [sol, astra] = usageSummary([
		{ model: "Sol", at: now - 1000, input: 40, read: 50, write: 10, output: 20, ttft: 200, duration: 700, estimate: 0.004, failed: false },
		{ model: "Sol", at: now - 61_000, failed: true, estimate: 0 },
	], now);
	expect(sol).toMatchObject({ recorded: 2, failed: 1, lastMinute: 1, tokensMinute: 120, cache: 0.5, ttftN: 1,
		ttftMedian: 200, ttftP95: 200, generationRate: 40, priced: 1, estimate: 0.004 });
	expect(astra.cache).toBeUndefined();
	expect(astra.ttftMedian).toBeUndefined();
});

test("history selects only indexed Pixel records in the seven UTC days", () => {
	const path = privateFile("stats.db");
	const db = new Database(path, { create: true });
	try {
		db.exec(`CREATE TABLE messages(timestamp INTEGER,provider TEXT,model TEXT,input_tokens INTEGER,cache_read_tokens INTEGER,
			cache_write_tokens INTEGER,output_tokens INTEGER,cost_total REAL,cost_unpriced INTEGER)`);
		const insert = db.query("INSERT INTO messages VALUES(?,?,'gpt-6.2-sol',40,50,10,15,.025,0)");
		insert.run(now - 1000, "pixel");
		insert.run(now - 2000, "other");
		insert.run(now - 7 * 86400000, "pixel");
		insert.run(now + 1, "pixel");
	} finally { db.close(); }
	const result = indexedHistory(path, now);
	expect(result.state).toBe("ready");
	if (result.state !== "ready") throw new Error("indexed fixture unavailable");
	expect(result.value.rows).toEqual([{ day: Math.floor(now / 86400000), model: "gpt-6.2-sol", records: 1,
		input: 40, read: 50, write: 10, output: 15, estimate: 0.025, unpriced: 0 }]);
	expect(indexedHistory(join(path, "missing.db"), now).state).toBe("unavailable");
});

test("Lab projections exclude holdout rows and lessons from incomplete comparisons", () => {
	const path = privateFile("lab.db");
	const db = new Database(path, { create: true });
	try {
		db.exec(`PRAGMA user_version=1;
			CREATE TABLE suites(id,split); INSERT INTO suites VALUES(1,'dev'),(2,'holdout');
			CREATE TABLE contrasts(id,suite,status); INSERT INTO contrasts VALUES(1,1,'complete'),(2,1,'incomplete'),(3,2,'complete');
			CREATE TABLE experience(contrast); INSERT INTO experience VALUES(1),(2),(3);
			CREATE TABLE stable(model,revision); INSERT INTO stable VALUES('sol',2)`);
	} finally { db.close(); }
	expect(labProgress(path)).toEqual({ state: "ready", value: { complete: 1, incomplete: 1, running: 0,
		lessons: 1, stable: [{ model: "sol", revision: 2 }] } });
});

test("billing only projects known quota on the recorded source", async () => {
	const path = privateFile("charges.json");
	writeFileSync(path, JSON.stringify({ source: "pixel-api-log-token", models: {
		"gpt-6.2-astra": { receipts: 2, gross_quota: 600_000, gross_usd_equivalent: 999, raw: "private marker" },
		unexpected: { receipts: 2, gross_quota: 900_000 },
	} }));
	const report = await recordedBilling(path);
	expect(report.state).toBe("ready");
	if (report.state !== "ready") throw new Error("billing fixture unavailable");
	expect(report.value.rows).toEqual([{ model: "Astra", receipts: 2, usd: 1.2 }]);
	writeFileSync(path, JSON.stringify({ source: "estimate", models: {} }));
	expect((await recordedBilling(path)).state).toBe("unavailable");
});

test("GPU cards keep measured zero and visible PIDs while marking stale or unknown fields", () => {
	const sample: GpuView = { gpu_sample: { schema: 1, source: "nvidia-smi", id: "fixture", started_at: now / 1000 - 5, max_age_s: 4,
		queries: { device: { state: "ok" }, compute: { state: "partial", exit_code: 0 } } },
		gpus: { "gpu-example": { index: 0, name: "NVIDIA GPU", driver_model: "WDDM", driver_version: "621.24", pstate: "P0",
			busy_pct: 0, used_mib: null, total_mib: 49140, free_mib: 39158, temperature_c: 46, watts: 344, power_limit_w: 450,
			processes: [{ pid: 3040, used_mib: null, memory_state: "unavailable" }] } } };
	const output = gpuSection({ state: "ready", value: sample }, now).rows.map(r => r.text).join("\n");
	expect(output).toContain("STALE");
	expect(output).toContain("0% busy · —/49140 MiB used");
	expect(output).toContain("PID 3040 · VRAM N/A");
	expect(output).toContain("not verified empty");
});
