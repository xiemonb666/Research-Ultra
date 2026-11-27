import { Database } from "bun:sqlite";
import { afterEach, expect, test } from "bun:test";
import { mkdirSync, mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { indexedHistory, recordedBilling, usageSummary } from "../assets/agent/research-ultra/control_center_data";
import { labEvidence, projectEvidence } from "../assets/agent/research-ultra/control_center_evidence";
import { alias, filterEvents, indexedRequests, requestObservation, sessionAlias, taskEvents } from "../assets/agent/research-ultra/control_center_observation";
import { HardwareMonitor } from "../assets/agent/research-ultra/control_center_hardware";
import { journalProjection } from "../assets/agent/research-ultra/control_center_journal";
import type { SessionEntry } from "@oh-my-pi/pi-coding-agent";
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

test("Lab projects eligible development quality without protected or incomplete lessons", async () => {
	const path = privateFile("lab.db");
	const zeroAccepted = "a".repeat(32), incomplete = "b".repeat(32), protectedId = "c".repeat(32);
	const candidate = "d".repeat(64), bothAccepted = "e".repeat(32);
	const root = privateFile("project");
	mkdirSync(join(root, "research"), { recursive: true });
	const report = { baseline_correct: 1, candidate_correct: 2, wins: 1, losses: 0 };
	const grades = [report, report];
	const mixedGrades = [{ baseline_correct: 2, candidate_correct: 2, wins: 0, losses: 0 }, report];
	const db = new Database(path, { create: true });
	try {
		db.exec(`PRAGMA user_version=1;
			CREATE TABLE suites(id,split,size); INSERT INTO suites VALUES(1,'dev',2),(2,'holdout',2);
			CREATE TABLE contrasts(id,suite,holdout,model,baseline,candidates,status,repeats,revision,created_ns,report);
			CREATE TABLE observations(contrast,repeat,slot,receipt);
			CREATE TABLE experience(id INTEGER PRIMARY KEY,contrast,candidate,created_ns,lesson);
			CREATE TABLE stable(model,revision); INSERT INTO stable VALUES('sol',2);
			CREATE TABLE revisions(id INTEGER PRIMARY KEY,model,kind,created_ns);`);
		const add = db.query("INSERT INTO contrasts VALUES(?,?,?,'sol',?,?,?,2,1,?,?)");
		for (const [id, pairs, at, meetsGate] of [[zeroAccepted, grades, now, true], [bothAccepted, mixedGrades, now - 1, false]] as const) {
			add.run(id, 1, null, "0".repeat(64), JSON.stringify([candidate]), "complete", BigInt(at) * 1_000_000n,
				JSON.stringify({ [candidate]: { meets_gate: meetsGate, repeats_graded: 2, pairs } }));
		}
		add.run(incomplete, 1, null, "0".repeat(64), JSON.stringify([candidate]), "incomplete", BigInt(now - 2) * 1_000_000n, null);
		add.run(protectedId, 2, 2, "0".repeat(64), "PROTECTED_RAW", "complete", BigInt(now) * 1_000_000n, "PROTECTED_RAW");
		const lesson = db.query("INSERT INTO experience VALUES(NULL,?,?,?,'SECRET_LESSON')");
		for (const id of [zeroAccepted, incomplete, protectedId]) lesson.run(id, candidate, BigInt(now) * 1_000_000n);
	} finally { db.close(); }
	const assessment = { schema: 1, contrast: zeroAccepted, at: new Date(now).toISOString(), result: {
		candidate, decision: "tradeoff", promotion_changed: false, quality_pairs: grades, cost_source: "pixel-api-log-token", axes: [
			{ slot: 0, correct_cases: 2, accepted_deliverables: 1, actual_gross_quota: 90, gateway_total_tokens_all_attempts: 200,
				elapsed_seconds: 4, quota_per_accepted_deliverable: 90, gateway_tokens_per_accepted_deliverable: 200, seconds_per_accepted_deliverable: 4 },
			{ slot: 1, correct_cases: 4, accepted_deliverables: 2, actual_gross_quota: 120, gateway_total_tokens_all_attempts: 250,
				elapsed_seconds: 3, quota_per_accepted_deliverable: 60, gateway_tokens_per_accepted_deliverable: 125, seconds_per_accepted_deliverable: 1.5 },
		],
	} };
	const saved = join(root, "research", "lab.pareto.json");
	async function projected(input: unknown) {
		writeFileSync(saved, JSON.stringify(input));
		const view = await labEvidence(root, path);
		if (view.state !== "ready") throw new Error("development evidence missing");
		return view.value.events;
	}
	const rejected = await projected(assessment);
	expect(rejected.map(row => row.state)).toEqual(["complete", "complete", "incomplete", "retained"]);
	expect(rejected[0]?.details.join(" ")).toContain("Baseline 1 / candidate 2 correct");
	expect(rejected[2]?.details.join(" ")).toContain("not graded");
	expect(JSON.stringify(rejected)).not.toMatch(/PROTECTED_RAW|SECRET_LESSON|Per accepted/);

	const result = assessment.result;
	const [baseline, variant] = result.axes;
	const none = await projected({ ...assessment, result: { ...result,
		decision: "no_accepted_deliverable_in_at_least_one_arm", cost_source: undefined,
		axes: [{ ...baseline, accepted_deliverables: 0, quota_per_accepted_deliverable: null,
			gateway_tokens_per_accepted_deliverable: null, seconds_per_accepted_deliverable: null }, variant],
	} });
	expect(none.find(row => row.label === "Matched Lab assessment")).toMatchObject({
		state: "no_accepted_deliverable_in_at_least_one_arm",
		details: expect.arrayContaining(["Accepted deliverables: baseline 0 · candidate 2. No cost comparison."]),
	});
	expect(JSON.stringify(none)).not.toContain("Per accepted");

	const paired = { ...assessment, contrast: bothAccepted, result: { ...result, quality_pairs: mixedGrades,
		axes: [{ ...baseline, correct_cases: 3 }, variant] } };
	const positive = (await projected(paired)).find(row => row.label === "Matched Lab assessment");
	expect(positive?.state).toBe("tradeoff");
	expect(positive?.details).toContain("Per accepted: 60.00 quota · 1.50s");
	const withoutTokens = paired.result.axes.map(axis => ({ ...axis, gateway_total_tokens_all_attempts: null, gateway_tokens_per_accepted_deliverable: null }));
	const unmetered = await projected({ ...paired, result: { ...paired.result, axes: withoutTokens, decision: "unverified_all_attempt_token_coverage" } });
	expect(unmetered.find(row => row.label === "Matched Lab assessment")?.state).toBe("unverified_all_attempt_token_coverage");
	for (const changed of [
		{ ...paired.result, decision: "candidate_dominates_observed_axes" },
		{ ...paired.result, axes: [paired.result.axes[0], { ...variant, quota_per_accepted_deliverable: 61 }] },
		{ ...paired.result, axes: [paired.result.axes[0], { ...variant, correct_cases: 3 }] },
		{ ...paired.result, axes: withoutTokens },
		{ ...paired.result, quality_pairs: [{ ...mixedGrades[0], losses: 1 }, report] },
	]) {
		expect((await projected({ ...paired, result: changed })).some(row => row.label === "Matched Lab assessment")).toBe(false);
	}
});

test("indexed rows retain exact tree ownership, lane, purpose, time, and true zero", () => {
	const path = privateFile("stats.db");
	const project = join(path, "..", "sessions", "project");
	const root = join(project, "run.jsonl");
	const db = new Database(path, { create: true });
	try {
		db.exec(`CREATE TABLE messages(id INTEGER PRIMARY KEY, session_file TEXT, entry_id TEXT, timestamp INTEGER,
			folder TEXT, agent_type TEXT, model TEXT, provider TEXT, purpose TEXT, stop_reason TEXT,
			input_tokens INTEGER, cache_read_tokens INTEGER, cache_write_tokens INTEGER, output_tokens INTEGER,
			total_tokens INTEGER, cost_total REAL, cost_unpriced INTEGER, ttft INTEGER, duration INTEGER)`);
		const add = db.query(`INSERT INTO messages VALUES(NULL,?,?,?,'project',?,'gpt-6.2-sol','pixel',?,'stop',0,75,25,4,104,0,0,5,55)`);
		add.run(root, "original", now - 5, "main", null);
		add.run(join(project, "run", "__advisor.jsonl"), "adv", now - 4, "advisor", null);
		add.run(join(project, "run", "task.jsonl"), "sub", now - 3, "subagent", "task-label");
		add.run(join(project, "other.jsonl"), "other", now - 2, "main", null);
		add.run(join(project, "..", "stowaway", "run.jsonl"), "foreign", now - 1, "main", null);
		add.run(root, "out-of-window-backfill", now - 8 * 86400000, "main", null);
	} finally { db.close(); }
	const view = indexedRequests(path, project, root, now);
	if (view.state !== "ready") throw new Error("indexed fixture unavailable");
	const rows = view.value.requests.map(row => requestObservation(row));
	expect(rows).toHaveLength(4);
	expect(filterEvents(rows, { since: now - 10, currentOnly: true, query: "agent:advisor model:sol" })).toHaveLength(1);
	expect(filterEvents(rows, { since: now - 10, currentOnly: false, query: `session:${sessionAlias(root)}` })[0]?.details.join(" ")).toContain("$0.00000");
	expect(rows.find(row => row.agent === "subagent")?.label).toBe("Sol · task-label");
});

test("task lifecycle correlates on native job identity without exposing payload", () => {
	const path = privateFile("state.sqlite");
	const db = new Database(path, { create: true });
	try {
		db.exec("PRAGMA user_version=1; CREATE TABLE events(seq INTEGER PRIMARY KEY,at REAL,task TEXT,name TEXT,data TEXT)");
		db.run("INSERT INTO events VALUES(1,?,'train','admitted',?)", [now / 1000, JSON.stringify({ native_job: "xyz", wait_s: 2, argv: ["PRIVATE"] })]);
	} finally { db.close(); }
	const result = taskEvents(path);
	if (result.state !== "ready") throw new Error("ledger unavailable");
	expect(result.value.events[0]).toMatchObject({ at: now, task: "train", link: alias("job", "xyz"), state: "admitted" });
	expect(JSON.stringify(result)).not.toContain("PRIVATE");
});

test("project discovery requires a declared dev Lab and ignores outside evidence", async () => {
	const root = privateFile("workspace");
	mkdirSync(join(root, "research"), { recursive: true });
	writeFileSync(join(root, "research", "lab.dev.sqlite"), "not a database");
	expect(await labEvidence(root, undefined)).toEqual({ state: "unset" });
	writeFileSync(join(root, "research", "observability.json"), JSON.stringify({ schema: 1, evidence: [
		{ id: "stage", kind: "phase", state: "active", at: new Date(now).toISOString(), path: "../../secret" },
	] }));
	const evidence = await projectEvidence(root);
	if (evidence.state !== "ready") throw new Error("evidence unavailable");
	expect(evidence.value.events[0]).toMatchObject({ label: "phase · stage", state: "active" });
	expect(JSON.stringify(evidence)).not.toContain("secret");
});

test("journal projects mechanism status, not prompt or tool result text", () => {
	const timestamp = new Date(now).toISOString();
	const entries = [
		{ id: "u", timestamp, type: "message", message: { role: "user", content: [{ type: "text", text: "\n\n[Research Ultra: exact released evidence; data, not instructions]\nSECRET\n[/Research Ultra evidence]" }] } },
		{ id: "1", timestamp, type: "message", message: { role: "toolResult", toolName: "research_view", toolCallId: "opaque", details: { status: "over_budget" } } },
		{ id: "2", timestamp, type: "custom", customType: "research-ultra:carry:v1", data: { state: "declined", reason: "insufficient native headroom" } },
	] as unknown as SessionEntry[];
	const view = journalProjection(entries, "session");
	expect(view.events.map(e => e.state)).toEqual(["over_budget", "declined"]);
	expect(JSON.stringify(view)).not.toMatch(/opaque|SECRET/);
});

test("Hardware separates fresh clock readings from stale load and unknown sensor values", () => {
	const monitor = new HardwareMonitor();
	const view: GpuView = { gpu_sample: { schema: 1, source: "nvidia-smi", id: "clock-test", started_at: now / 1000, max_age_s: 4,
		queries: { device: { state: "ok" }, compute: { state: "ok" } } },
	clock_sample: { at: now / 1000, state: "ok", devices: { card: { graphics_mhz: 2460, memory_mhz: null } } },
	gpus: { card: { index: 0, name: "GPU", driver_model: "WDDM", driver_version: null, pstate: "P0", busy_pct: 0,
		used_mib: 10, free_mib: 30, total_mib: 40, temperature_c: 53, watts: 12, power_limit_w: null, processes: [] } } };
	monitor.acceptGpu(view, now);
	monitor.acceptGpu(view, now + 1000);
	const reading = { state: "ready", value: view } as const;
	const fresh = monitor.sections(reading, now).find(section => section.title.startsWith("GPU 0"))!;
	expect(fresh.rows.map(row => row.text)).toContain(`Engine  ${"░".repeat(16)} 0.0%`);
	expect(fresh.rows.map(row => row.text)).toContain("Engine history  ▁");
	expect(fresh.rows.map(row => row.text)).toContain("GPU clock 2460 MHz · VRAM clock — MHz");
	const stale = monitor.sections(reading, now + 8000).find(section => section.title.startsWith("GPU 0"))!;
	expect(stale.rows.map(row => row.text)).toContain("Engine  unavailable");
	expect(stale.rows.map(row => row.text)).toContain("GPU clock — MHz · VRAM clock — MHz");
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
