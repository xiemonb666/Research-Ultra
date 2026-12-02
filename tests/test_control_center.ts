import { Database } from "bun:sqlite";
import { afterEach, beforeEach, expect, test } from "bun:test";
import { mkdirSync, mkdtempSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join } from "node:path";
import { indexedHistory, recordedBilling, usageSummary } from "../assets/agent/research-ultra/control_center_data";
import { labEvidence, projectEvidence } from "../assets/agent/research-ultra/control_center_evidence";
import { alias, filterEvents, indexedRequests, requestObservation, sessionAlias, taskEvents, type Observation } from "../assets/agent/research-ultra/control_center_observation";
import { HardwareMonitor } from "../assets/agent/research-ultra/control_center_hardware";
import { journalProjection } from "../assets/agent/research-ultra/control_center_journal";
import type { SessionEntry } from "@oh-my-pi/pi-coding-agent";
import { gpuSection, type GpuView } from "../assets/agent/research-ultra/control_center_gpu";
import { queueBrowser } from "../assets/agent/research-ultra/control_center_queue";
import { eventText, readLanguage, saveLanguage, setLanguage, term, tr } from "../assets/agent/research-ultra/control_center_i18n";
import { linkedProjects, projectScope } from "../assets/agent/research-ultra/control_center_scope";
import { mechanismBrowser } from "../assets/agent/research-ultra/control_center_mechanisms";
import { goalBrowser, type Goal } from "../assets/agent/research-ultra/control_center_goals";
import type { PanelBrowser } from "../assets/agent/research-ultra/control_center_panels";

const now = Date.UTC(2026, 0, 8, 0, 0, 30);
const dirs: string[] = [];
beforeEach(() => setLanguage("en"));
afterEach(() => { for (const dir of dirs.splice(0)) rmSync(dir, { force: true, recursive: true }); });
function privateFile(name: string) {
	const dir = mkdtempSync(join(tmpdir(), "ru-center-test-"));
	dirs.push(dir);
	return join(dir, name);
}

test("goal modes expose scoped actions and evidence without inflating the candidate count", () => {
	const score = { candidate: "mixed", experiment: "probe", task: "probe-task", correct: 8, total: 10,
		accuracy: "4/5", acceptance: "a".repeat(64), artifact: "results/measure.json", sha256: "b".repeat(64) };
	const empty = { registered: 0, queued: 0, running: 0, succeeded: 0, awaitingReview: 0, accepted: 0, scored: 0, blocked: 0, failed: 0 };
	const goal: Goal = { id: "quality", kind: "accuracy", status: "open", revision: 2, activeRevision: 2, title: "Improve accuracy", target: "9/10",
		criterion: "Accuracy ≥ 9/10 under the frozen evaluation protocol.", links: [], completion: null,
		protocol: { metric: "accuracy", cohort: "c".repeat(64) }, development: { best: score }, proposals: [], notes: [], breakthroughs: [], reveals: [],
		candidates: [
			{ id: "mixed", title: "Mixed candidate", best: score, blockers: [],
				funnel: { ...empty, registered: 4, queued: 2, succeeded: 2, awaitingReview: 1, accepted: 1, scored: 1, blocked: 3 },
				experiments: [
					{ id: "probe", mode: "exploration", task: "probe-task", revision: 1, status: "scored", blocker: null, score },
					{ id: "legacy", mode: "investigation", task: "legacy-task", revision: 1, status: "awaiting_scientific_review", blocker: "awaiting scientific review" },
					{ id: "formal", mode: "investigation", task: "formal-task", revision: 2, status: "awaiting_approval", blocker: "awaiting task approval" },
					{ id: "confirm", mode: "confirmation", task: "confirm-task", revision: 2, status: "blocked", blocker: "acceptance: legacy-task not signed or revoked" },
				] },
			{ id: "draft", title: "Draft candidate", nextAction: "Register public plan", blockers: [], funnel: empty, experiments: [],
				pendingTrain: { owner: "lead", nextAction: "Register public plan" } },
		] };
	const root = "goal:quality";
	const rows = goalBrowser({ state: "ready", value: { goals: [goal] } }).rows;
	const row = (id: string) => rows.find(item => item.id === id);
	const detail = (id: string) => row(id)?.detail?.flatMap(section => section.rows.map(item => item.text));
	expect(rows.filter(item => item.parent === root).map(item => item.label)).toEqual([
		"Exploration", "Investigation", "Confirmation", "Pending registration",
	]);
	expect(row(root)?.subtitle).toContain("in validation 2 / 2");
	const exploratory = `${root}:mode:exploration:candidate:mixed`;
	const investigation = `${root}:mode:investigation:candidate:mixed`;
	const confirmation = `${root}:mode:confirmation:candidate:mixed`;
	expect(row(exploratory)?.task).toBe("probe-task");
	expect(detail(`${exploratory}:experiment:probe`)).toContain(`Artifact: ${score.artifact} · SHA-256 ${score.sha256}`);
	expect(detail(`${exploratory}:experiment:probe`)).toContain("Frozen goal: quality@1");
	expect(row(`${root}:mode:investigation`)?.subtitle).toBe("Candidates: 1 · Experiments: 2");
	expect(rows.filter(item => item.parent === investigation).map(item => item.task)).toEqual(["legacy-task", "formal-task"]);
	expect(row(investigation)?.task).toBe("legacy-task");
	expect(detail(investigation)).toContain("Next: Record an independent scientific review");
	expect(detail(confirmation)).toContain("Status: Blocked");
	expect(detail(confirmation)).toContain("Blocker: acceptance: legacy-task not signed or revoked · confirm-task");
	expect(detail(confirmation)).toContain("Next: Open the task and resolve the blocker");
	expect(row(`${confirmation}:experiment:confirm`)).toMatchObject({ parent: confirmation, task: "confirm-task" });
	expect(detail(`${confirmation}:experiment:confirm`)).toContain("Frozen goal: quality@2");
	expect(detail(`${root}:pending:candidate:draft`)).toContain("Next: Register public plan");
});

test("the deliverable goal shows its criterion, linked task revision and independent proof", () => {
	const checksum = "a".repeat(64);
	const goal: Goal = { id: "synthesis", kind: "deliverable", status: "complete", revision: 2, activeRevision: 2,
		title: "Synthesize the accounts", criterion: "Compare both accounts and give each uncertainty.", development: {},
		nextAction: "Compare sources", proposals: [], notes: [], breakthroughs: [], reveals: [], candidates: [],
		links: [{ task: "report", title: "Report", goalRevision: 2, taskRevision: 3, currentTaskRevision: 3, state: "succeeded",
			status: "complete", owner: null, assignee: "collaborator" }],
		completion: { task: "report", taskRevision: 3, witness: { kind: "deliverable", sha256: checksum },
			review: { authority: "operator", kind: "acceptance", event: 17, path: "review.json", sha256: checksum }, proof: checksum },
	};
	const [root, linked] = goalBrowser({ state: "ready", value: { goals: [goal] } }).rows;
	expect(root?.subtitle).toBe("Complete · Linked work 1");
	expect(root?.detail?.flatMap(section => section.rows.map(item => item.text))).toContain(`Completion criterion: ${goal.criterion}`);
	expect(root?.detail?.flatMap(section => section.rows.map(item => item.text))).toContain(`review.json · acceptance #17 · SHA-256 ${checksum}`);
	expect(linked).toMatchObject({ parent: "goal:synthesis", task: "report", subtitle: "Complete · report@3 · synthesis@2" });
	expect(linked?.detail?.[0]?.rows.map(item => item.text)).toContain("Assigned to: collaborator");
});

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

test("partial provider rows preserve measured zero without inventing cache denominators", () => {
	const [sol] = usageSummary([{ model: "Sol", at: now, input: 0, output: 7, failed: false }], now);
	expect(sol.input).toBe(0);
	expect(sol.output).toBe(7);
	expect(sol.read).toBeUndefined();
	expect(sol.cache).toBeUndefined();
	expect(sol.tokensMinute).toBeUndefined();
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

test("scientific activity excludes startup and scheduler metadata, preserving committed actions", () => {
	const timestamp = new Date(now).toISOString();
	const entries = [
		{ id: "selection", timestamp, type: "model_change", model: "pixel/gpt-6.2-sol" },
		{ id: "anchor", timestamp, type: "message", message: { role: "assistant", provider: "pixel", model: "gpt-6.2-sol",
			contextSnapshot: { promptTokens: 100, compactionEpoch: 0 }, content: [] } },
	] as unknown as SessionEntry[];
	const base = { at: now, details: [], level: "executed" } as const;
	const events: Observation[] = [...journalProjection(entries, "session").events,
		{ ...base, id: "registry", kind: "agent", source: "registry", label: "Main registered", agent: "main", state: "running" },
		{ ...base, id: "join", kind: "agent", source: "ledger", label: "Main joined", agent: "main", state: "collaborator_joined" },
		{ ...base, id: "schedule", kind: "task", source: "ledger", label: "fit", task: "fit", state: "registered" },
		{ ...base, id: "plan", kind: "task", source: "journal", label: "Native todo", state: "updated" },
		{ ...base, id: "job", kind: "job", source: "journal", label: "Native async result", state: "completed" },
	];
	const source = { native: "ready", journal: "ready", capped: false, enabled: [true], applicable: [] };
	const browser = () => mechanismBrowser(source, events, now);
	const trend = (view: PanelBrowser) => view.sections.find(section => section.title === "7 UTC days · sampled action records");
	const before = browser();
	expect(before.rows.find(row => row.id === "team")?.subtitle).toBe("Unobserved");
	expect(before.rows.find(row => row.id === "context")?.subtitle).toBe("Unobserved");
	expect(before.rows.find(row => row.id === "team")?.detail?.find(section => section.title === "Coverage")?.rows[0]?.text)
		.toBe("Observed sources unknown · no matching records in this sample.");
	expect(before.rows.find(row => row.id === "context")?.detail?.find(section => section.title === "Coverage")?.rows[0]?.text)
		.toBe("Captured records 1 · journal 1");
	expect(trend(before)?.rows[1]?.text).toEndWith("2026-01-08  0");
	events.push({ ...base, id: "child", kind: "agent", source: "registry", label: "Child registered", agent: "subagent", state: "running" },
		{ ...base, id: "dispatch", kind: "agent", source: "journal", label: "Native task dispatch", state: "dispatch recorded" },
		{ ...base, id: "claim", kind: "task", source: "ledger", label: "rank", task: "rank", state: "research_task_claimed" });
	const after = browser();
	const team = after.rows.find(row => row.id === "team");
	expect(team?.subtitle).toBe("3 sampled action records");
	expect(team?.detail?.find(section => section.title === "Observed stages")?.rows.map(row => row.text)).toContain("Committed operations · 1 record");
	expect(team?.detail?.find(section => section.title === "Coverage")?.rows[0]?.text).toContain("Captured records 3");
	expect(trend(after)?.rows[1]?.text).toEndWith("2026-01-08  3");
	expect(after.rows.find(row => row.timeline === "id:claim")).toMatchObject({ task: "rank" });
});

test("mechanism details attribute decisions, preserve units and report bounded coverage", () => {
	const source = { scope: { state: "ready", value: { id: "project-local", origin: "checkout", root: "unused" } },
		native: "unavailable", journal: "ready", capped: true, enabled: [], applicable: [] } as const;
	const carry: Observation = { id: "carry-1", at: now - 1, kind: "context", source: "journal", label: "Evidence Carry",
		state: "admitted", level: "decision", project: "project-local", details: ["12 admitted bytes · not billed tokens"], raw: ["PRIVATE BODY"] };
	const view = mechanismBrowser(source, [carry, carry, { ...carry, id: "carry-future", at: now + 1, state: "declined" },
		{ ...carry, id: "carry-other", project: "project-other" }], now);
	const subtree = view.rows.find(row => row.id === "context-carry");
	expect(subtree?.detail?.find(section => section.title === "Observed stages")?.rows.map(row => row.text)).toContain("Decisions · 2 records");
	expect(subtree?.detail?.find(section => section.title === "Coverage")?.rows.map(row => row.text)).toContain("Invalid or future timestamps 1 · excluded from time comparisons");
	expect(subtree?.detail?.find(section => section.title === "Coverage")?.rows.map(row => row.text)).toContain("Source caps reached. Coverage outside the sample is unknown.");
	expect(view.rows.find(row => row.timeline === "id:carry-1")?.detail?.[0]?.rows.map(row => row.text)).toContain("12 admitted bytes · not billed tokens");
	expect(view.rows.find(row => row.timeline === "id:carry-future")?.tone).toBe("warning");
	expect(view.rows.find(row => row.timeline === "id:carry-other")).toBeUndefined();
	expect(JSON.stringify(view)).not.toContain("PRIVATE BODY");
	setLanguage("zh-CN");
	const chinese = mechanismBrowser(source, [carry], now);
	expect(chinese.rows.find(row => row.id === "context-carry")?.label).toBe("证据携带与取回");
	expect(chinese.rows.find(row => row.timeline === "id:carry-1")).toBeDefined();
});

test("project discovery requires a declared dev Lab and ignores outside evidence", async () => {
	const root = privateFile("workspace");
	mkdirSync(join(root, "research"), { recursive: true });
	writeFileSync(join(root, "research", "lab.dev.sqlite"), "not a database");
	expect(await labEvidence(root, undefined)).toEqual({ state: "unset" });
	writeFileSync(join(root, "research", "observability.json"), JSON.stringify({ schema: 1, evidence: [
		{ id: "stage", kind: "phase", state: "active", at: new Date(now).toISOString(), path: "research/../../private-canary" },
	] }));
	const evidence = await projectEvidence(root);
	if (evidence.state !== "ready") throw new Error("evidence unavailable");
	expect(evidence.value.events[0]).toMatchObject({ label: "phase · stage", state: "active" });
	expect(JSON.stringify(evidence)).not.toContain("private-canary");
});

test("project discovery stays in the enclosing checkout and requires explicit cross-project selection", async () => {
	const root = privateFile("source");
	const child = join(root, "src", "notebooks");
	mkdirSync(child, { recursive: true });
	mkdirSync(join(root, ".git"));
	const scope = await projectScope(child);
	expect(scope.state === "ready" && scope.value.root).toBe(root);
	const bound = await projectScope(child, root);
	expect(bound.state === "ready" && bound.value.root).toBe(root);
	const nested = join(child, "nested");
	mkdirSync(join(nested, ".git"), { recursive: true });
	const nestedScope = await projectScope(nested);
	expect(nestedScope.state === "ready" && nestedScope.value.root).toBe(nested);
	expect(await projectScope(nested, root)).toEqual({ state: "unavailable" });
	const unbound = privateFile("launcher");
	const belowUnbound = join(unbound, "unrelated");
	mkdirSync(belowUnbound, { recursive: true });
	expect(await projectScope(belowUnbound, unbound)).toEqual({ state: "unavailable" });
	expect(await linkedProjects(root, undefined)).toEqual({ state: "unset" });
	expect(await linkedProjects(root, JSON.stringify(["../other"]))).toEqual({ state: "unavailable" });
});

test("language preference defaults to Chinese and preserves authored values across switches", async () => {
	const preference = privateFile("research-ultra-ui.json");
	const raw = "比较 A／B  Δ-rank";
	const detail = () => tr`Work ${raw}`;
	expect(await readLanguage(preference)).toBe("zh-CN");
	setLanguage("zh-CN");
	expect(tr("Team")).toBe("协作");
	expect(term("recorded")).toBe("已记录");
	expect(eventText("Ledger sequence 71")).toBe("账本序号 71");
	expect(detail()).toContain(raw);
	await saveLanguage(preference, "en");
	setLanguage(await readLanguage(preference));
	expect(tr("Team")).toBe("Team");
	expect(detail()).toBe(`Work ${raw}`);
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
			processes: [{ pid: 3040, used_mib: null, memory_state: "unavailable" }, { pid: 3041, used_mib: null, memory_state: "unavailable" }] } } };
	const rows = gpuSection({ state: "ready", value: sample }, now).rows.map(r => r.text);
	const output = rows.join("\n");
	expect(output).toContain("STALE");
	expect(output).toContain("0% busy · —/49140 MiB used");
	expect(output.match(/WDDM/g)).toHaveLength(1);
	expect(rows).toContain("WDDM 621.24 · per-process VRAM unavailable");
	expect(rows).toContain("PID 3040");
	expect(rows).toContain("PID 3041");
	expect(output).toContain("39158 MiB free");
	expect(output).toContain("not verified empty");

	const device = sample.gpus["gpu-example"]!;
	device.processes!.push({ pid: 3042, used_mib: 0, memory_state: "ok" });
	const mixed = gpuSection({ state: "ready", value: sample }, now).rows.map(r => r.text);
	expect(mixed).toContain("WDDM 621.24 · per-process VRAM unavailable for some PIDs");
	expect(mixed).toContain("PID 3042 · 0 MiB VRAM");
	device.driver_model = "TCC";
	const other = gpuSection({ state: "ready", value: sample }, now).rows.map(r => r.text);
	expect(other).toContain("PID 3040 · VRAM N/A");
	expect(other.some(line => line.includes("WDDM"))).toBe(false);
});

test("an empty managed queue shows live local GPU processes once per PID", () => {
	setLanguage("zh-CN");
	const device: GpuView["gpus"][string] = { index: 0, name: "NVIDIA GPU", driver_model: "WDDM", driver_version: null, pstate: null,
		busy_pct: 98, used_mib: 8000, total_mib: 16000, free_mib: 8000, temperature_c: null, watts: null, power_limit_w: null,
		processes: [{ pid: 3040, used_mib: null, memory_state: "unavailable" }] };
	const sample: GpuView = { gpu_sample: { schema: 1, source: "nvidia-smi", id: "fixture", started_at: now / 1000, max_age_s: 4,
		queries: { device: { state: "ok" }, compute: { state: "ok" } } },
		gpus: { "gpu-first": device, "gpu-second": { ...device, index: 1 } } };
	const output = (at: number) => queueBrowser({ state: "ready", value: { schema: 1, waves: [] } }, at,
		{ title: "Host", rows: [] }, { state: "ready", value: sample }).sections[0]!.rows.map(row => row.text);
	expect(output(now)).toContain("0 运行中 · 0 派发中 · 0 就绪 · 0 受阻 · 0 待核对 · 0 历史");
	expect(output(now)).toContain("本机 NVIDIA GPU 计算进程 1 · g 硬件");
	device.processes!.push({ pid: 17640, used_mib: null, memory_state: "unavailable", state: "idle_context" });
	expect(output(now)).toContain("本机 NVIDIA GPU 计算进程 1 · 桌面上下文 1 · g 硬件");
	const rendered = gpuSection({ state: "ready", value: sample }, now).rows.map(row => row.text);
	expect(rendered).toContain("PID 17640 · 已核实空闲的桌面上下文");
	device.processes!.pop();
	expect(output(now + 4_000)).toContain("本机 NVIDIA GPU 计算进程 采样已过期 · g 硬件");
	sample.gpu_sample.queries.compute.state = "partial";
	expect(output(now)).toContain("本机 NVIDIA GPU 计算进程 ≥1（采样不全） · g 硬件");
});
