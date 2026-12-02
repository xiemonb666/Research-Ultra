import { expect, test } from "bun:test";
import { setLanguage } from "../assets/agent/research-ultra/control_center_i18n";
import { queueBrowser, withLiveTelemetry, type QueueFocus, type QueueSnapshot, type QueueWave } from "../assets/agent/research-ultra/control_center_queue";
import { progressRows, taskSections, type TaskRow, type TaskSnapshot } from "../assets/agent/research-ultra/control_center_tasks";

const now = Date.UTC(2026, 0, 8, 0, 0, 30);
const at = now / 1000;
const project = "/work/current";
const base: TaskRow = {
	id: "train", title: "Train", kind: "command", state: "running", parent: null, reason: null, reference: null,
	created: at - 60, started: at - 24, stopped: null, ready: at - 60, exit_code: null,
	demand: { cpu: 1 }, allocation: null, deps: [], attestations: [], artifacts: [], logs: [], receipt: null,
	checkpoint: null, usage: null, telemetry_source: "training", telemetry: null,
};
const observed: NonNullable<TaskRow["telemetry"]> = {
	source: "training", phase: "training", progress: { done: 6, total: 10, unit: "optimizer steps", eta_s: 4 },
	metrics: { "validation/accuracy": { value: 0, unit: "ratio", split: "validation", name: "accuracy", trend: [0] },
		"validation/nll": { value: 0, unit: "nats/token", split: "validation", name: "nll", trend: [0] },
		"train/loss": { value: 0, unit: "nats/token", split: "train", name: "loss", trend: [0] } },
	alerts: [], phases: [], last_event: at - 1, last_step: at - 1, invalid: 0, skipped_windows: 0,
};

function wave(task: TaskRow, data: Partial<QueueWave> = {}): QueueWave {
	return { id: "wave", project, label: "current", owner: null, native_job: null, state: "running", priority: 0,
		at, created: base.created, data: { targets: [task.id], tasks: [task], allocations: [] }, ...data };
}

function ledger(task: TaskRow): TaskSnapshot {
	return { schema: 1, at, scheduler: { state: "running" }, counts: { running: 1 }, capacity: null, observation: {}, tasks: [task] };
}

function queue(waves: QueueWave[]): QueueSnapshot {
	return { schema: 1, waves };
}

function browse(waves: QueueWave[], focus?: QueueFocus, nowMs = now) {
	return queueBrowser({ state: "ready", value: queue(waves) }, nowMs, { title: "Host", rows: [] }, undefined, focus);
}

test("Work joins a live wave only by exact project, task, and process start", () => {
	const snapshot = ledger(base);
	const first = wave({ ...base, telemetry: observed });
	const restarted = ledger({ ...base, started: at - 12 });
	const current = wave({ ...restarted.tasks[0]!, telemetry: { ...observed, progress: { ...observed.progress!, done: 0 } } }, { id: "restarted" });
	const foreign = { ...current, project: "/work/foreign", at: at + 1 };
	expect(withLiveTelemetry(snapshot, queue([first]), project, now)?.tasks[0]?.telemetry).toBe(observed);
	expect(withLiveTelemetry(restarted, queue([first, foreign]), project, now)).toBe(restarted);
	expect(withLiveTelemetry(restarted, queue([first, current, foreign]), project, now)?.tasks[0]?.telemetry?.progress?.done).toBe(0);
	expect(restarted.tasks[0]?.telemetry).toBeNull();
	expect(withLiveTelemetry(ledger({ ...base, started: null }), queue([first]), project, now)?.tasks[0]?.telemetry).toBeNull();
});

test("Work keeps attempt observations scoped to the exact wave and task digest", () => {
	const row = { ...base, digest: "signed-revision", allocation: { resources: { cpu: 1 }, gpus: {}, workstation_job: "owner-wave" } };
	const original = ledger(row);
	const exact = wave({ ...row, telemetry: observed }, { id: "owner-wave" });
	const unmatched = wave({ ...row, digest: "another-revision", telemetry: observed }, { id: "owner-wave", at: at + 1 });
	const foreign = { ...exact, id: "another-wave", at: at + 1 };
	expect(withLiveTelemetry(original, queue([foreign, unmatched]), project, now)).toBe(original);
	expect(withLiveTelemetry(original, queue([foreign, unmatched, exact]), project, now)?.tasks[0]?.telemetry).toBe(observed);
	const unresolved = { ...exact, state: "fenced" as const };
	expect(withLiveTelemetry(original, queue([unresolved]), project, now)?.tasks[0]?.admission?.phase).toBe("reconcile");
});

test("Work and queue show heartbeat stalls, zero metrics, and exact failed progress", () => {
	setLanguage("en");
	const recent = { ...base, telemetry: observed };
	expect(progressRows(recent, now, false).some(row => row.text.includes("Estimated remaining: 4s"))).toBe(true);
	const heartbeat = { ...recent, telemetry: { ...observed, last_step: at - 18 } };
	const work = withLiveTelemetry(ledger(base), queue([wave(heartbeat)]), project, now);
	const workText = taskSections(work, "train", now).flatMap(section => section.rows.map(row => row.text)).join("\n");
	expect(workText).toContain("no fresh step");
	expect(workText).not.toContain("Estimated remaining");
	expect(workText).toContain("Attempt started 2026-01-08T00:00:06.000Z");
	expect(progressRows(base, now, false, "compact")[0]?.text).toBe("Awaiting first telemetry event");
	expect(progressRows({ ...base, telemetry_source: "none" }, now, false, "compact")[0]?.text).toBe("Telemetry disabled");
	expect(progressRows(recent, now, true, "compact")[0]?.text).toContain("stale sample");
	const unknown = { ...recent, telemetry: { ...observed, progress: { ...observed.progress!, total: null, eta_s: null } } };
	expect(progressRows(unknown, now, false, "compact")[0]?.text.startsWith("6 optimizer steps · total unknown")).toBe(true);
	const failed = { ...recent, state: "failed", stopped: at, telemetry: { ...observed,
		progress: { ...observed.progress!, done: 199, total: 200, eta_s: null } } };
	const browser = browse([wave(failed, { state: "finished" })]);
	expect(browser.rows[0]?.label).toContain("[failed]");
	expect(browser.rows[0]?.subtitle?.startsWith("99% 199/200 optimizer steps · train/loss 0 nats/token ▄ · validation/nll 0 nats/token ▄ · validation/accuracy 0 ratio ▄")).toBe(true);
});

test("batch details drill down by wave and task, with the same metric series and exact units", () => {
	setLanguage("en");
	const gpu = "GPU-canonical-fixture";
	const target = { ...base, id: "fit-2", title: "Second fit", ready: at - 28, reason: "waiting for validation output",
		allocation: { resources: { cpu: 1, ram_mib: 256 }, gpus: { [gpu]: { slots: 1, vram_mib: 100 } } },
		telemetry: { ...observed, metrics: {
			"validation/loss": { value: 2, unit: "nats/token", split: "validation", name: "loss", trend: [9, 2] },
			"train/loss": { value: 4, unit: "nats/token", split: "train", name: "loss", trend: [10, 3, 4] },
			"validation/top1": { value: .75, unit: "ratio", split: "validation", name: "top1", trend: [.25, .5, .75] },
			"validation/top1 [%]": { value: 75, unit: "%", split: "validation", name: "top1", trend: [25, 50, 75] },
			"train/custom": { value: 0, unit: "samples/s", split: "train", name: "custom", trend: [0, 0] },
		} } };
	const here = wave(target, { data: { targets: [target.id], tasks: [target, { ...base, id: "neighbor", telemetry: null }], allocations: [] } });
	const elsewhere = wave({ ...target, started: at - 12, telemetry: observed }, { id: "foreign", project: "/other", at: at + 1 });
	const list = browse([here, elsewhere]);
	const batch = browse([here, elsewhere], { wave: here.id });
	expect(batch.rows.map(row => row.queue)).toEqual([{ wave: here.id, task: target.id }, { wave: here.id, task: "neighbor" }]);
	const detail = browse([here, elsewhere], { wave: here.id, task: target.id });
	const text = detail.sections.flatMap(section => [section.title, ...section.rows.map(row => row.text)]).join("\n");
	for (const series of ["train/loss 4 nats/token █▁▂", "validation/top1 0.75 ratio ▁▅█"]) {
		expect(list.rows[0]?.subtitle).toContain(series);
		expect(batch.rows[0]?.subtitle).toContain(series);
		expect(text).toContain(series);
	}
	expect(detail.rows).toHaveLength(0);
	expect(text).toContain("b / Esc Back to batch");
	expect(text).toContain("Attempt started 2026-01-08T00:00:06.000Z");
	expect(text).toContain("Ready wait 4s");
	expect(text).toContain("Reason · waiting for validation output");
	expect(text).toContain("Recorded allocation · cpu 1 · ram_mib 256");
	expect(text).toContain(`${gpu} · 100 MiB · 1 slot(s)`);
	expect(text).toContain("validation/loss 2 nats/token █▁ · window min/max 2 / 9 nats/token");
	expect(text).toContain("validation/top1 75 % ▁▅█ · window min/max 25 / 75 %");
	expect(text).toContain("train/custom 0 samples/s ▄▄ · window min/max 0 / 0 samples/s");
	expect(text).not.toContain("validation/nll");
	expect(browse([elsewhere], { wave: here.id, task: target.id }).sections[0]?.rows[0]?.text).toContain("Batch no longer");
});

test("the live marker tracks only fresh active attempts and leaves measured progress alone", () => {
	setLanguage("en");
	const task = { ...base, telemetry: observed };
	const running = wave(task);
	const before = browse([running]).rows[0]?.subtitle;
	const ticked = browse([running], undefined, now + 1000).rows[0]?.subtitle;
	const marker = /^[◐◓◑◒] · /;
	expect(before).toMatch(marker);
	expect(ticked).toMatch(marker);
	expect(ticked).not.toBe(before);
	expect(before?.replace(marker, "")).toStartWith("60% 6/10 optimizer steps · train/loss 0 nats/token");
	expect(ticked?.replace(marker, "")).toStartWith("60% 6/10 optimizer steps · train/loss 0 nats/token");
	expect(before).toContain("24s · local CLI");
	expect(ticked).toContain("25s · local CLI");
	expect(browse([running]).rows[0]?.subtitle).toBe(before);
	const stale = { ...running, at: at - 5 };
	expect(browse([stale]).rows[0]?.subtitle).toContain("stale sample");
	expect(browse([stale]).rows[0]?.subtitle).not.toMatch(marker);
	const stalled = wave({ ...task, telemetry: { ...observed, last_step: at - 15 } });
	expect(browse([stalled]).rows[0]?.subtitle).toContain("no fresh step");
	expect(browse([stalled]).rows[0]?.subtitle).not.toMatch(marker);
	const done = wave({ ...task, state: "succeeded", stopped: at }, { state: "finished" });
	expect(browse([done]).rows[0]?.subtitle).not.toMatch(marker);
	expect(browse([done], undefined, now + 1000).rows[0]?.subtitle).toBe(browse([done]).rows[0]?.subtitle);
});

test("only fresh waves with pending dispatch expose queue controls and only waiting waves can withdraw", () => {
	setLanguage("en");
	const running = wave(base);
	const next: TaskRow = { ...base, id: "next", title: "Next", started: null, state: "queued", reason: "serial policy",
		admission: { phase: "ready", reason: { code: "serial", message: "serial policy" } } };
	const pending = wave(base, { id: "pending", data: { ...running.data, tasks: [base, next], next_task: next.id } });
	const queued = wave({ ...base, started: null, state: "queued" }, { id: "waiting", state: "waiting", priority: 17 });
	const stale = { ...queued, id: "stale", at: at - 6 };
	const browser = browse([queued, running, stale, pending]);
	const byId = new Map(browser.rows.map(row => [row.id, row]));
	const waiting = byId.get(`queue:${queued.id}:${base.id}`);
	const expired = byId.get(`queue:${stale.id}:${base.id}`);
	const nextRow = byId.get(`queue:${pending.id}:${next.id}`);
	expect(waiting?.queue?.pending).toEqual({ rank: 1, priority: 17, canWithdraw: true });
	expect(expired?.label).toContain("[needs reconciliation]");
	expect(expired?.queue?.pending).toBeUndefined();
	expect(nextRow?.label).toContain("[ready] Next · CPU · #3");
	expect(nextRow?.queue?.pending).toEqual({ rank: 3, priority: 0, canWithdraw: false });
	expect(byId.get(`queue:${pending.id}:${base.id}`)?.queue?.pending).toBeUndefined();
	expect(byId.get(`queue:${running.id}:${base.id}`)?.queue?.pending).toBeUndefined();
});

test("one batch shows started, reserved, ready, and blocked tasks with exact first-screen causes", () => {
	setLanguage("en");
	const gpu = "GPU-physical-probe";
	const reserved: TaskRow = { ...base, id: "reserved", title: "Decode", started: null,
		gpu_request: { count: 1, vram_mib: 64, devices: [gpu] },
		allocation: { resources: { cpu: 1 }, gpus: { [gpu]: { index: 3, slots: 1, vram_mib: 64 } } } };
	const ready: TaskRow = { ...base, id: "next", title: "Next", state: "queued", started: null, reason: "serial policy",
		admission: { phase: "ready", reason: { code: "serial", message: "serial policy" } } };
	const dependency: TaskRow = { ...ready, id: "audit", title: "Audit", reason: "acceptance: train not signed or revoked",
		admission: { phase: "blocked", reason: { code: "dependency", message: "acceptance: train not signed or revoked", task: "train", require: "acceptance" } } };
	const waitingGpu: TaskRow = { ...ready, id: "queued-gpu", title: "GPU follow-up", gpu_request: reserved.gpu_request,
		admission: { phase: "blocked", reason: { code: "gpu_telemetry", message: "GPU: awaiting fresh verified device telemetry", pools: [gpu] },
			observation: { at, gpu_sample: "old-reading", gpu_state: "stale" } } };
	const mixed = wave(base, { id: "mixed", owner: "lab-session", data: {
		targets: [base.id, reserved.id, ready.id, dependency.id, waitingGpu.id], allocations: [reserved.allocation!],
		next_task: ready.id, tasks: [waitingGpu, reserved, ready, dependency, base],
	} });
	const lost = wave({ ...base, id: "lost", title: "Lost" }, { id: "fenced", state: "fenced" });
	const rows = browse([mixed, lost]).rows;
	expect(rows.map(row => row.task)).toEqual(["train", "reserved", "next", "queued-gpu", "audit", "lost"]);
	expect(rows[0]?.label).toContain("[running] Train · CPU");
	expect(rows[1]?.label).toContain("[dispatching] Decode · GPU 3");
	expect(rows[1]?.subtitle).toStartWith("Resources reserved; waiting for process start");
	expect(rows[1]?.subtitle).not.toContain("telemetry");
	expect(rows[2]?.subtitle).toStartWith("serial policy · ready wait");
	expect(rows[3]?.subtitle).toStartWith("GPU sample expired");
	expect(rows[3]?.search).toContain(gpu);
	expect(rows[4]?.subtitle).toStartWith("acceptance: train not signed or revoked");
	expect(rows[4]?.search).toContain("lab-session");
	expect(rows[5]?.label).toContain("[needs reconciliation] Lost");
	const detail = browse([mixed, lost], { wave: mixed.id, task: dependency.id });
	expect(detail.sections.flatMap(section => section.rows.map(row => row.text))).toContain("Related task · train [acceptance]");
	const work = taskSections({ ...ledger(base), tasks: [base, ready, dependency, waitingGpu] }, waitingGpu.id, now);
	expect(work[0]?.rows.find(row => row.text.includes(waitingGpu.id))?.text).toContain("[blocked] · GPU · GPU sample expired");
});
