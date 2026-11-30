import { expect, test } from "bun:test";
import { setLanguage } from "../assets/agent/research-ultra/control_center_i18n";
import { queueBrowser, withLiveTelemetry, type QueueSnapshot, type QueueWave } from "../assets/agent/research-ultra/control_center_queue";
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
	const browser = queueBrowser({ state: "ready", value: queue([wave(failed, { state: "finished" })]) }, now, { title: "Host", rows: [] }, undefined);
	expect(browser.rows[0]?.label).toContain("[failed]");
	expect(browser.rows[0]?.subtitle?.startsWith("99% 199/200 optimizer steps · train/loss 0 nats/token · validation/nll 0 nats/token · validation/accuracy 0 ratio")).toBe(true);
});
