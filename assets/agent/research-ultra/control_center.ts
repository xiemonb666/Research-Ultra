import { AgentRegistry, type ExtensionAPI, type ExtensionContext } from "@oh-my-pi/pi-coding-agent";
import { lookup } from "@oh-my-pi/pi-coding-agent/config/registry";
import { sessionFileBelongsToRoot } from "@oh-my-pi/pi-coding-agent/registry/persisted-agents";
import { isLocalAgentSession } from "@oh-my-pi/pi-coding-agent/session/agent-session-handle";
import { getSessionCompactionBoundaries } from "@oh-my-pi/pi-coding-agent/session/context-usage-runtime";
import { UiNode } from "@oh-my-pi/pi-tui";
import { getAgentDir, getStatsDbPath, VERSION } from "@oh-my-pi/pi-utils";
import { resolve } from "node:path";
import {
	cacheShare, gpuSnapshot, HostSampler, indexedHistory, labProgress, modelName, nonnegative,
	projectReceipts, recordedBilling, UsageLog,
} from "./control_center_data";
import { createPanel, textNode, type Frame, type Page, type Row, type Section } from "./control_center_view";

const NS = "research-ultra.center";
const SHORTCUT = "alt+x";
const TICK_MS = 1000;
const DISK_MS = 15_000;
const NUMBER = new Intl.NumberFormat("en-US");
const SPARK = "▁▂▃▄▅▆▇█";
const GIB = 1024 ** 3;
const UNKNOWN = "—";
const effortNames = { off: true, minimal: true, low: true, medium: true, high: true, xhigh: true, max: true, auto: true };
const reductionMethods = { remote: true, snapcompact: true, handoff: true, soft: true, shake: true };
const agentStates = { running: true, idle: true, parked: true, aborted: true };
const advisorStates = { running: true, paused: true, quota_exhausted: true, error: true, no_model: true };
const jobStates = { running: true, completed: true, failed: true, cancelled: true };
const jobTypes = { bash: true, task: true, eval: true };
const noteLevels = ["nit", "concern", "blocker"] as const;

const cell = (value: number | undefined) => value === undefined ? UNKNOWN : NUMBER.format(value);
const percent = (value: number | undefined) => value === undefined ? UNKNOWN : `${(100 * value).toFixed(1)}%`;
const currency = (value: number | undefined) => value === undefined ? UNKNOWN : `$${value.toFixed(4)}`;
const age = (value: number, now: number) => {
	const seconds = Math.max(0, Math.round((now - value) / 1000));
	if (seconds < 60) return `${seconds}s`;
	if (seconds < 3600) return `${Math.floor(seconds / 60)}m`;
	return `${Math.floor(seconds / 3600)}h`;
};
const spark = (values: readonly number[]) => values.length ? values.map(n => SPARK[Math.min(7, Math.max(0, Math.round(n * 7)))]).join("") : UNKNOWN;
const known = (label: string | undefined, choices: Readonly<Record<string, boolean>>) => label && Object.hasOwn(choices, label) ? label : UNKNOWN;
const section = (title: string, lines: (string | Row)[]): Section =>
	({ title, rows: lines.map(line => typeof line === "string" ? { text: line } : line) });

function runContext(ctx: ExtensionContext) {
	return ctx.hasUI && ctx.mode === "tui" && ctx.agent.kind === "main";
}

function notesInBranch(ctx: ExtensionContext) {
	const notes = { nit: 0, concern: 0, blocker: 0 };
	let latest: { method?: string; tokensBefore: number; tokensAfter?: number } | undefined;
	let recallEntries = 0;
	let compactions = 0;
	for (const entry of ctx.sessionManager.getBranch()) {
		if (entry.type === "compaction") {
			compactions++;
			latest = { method: entry.method, tokensBefore: entry.tokensBefore, tokensAfter: entry.tokensAfter };
		} else if (entry.type === "custom_message" && entry.customType === "memory-recall-changes") recallEntries++;
		else if (entry.type === "custom_message" && entry.customType === "advisor") {
			const details = entry.details as { notes?: { severity?: string }[] } | undefined;
			for (const note of Array.isArray(details?.notes) ? details.notes : []) {
				for (const level of noteLevels) if (note?.severity === level) notes[level]++;
			}
		}
	}
	return { notes, latest, recallEntries, compactions };
}

function createReader(ctx: ExtensionContext, pi: ExtensionAPI, usage: UsageLog, release: string, signal: AbortSignal, shortcutConflict: boolean) {
	const registry = AgentRegistry.global();
	const host = new HostSampler();
	const rootFile = ctx.sessionManager.getSessionFile();
	const id = ctx.sessionManager.getSessionId();
	const candidate = registry.get(ctx.agent.id)?.session;
	const owner = candidate?.sessionManager.getSessionId() === id ? candidate : undefined;
	const scopedDb = process.env.OMP_RESEARCH_STATS_DB;
	const useDb = scopedDb && resolve(scopedDb) === resolve(getStatsDbPath()) ? scopedDb : undefined;
	const branch = { at: 0, value: notesInBranch(ctx) };
	const history = { at: 0, value: indexedHistory(undefined, Date.now()) };
	const lab = { at: 0, value: labProgress(undefined) };
	const project = { at: 0, value: undefined as Awaited<Promise<{ stateModified?: number; sampled: number; succeeded: number; failed: number; skipped: number; unavailable?: boolean }>> | undefined };
	const billing = { at: 0, value: undefined as { state: "ready"; value: { rows: { model: string; receipts: number; usd: number }[]; modified: number } } | { state: "unset" | "unavailable" } | undefined };
	const gpu = { at: 0, value: undefined as { state: "ready"; value: { index: number; busy: number; used: number; total: number }[] } | { state: "unset" | "unavailable" } | undefined };
	const jobIds = new Map<string, number>();
	const agentIds = new Map<string, number>();
	let device = host.sample();
	let sampledAt = Date.now();
	let refreshing = 0;
	let refreshCost = 0;
	let refreshPeak = 0;

	function measure<T>(fn: () => T): T {
		const start = performance.now();
		try { return fn(); }
		finally {
			refreshCost = performance.now() - start;
			refreshPeak = Math.max(refreshPeak, refreshCost);
		}
	}

	function refresh(page: Page, force: boolean) {
		if (signal.aborted) return;
		measure(() => {
			const now = Date.now();
			sampledAt = now;
			if (force || now - branch.at >= DISK_MS) {
				branch.at = now;
				branch.value = notesInBranch(ctx);
			}
			if (page === "Work" || page === "Overview") device = host.sample();
			if (page === "Usage" && (force || now - history.at >= DISK_MS)) {
				history.at = now;
				history.value = indexedHistory(useDb, now);
			}
			if (page === "Project" && (force || now - lab.at >= DISK_MS)) {
				lab.at = now;
				lab.value = labProgress(process.env.OMP_RU_LAB_STATE);
			}
			if (page === "Usage" && (force || now - billing.at >= DISK_MS) && (refreshing & 1) === 0) {
				refreshing |= 1;
				billing.at = now;
				void recordedBilling(process.env.OMP_RU_BILLING_FILE).then(value => {
					if (!signal.aborted) billing.value = value;
				}).finally(() => { refreshing &= ~1; });
			}
			if (page === "Project" && (force || now - project.at >= DISK_MS) && (refreshing & 2) === 0) {
				refreshing |= 2;
				project.at = now;
				void projectReceipts(ctx.cwd).then(value => { if (!signal.aborted) project.value = value; })
					.finally(() => { refreshing &= ~2; });
			}
			if (page === "Work" && (force || now - gpu.at >= DISK_MS) && (refreshing & 4) === 0) {
				refreshing |= 4;
				gpu.at = now;
				void gpuSnapshot(signal).then(value => { if (!signal.aborted) gpu.value = value; })
					.finally(() => { refreshing &= ~4; });
			}
		});
	}

	function usageSections(now: number) {
		const summaries = usage.snapshot(now).map(model => section(`${model.model}  /  current session observations`, [
			`${model.recorded} settled · ${model.failed} error/abort · ${model.metered} with tokens`,
			`Tokens  in ${cell(model.input)}  read ${cell(model.read)}  write ${cell(model.write)}  out ${cell(model.output)}`,
			`Prompt read ${percent(model.cache)}  ${spark(model.trend)}`,
			`Last 60s  ${model.lastMinute} records/min  ${cell(model.tokensMinute)} tokens/min`,
			`TTFT p50/p95  ${cell(model.ttftMedian)}/${cell(model.ttftP95)} ms  ·  n=${model.ttftN}`,
			`Completion rate  ${model.generationRate?.toFixed(1) ?? UNKNOWN} tok/s after first item`,
			`OMP estimate  ${currency(model.priced ? model.estimate : undefined)}  ·  priced ${model.priced}/${model.recorded}`,
		]));
		const historical = history.value.state === "ready" ? history.value.value : undefined;
		const historyRows = historical ? ["Sol", "Astra"].map(label => {
			const rows = historical.rows.filter(row => modelName("pixel", row.model) === label);
			const shares = Array.from({ length: 7 }, (_, day) => {
				const row = rows.find(item => item.day === historical.endDay - 6 + day);
				return row ? cacheShare(row.input, row.read, row.write) : undefined;
			});
			const trend = shares.map(value => value === undefined ? "·" : spark([value])).join("");
			const records = rows.reduce((sum, row) => sum + row.records, 0);
			const unpriced = rows.reduce((sum, row) => sum + row.unpriced, 0);
			const cost = rows.reduce((sum, row) => sum + row.estimate, 0);
			return `${label.padEnd(5)}  ${trend}  ${cell(records)} records  ${currency(records > unpriced ? cost : undefined)} est.`;
		}) : ["Indexed history unavailable. Use the selected OMP profile’s stats index."];
		const billed = billing.value;
		const billRows = billed?.state === "ready" ? [
			...billed.value.rows.map(row => `${row.model.padEnd(5)}  ${currency(row.usd)} gross USD equivalent  ·  ${row.receipts} receipts`),
			`Export age ${age(billed.value.modified, now)}  ·  token-scoped coverage`,
		] : [billed?.state === "unavailable" ? "Selected billing export unavailable." : "Pixel gross spend unavailable. Select a saved billing export."];
		return [...summaries,
			section("Historical cache  /  7 UTC days", [...historyRows, historical?.capped ? "Latest 10,000 indexed Pixel records." : "Source: selected profile’s existing stats index."]),
			section("Pixel billing  /  saved receipt export", billRows),
			section("Coverage", ["Settled main-session messages since launch. Retries and side calls can differ.",
				"TTFT uses the provider’s first event. Cache share includes cache-write tokens.",
				...(usage.dropped ? [`${usage.dropped} older observations aged out of the local buffer.`] : [])]),
		];
	}

	function teamSections(now: number) {
		const refs = registry.list().filter(ref => ref.id === ctx.agent.id
			|| Boolean(rootFile && ref.sessionFile && sessionFileBelongsToRoot(ref.sessionFile, rootFile)));
		for (const ref of refs) if (!agentIds.has(ref.id) && ref.id !== ctx.agent.id) agentIds.set(ref.id, agentIds.size + 1);
		const nick = (ref: string | undefined) => ref === ctx.agent.id ? "Main" : ref !== undefined && agentIds.has(ref) ? `#${agentIds.get(ref)}` : UNKNOWN;
		const records = refs.sort((a, b) => Number(b.status === "running") - Number(a.status === "running") || a.createdAt - b.createdAt).map(ref => {
			const m = ref.session?.model;
			const route = modelName(m?.provider, m?.id) ?? UNKNOWN;
			const effort = known(ref.session?.thinkingLevel, effortNames);
			const parent = ref.kind === "main" ? "" : ` ← ${nick(ref.parentId)}`;
			return `${nick(ref.id)}${parent}  ${ref.kind}  ·  ${known(ref.status, agentStates)}  ·  ${route}/${effort}  ·  ${age(ref.lastActivity, now)}`;
		});
		const advisors = owner?.getAdvisorStatusOverview();
		const notes = branch.value.notes;
		return [section(`Agent tree  /  ${refs.length} scoped`, records.length ? records : ["Agent registry unavailable."]),
			section("Advisor  /  runtime and delivered findings", [
				...advisors?.advisors.map((item, index) => `${index + 1}. ${known(item.status, advisorStates)}${item.isPaused ? " (paused)" : ""}`
					+ `  ·  backlog ${item.backlog}  ·  ${item.yielded ? "yielded" : "no yield observed"}`) ?? [],
				...(!advisors?.advisors.length ? [advisors?.configured === false ? "Advisor disabled for this session." : "Advisor runtime unavailable."] : []),
				`Current branch notes  ${notes.nit} nit  ${notes.concern} concern  ${notes.blocker} blocker`,
				"Alt+A Agent Hub  ·  /advisor status",]),
		];
	}

	function workSections(now: number) {
		const jobs = owner?.getAsyncJobTree({ recentLimit: 10 }) ?? ctx.getAsyncJobSnapshot();
		const rows = jobs ? [...jobs.running, ...jobs.recent].map(job => {
			if (!jobIds.has(job.id)) jobIds.set(job.id, jobIds.size + 1);
			return `Job ${jobIds.get(job.id)}  ${known(job.type, jobTypes)}  ·  ${known(job.status, jobStates)}  ·  ${age(job.startTime, job.endTime ?? now)}`;
		}) : [];
		return [section("Host resources", [
			`CPU  ${percent(device.busy)} busy  ·  ${device.cores} logical cores`,
			`RAM  ${((device.totalMemory - device.freeMemory) / GIB).toFixed(1)} / ${(device.totalMemory / GIB).toFixed(1)} GiB`,
			`OMP process RSS  ${(device.rss / GIB).toFixed(2)} GiB`,
			...(gpu.value?.state === "ready" ? gpu.value.value.map(row => `GPU ${row.index}  ${row.busy}% busy  ·  ${row.used}/${row.total} MiB VRAM`)
				: [gpu.value?.state === "unset" ? "GPU telemetry unavailable (NVIDIA query absent)." : "GPU telemetry pending or unavailable."]),
		]), section("Background jobs  /  native", [
			jobs ? `${jobs.running.length} running  ·  ${jobs.recent.length} recent` : "Job manager unavailable.",
			...rows, "Use /jobs for output and controls.",
		])];
	}

	function projectSections(now: number) {
		const result = project.value;
		const settings = owner?.settings;
		const backend = settings && lookup("memory.backend")?.get(settings);
		const scope = settings && lookup("mnemopi.scoping")?.get(settings);
		let counts = UNKNOWN;
		if (owner && isLocalAgentSession(owner)) {
			const memory = owner.getMnemopiSessionState()?.memory;
			if (memory && (scope === "per-project" || scope === "per-worktree")) {
				try {
					counts = `${memory.beam.getWorkingStats().total} working  ·  ${memory.beam.getEpisodicStats().total} episodic`;
				} catch { /* Bank may not be open for the current session. */ }
			}
		}
		const labs = lab.value.state === "ready" ? lab.value.value : undefined;
		return [section("Research progress  /  local receipts", [
			result?.stateModified !== undefined ? `Handoff last edited ${age(result.stateModified, now)} ago  ·  research/STATE.md` : "No readable research/STATE.md in the current checkout.",
			result && !result.unavailable ? `Recorded exit states  ${result.succeeded} success  ·  ${result.failed} other  ·  ${result.skipped} unreadable` : "Receipt metadata pending or unavailable.",
			"The runner verifies receipt hashes on demand.",
		]), section("Project memory  /  opened retain bank", [
			`Backend  ${typeof backend === "string" && ["off", "local", "mnemopi", "hindsight"].includes(backend) ? backend : UNKNOWN}`
				+ `   ·   scope ${scope === "per-project" || scope === "per-worktree" ? scope : UNKNOWN}`,
			`Bank counts  ${counts}`,
			`Recall-change entries in active branch  ${branch.value.recallEntries}`,
		]), section("Harness²  /  development evidence", labs ? [
			`${labs.complete} complete  ·  ${labs.incomplete} incomplete  ·  ${labs.running} recorded running`,
			`${labs.lessons} lessons from completed development contrasts`,
			...labs.stable.filter(item => item.model === "sol" || item.model === "astra").map(item => `${item.model} stable revision  ${item.revision}`),
		] : [lab.value.state === "unset" ? "Select a project Lab state to show development counts." : "Selected Lab state unavailable."]),
		section("Session research options", [
			`CLM packet admission  ${process.env.OMP_CLM_MANIFEST ? "requested for session" : "not requested"}`,
			`Evidence carry  ${process.env.OMP_RESEARCH_CARRY_PLAN ? "requested for session" : "not requested"}`,
		])];
	}

	function healthSections() {
		const settings = owner?.settings;
		const healthSetting = (key: string) => {
			const value = settings && lookup(key)?.get(settings);
			return value === true ? "on" : value === false ? "off" : value === "on" || value === "off" || value === "auto" ? value : UNKNOWN;
		};
		const isolated = process.env.PI_CODING_AGENT_DIR && resolve(process.env.PI_CODING_AGENT_DIR) === resolve(getAgentDir());
		return [section("Runtime health", [
			`OMP ${VERSION}  ·  Bun ${Bun.version}  ·  ${process.platform}/${process.arch}`,
			`Research Ultra ${release}  ·  agent directory ${isolated ? "matches launcher" : "unverified"}`,
			`Session owner  ${owner ? "verified" : "unavailable"}  ·  stats path ${useDb ? "matched" : "unavailable"}`,
			shortcutConflict ? "Alt+X is already bound. Use /research." : "Alt+X opens this panel. /research also works.",
		]), section("Effective policy", [
			`Advisor ${healthSetting("advisor.enabled")}  ·  auto compaction ${healthSetting("compaction.enabled")}`,
			`Append-only context ${healthSetting("provider.appendOnlyContext")}  ·  cache warming ${healthSetting("providers.cacheWarming")}`,
			`Auto recall ${healthSetting("mnemopi.autoRecall")}  ·  auto retain ${healthSetting("mnemopi.autoRetain")}`,
		]), section("Panel diagnostics", [
			`Sampling interval ${TICK_MS} ms  ·  background source TTL ${DISK_MS / 1000}s`,
			`Synchronous sample  ${refreshCost.toFixed(2)} ms latest  ·  ${refreshPeak.toFixed(2)} ms peak`,
			"Read-only aggregates. Source file paths and provider payloads stay private.",
		])];
	}

	function overview(now: number) {
		const model = ctx.models.current();
		const name = modelName(model?.provider, model?.id) ?? (model ? "Custom model" : UNKNOWN);
		const effort = known(pi.getThinkingLevel(), effortNames);
		const context = ctx.getContextUsage();
		const cap = nonnegative(context?.contextWindow) || undefined;
		const occupied = cap === undefined ? undefined : nonnegative(context?.tokens);
		const share = cap !== undefined && occupied !== undefined ? occupied / cap : undefined;
		const boundaries = owner && cap ? getSessionCompactionBoundaries(owner.settings, cap, model) : null;
		const last = branch.value.latest;
		const advisors = owner?.getAdvisorStatusOverview()?.advisors;
		const jobs = ctx.getAsyncJobSnapshot();
		const live = usage.snapshot(now);
		return [section("Session", [
			{ text: `${name} / ${effort}   ·   ${ctx.isIdle() ? "Idle" : "Working"}${ctx.hasPendingMessages() ? "  ·  follow-up queued" : ""}`, tone: "success" },
			`Sol ${live[0].recorded} · Astra ${live[1].recorded} settled model observations`,
			`Live generation  ${owner?.tokenRate.rate(now)?.toFixed(1) ?? UNKNOWN} tok/s (OMP meter)`,
		]), section("Context budget  /  OMP estimate", [
			`${cell(occupied)} / ${cell(cap)} tokens  ·  ${percent(share)}`,
			`Window headroom ${cell(cap !== undefined && occupied !== undefined ? Math.max(0, cap - occupied) : undefined)} tokens`,
			`Compaction  ${owner?.isCompacting ? "running" : owner?.compactionSpeculation ?? UNKNOWN}`
				+ (boundaries ? `  ·  trigger at ${boundaries.thresholdPercent.toFixed(0)}%` : ""),
			last ? `Latest ${known(last.method, reductionMethods)}  ·  ${cell(last.tokensBefore)} → ${cell(last.tokensAfter)} tokens`
				: `${branch.value.compactions} recorded compactions in the active branch`,
		]), section("Collaboration", [
			`Advisor  ${advisors?.length ?? UNKNOWN} configured runtime(s)  ·  ${advisors?.reduce((sum, row) => sum + row.backlog, 0) ?? UNKNOWN} queued reviews`,
			`Main-session background jobs  ${jobs?.running.length ?? UNKNOWN} running`,
			"Team shows the active tree. Work shows jobs and host resources.",
		]), section("Evidence", [
			"Usage  ·  token read share, timing, historical index and billing export",
			"Project  ·  research receipts, memory and Harness² development results",
		])];
	}

	function read(page: Page): Frame {
		const now = Date.now();
		return {
			note: `LOCAL  ·  ${new Date(sampledAt).toLocaleTimeString("en-GB", { hour12: false })}`,
			sections: page === "Team" ? teamSections(now) : page === "Usage" ? usageSections(now) : page === "Work" ? workSections(now)
				: page === "Project" ? projectSections(now) : page === "Health" ? healthSections() : overview(now),
		};
	}
	return { read, refresh };
}

export default function controlCenter(pi: ExtensionAPI) {
	const release = process.env.OMP_RU_RELEASE;
	if (!release || !/^\d+\.\d+\.\d+$/.test(release)) return;
	let usage = new UsageLog();
	let removeKey: (() => void) | undefined;
	let closed: AbortController | undefined;
	let shortcutConflict = false;

	async function open(ctx: ExtensionContext) {
		if (!runContext(ctx) || closed) return;
		const lifetime = new AbortController();
		closed = lifetime;
		let timer: ReturnType<typeof setInterval> | undefined;
		try {
			const reader = createReader(ctx, pi, usage, release!, lifetime.signal, shortcutConflict);
			await ctx.ui.custom<void>((host, _theme, _keybindings, done) => {
				const panel = createPanel(host, {
					...reader, version: release!, heading: "CONTROL CENTER", shortcut: shortcutConflict ? undefined : SHORTCUT,
					close: () => done(undefined),
				});
				panel.sample(true);
				timer = setInterval(() => {
					if (lifetime.signal.aborted) return;
					try { panel.sample(false); }
					catch { lifetime.abort(); }
				}, TICK_MS);
				timer.unref?.();
				return panel.node;
			}, { overlay: true, fullscreen: true, signal: lifetime.signal });
		} catch {
			if (!lifetime.signal.aborted) ctx.ui.notify("Research Ultra control center is unavailable.", "warning");
		} finally {
			clearInterval(timer);
			lifetime.abort();
			if (closed === lifetime) closed = undefined;
		}
	}

	pi.registerCommand("research", { description: "Open the local Research Ultra control center", handler: async (_args, ctx) => open(ctx) });
	pi.on("session_start", (_event, ctx) => {
		if (!runContext(ctx)) return;
		removeKey?.();
		shortcutConflict = pi.getShortcutConflict(SHORTCUT) !== undefined;
		if (!shortcutConflict) removeKey = ctx.ui.composer.addKeyHandler(key => {
			if (key.id !== SHORTCUT || key.kind !== "press") return false;
			void open(ctx);
			return true;
		});
		ctx.ui.setStatus(NS, shortcutConflict ? `RU ${release} /research` : `RU ${release} Alt+X`);
		ctx.ui.setWidget(NS, () => new UiNode("col", { children: [
			textNode(`[RU]  RESEARCH ULTRA   /   ${release}`, "accent strong"),
			textNode(shortcutConflict ? "      /research  ·  local research control center" : "      Alt+X  ·  local research control center", "dim"),
		] }));
	});
	pi.on("agent_start", (_event, ctx) => { if (runContext(ctx)) ctx.ui.setWidget(NS, undefined); });
	pi.on("message_end", ({ message }, ctx) => {
		if (!runContext(ctx) || message.role !== "assistant") return;
		const model = modelName(message.provider, message.model);
		if (!model) return;
		usage.add({ at: Date.now(), model, input: nonnegative(message.usage.input), read: nonnegative(message.usage.cacheRead),
			write: nonnegative(message.usage.cacheWrite), output: nonnegative(message.usage.output),
			estimate: nonnegative(message.usage.cost.total), ttft: nonnegative(message.ttft), duration: nonnegative(message.duration),
			failed: message.stopReason === "error" || message.stopReason === "aborted" });
	});
	pi.on("session_switch", () => { closed?.abort(); usage = new UsageLog(); });
	pi.on("session_clear", () => { closed?.abort(); usage = new UsageLog(); });
	pi.on("session_shutdown", () => { closed?.abort(); removeKey?.(); });
}
