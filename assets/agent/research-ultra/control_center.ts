import { AgentRegistry, type ExtensionAPI, type ExtensionContext } from "@oh-my-pi/pi-coding-agent";
import { lookup } from "@oh-my-pi/pi-coding-agent/config/registry";
import { sessionFileBelongsToRoot } from "@oh-my-pi/pi-coding-agent/registry/persisted-agents";
import { isLocalAgentSession } from "@oh-my-pi/pi-coding-agent/session/agent-session-handle";
import { getSessionCompactionBoundaries } from "@oh-my-pi/pi-coding-agent/session/context-usage-runtime";
import { signal, UiNode } from "@oh-my-pi/pi-tui";
import { decodeKey } from "@oh-my-pi/pi-tui/driver/input/keys";
import { getAgentDir, getSessionsDir, getStatsDbPath, VERSION } from "@oh-my-pi/pi-utils";
import { isAbsolute, resolve } from "node:path";
import { cacheShare, modelName, nonnegative, recordedBilling, UsageLog, type BillingModel, type DailyRow, type Source } from "./control_center_data";
import { type LabEvidence, type MemoryEvidence, type ProjectEvidence } from "./control_center_evidence";
import { HardwareMonitor } from "./control_center_hardware";
import { journalProjection, type JournalProjection } from "./control_center_journal";
import { alias, projectDirectory, requestObservation, sessionAlias, type EventSlice, type Observation, type RequestIndex } from "./control_center_observation";
import { block as section, indexSections, modelRows, observedRows, sourceState } from "./control_center_sections";
import type { DiskKind, DiskRequest } from "./control_center_worker";
import { createPanel, PAGES, textNode, type Frame, type Page, type Section } from "./control_center_view";
import { taskBadge, taskSections, type TaskSnapshot } from "./control_center_tasks";
import { launchWave } from "./control_center_wave";
import { gpuSection, readGpu, type GpuRead } from "./control_center_gpu";

const NS = "research-ultra.center";
const SHORTCUT = "alt+x";
const TICK_MS = 1000;
const DISK_MS = 15_000;
const GPU_MS = 3000;
const NUMBER = new Intl.NumberFormat("en-US");
const SPARK = "▁▂▃▄▅▆▇█";
const GIB = 1024 ** 3;
const UNKNOWN = "—";
const effortNames = { off: true, minimal: true, low: true, medium: true, high: true, xhigh: true, max: true, auto: true };
const agentStates = { running: true, idle: true, parked: true, aborted: true };
const advisorStates = { running: true, paused: true, quota_exhausted: true, error: true, no_model: true };
const jobStates = { running: true, completed: true, failed: true, cancelled: true };
const jobTypes = { bash: true, task: true, eval: true };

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
type History = { rows: DailyRow[]; endDay: number; capped: boolean };
type DiskData = History | RequestIndex | LabEvidence | ProjectEvidence | MemoryEvidence | EventSlice | TaskSnapshot;
type DiskValue = Source<DiskData> | { state: "same" };
type ReadDisk = (kind: DiskKind, path: string, now: number, done: (value: DiskValue) => void, scope?: string, rootFile?: string) => void;
interface ReadSlot<T> { at: number; pending: boolean; path?: string; value?: Source<T> }

function diskReader() {
	let worker: Worker | undefined;
	let failed = false;
	let id = 0;
	const pending = new Map<number, (value: DiskValue) => void>();
	function stop() {
		worker?.terminate();
		worker = undefined;
		for (const finish of pending.values()) finish({ state: "unavailable" });
		pending.clear();
	}
	const read: ReadDisk = (kind, path, now, finish, scope, rootFile) => {
		try {
			if (failed) { finish({ state: "unavailable" }); return; }
			if (!worker) {
				worker = new Worker(new URL("./control_center_worker.ts", import.meta.url), { smol: true });
				worker.onmessage = ({ data }: MessageEvent<{ id: number; value: DiskValue }>) => {
					const done = pending.get(data.id);
					pending.delete(data.id);
					done?.(data.value);
				};
				worker.onerror = () => { failed = true; stop(); };
			}
			pending.set(++id, finish);
			worker.postMessage({ id, kind, path, now, scope, rootFile } satisfies DiskRequest);
		} catch {
			failed = true;
			stop();
			finish({ state: "unavailable" });
		}
	};
	return { read, stop };
}

function runContext(ctx: ExtensionContext) {
	return ctx.hasUI && ctx.mode === "tui" && ctx.agent.kind === "main";
}


function createReader(ctx: ExtensionContext, pi: ExtensionAPI, usage: UsageLog, release: string, lifetime: AbortSignal,
	shortcutConflict: boolean, tasks: () => TaskSnapshot | undefined, disk: ReadDisk, live: readonly Observation[]) {
	const registry = AgentRegistry.global();
	const hardware = new HardwareMonitor();
	const rootFile = ctx.sessionManager.getSessionFile();
	const id = ctx.sessionManager.getSessionId();
	const candidate = registry.get(ctx.agent.id)?.session;
	const owner = candidate?.sessionManager.getSessionId() === id ? candidate : undefined;
	const scopedDb = process.env.OMP_RESEARCH_STATS_DB;
	const useDb = scopedDb && resolve(scopedDb) === resolve(getStatsDbPath()) ? scopedDb : undefined;
	const projectDir = projectDirectory(rootFile, getSessionsDir());
	const sessionTag = rootFile ? sessionAlias(rootFile) : alias("s", id);
	const branch: { leaf?: string | null; value?: JournalProjection } = {};
	const history: ReadSlot<History> = { at: 0, pending: false };
	const requests: ReadSlot<RequestIndex> = { at: 0, pending: false };
	const lab: ReadSlot<LabEvidence> = { at: 0, pending: false };
	const project: ReadSlot<ProjectEvidence> = { at: 0, pending: false };
	const memory: ReadSlot<MemoryEvidence> = { at: 0, pending: false };
	const ledger: ReadSlot<EventSlice> = { at: 0, pending: false };
	let indexEvents: Observation[] = [];
	let indexedIds = new Set<string>();
	let indexed: Source<RequestIndex> | undefined;
	let lastContext: { at: number; revision: number; section: Section } | undefined;
	const billing = { at: 0, value: undefined as Source<{ rows: BillingModel[]; modified: number }> | undefined };
	const gpu = { at: 0, value: undefined as GpuRead | undefined };
	let sampledAt = Date.now();
	let refreshing = 0;
	let refreshCost = 0;
	let projectionPeak = 0;
	let refreshPeak = 0;

	function measure<T>(fn: () => T): T {
		const start = performance.now();
		try { return fn(); }
		finally {
			refreshCost = performance.now() - start;
			refreshPeak = Math.max(refreshPeak, refreshCost);
		}
	}

	function load<T extends DiskData>(slot: ReadSlot<T>, kind: DiskKind, path: string | undefined, now: number,
		force: boolean, scope?: string, file?: string) {
		if (slot.path !== path) { slot.path = path; slot.at = 0; slot.pending = false; slot.value = undefined; }
		if (!path) { slot.value = { state: "unset" }; return; }
		if (slot.pending || (!force && now - slot.at < DISK_MS)) return;
		slot.pending = true;
		slot.at = now;
		disk(kind, path, now, value => {
			if (lifetime.aborted || slot.path !== path) return;
			slot.pending = false;
			if (value.state !== "same") slot.value = value as Source<T>;
		}, scope, file);
	}

	function bankPath(): string | undefined {
		if (!owner || !isLocalAgentSession(owner)) return undefined;
		const state = owner.getMnemopiSessionState();
		if (!state) return undefined;
		const { scoping, retainBank, globalBank, baseBank, bank } = state.config;
		if (scoping !== "per-project" && scoping !== "per-worktree" && scoping !== "per-project-tagged") return undefined;
		if ((retainBank ?? bank) === (globalBank ?? baseBank ?? "default")) return undefined;
		try {
			const file = state.memory.beam.db.filename;
			return isAbsolute(file) ? file : undefined;
		} catch { return undefined; }
	}

	function refresh(page: Page, force: boolean) {
		if (lifetime.aborted) return;
		measure(() => {
			const now = Date.now();
			sampledAt = now;
			if (page !== "Hardware" && page !== "Work" && page !== "Health") {
				const leaf = ctx.sessionManager.getLeafId();
				if (!branch.value || leaf !== branch.leaf) {
					branch.leaf = leaf;
					const entries = [];
					let cursor = leaf;
					for (let i = 0; cursor && i < 2049; i++) {
						const entry = ctx.sessionManager.getEntry(cursor);
						if (!entry) break;
						entries.push(entry);
						if (entry.type === "reset_boundary") break;
						cursor = entry.parentId;
					}
					branch.value = journalProjection(entries.reverse(), sessionTag);
				}
			}
			if (page === "Work" || page === "Hardware") hardware.sample();
			if (page === "Usage") load(history, "history", useDb, now, force);
			if (["Overview", "Team", "Usage", "Timeline"].includes(page)) load(requests, "requests", useDb, now, force, projectDir, rootFile);
			if (["Project", "Harness", "Timeline"].includes(page)) {
				load(lab, "lab", ctx.cwd, now, force, process.env.OMP_RU_LAB_STATE);
				load(project, "project", ctx.cwd, now, force);
			}
			if (page === "Memory" || page === "Timeline") load(memory, "memory", bankPath(), now, force);
			if (page === "Timeline" || page === "Work" || page === "Project") load(ledger, "ledger", resolve(ctx.cwd, ".ru-tasks", "state.sqlite"), now, force);
			if (page === "Usage" && (force || now - billing.at >= DISK_MS) && (refreshing & 1) === 0) {
				refreshing |= 1;
				billing.at = now;
				void recordedBilling(process.env.OMP_RU_BILLING_FILE).then(value => {
					if (!lifetime.aborted) billing.value = value;
				}).finally(() => { refreshing &= ~1; });
			}
			if ((page === "Work" || page === "Hardware") && (force || now - gpu.at >= GPU_MS) && (refreshing & 4) === 0) {
				refreshing |= 4;
				gpu.at = now;
				void readGpu(page === "Hardware", lifetime).then(value => {
					if (lifetime.aborted) return;
					gpu.value = value;
					if (value.state === "ready") hardware.acceptGpu(value.value, Date.now());
				}).finally(() => { refreshing &= ~4; });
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
		const historical = history.value?.state === "ready" ? history.value.value : undefined;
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
			...indexSections(requests.value, now),
			section("Coverage", ["Live counters are settled main-session messages since launch. Indexed history can overlap.",
				"TTFT uses the provider’s first event. Cache share includes cache-write tokens.",
				...(usage.dropped ? [`${usage.dropped} older observations aged out of the local buffer.`] : [])]),
		];
	}

	function teamSections(now: number) {
		const refs = registry.list().filter(ref => ref.id === ctx.agent.id
			|| Boolean(rootFile && ref.sessionFile && sessionFileBelongsToRoot(ref.sessionFile, rootFile)));
		const nick = (agentId: string | undefined) => agentId === ctx.agent.id ? "Main" : agentId ? alias("agent", agentId) : UNKNOWN;
		const indexedRows = requests.value?.state === "ready" ? requests.value.value.requests : [];
		const records = refs.sort((a, b) => Number(b.status === "running") - Number(a.status === "running") || a.createdAt - b.createdAt).map(ref => {
			const m = ref.session?.model;
			const route = modelName(m?.provider, m?.id) ?? UNKNOWN;
			const effort = known(ref.session?.thinkingLevel, effortNames);
			const parent = ref.kind === "main" ? "" : ` ← ${nick(ref.parentId)}`;
			const tag = ref.sessionFile ? sessionAlias(ref.sessionFile) : undefined;
			return `${nick(ref.id)}${parent} · ${ref.kind} · ${known(ref.status, agentStates)} · ${route}/${effort} · ${age(ref.lastActivity, now)}${tag ? ` · ${tag}${modelRows(indexedRows, tag)}` : ""}`;
		});
		const advisors = owner?.getAdvisorStatusOverview();
		const notes = branch.value?.notes;
		return [section(`Agent tree  /  ${refs.length} scoped`, records.length ? records : ["Agent registry unavailable."]),
			section("Advisor  /  runtime and delivered findings", [
				...advisors?.advisors.map((item, index) => `${index + 1}. ${known(item.status, advisorStates)}${item.isPaused ? " (paused)" : ""}`
					+ `  ·  backlog ${item.backlog}  ·  ${item.yielded ? "yielded" : "no yield observed"}`) ?? [],
				...(!advisors?.advisors.length ? [advisors?.configured === false ? "Advisor disabled for this session." : "Advisor runtime unavailable."] : []),
				notes ? `Bounded branch notes  ${notes.nit} nit · ${notes.concern} concern · ${notes.blocker} blocker` : "Branch review metadata pending.",
				"Alt+A Agent Hub  ·  /advisor status",]),
		];
	}

	function workSections(now: number) {
		const jobs = owner?.getAsyncJobTree({ recentLimit: 10 }) ?? ctx.getAsyncJobSnapshot();
		const rows = jobs ? [...jobs.running, ...jobs.recent].slice(0, 20).map(job => {
			return `${alias("job", job.id)}  ${known(job.type, jobTypes)}  ·  ${known(job.status, jobStates)}  ·  ${age(job.startTime, job.endTime ?? now)}`;
		}) : [];
		return [section("Background jobs · /jobs", [
			jobs ? { text: `${jobs.running.length} running  ·  ${jobs.recent.length} recent`, tone: jobs.running.length ? "accent" : "dim" }
				: { text: "Job manager unavailable.", tone: "warning" },
			...rows,
		]), section("Host resources", [
			hardware.host ? `CPU  ${percent(hardware.host.cpu)} busy  ·  ${hardware.host.cores} logical cores` : "CPU: sampling",
			hardware.host ? `RAM  ${((hardware.host.total - hardware.host.free) / GIB).toFixed(1)} / ${(hardware.host.total / GIB).toFixed(1)} GiB` : "RAM: sampling",
		])] as const;
	}

	function projectSections(now: number) {
		const result = project.value?.state === "ready" ? project.value.value : undefined;
		const goal = owner?.getGoalModeState()?.goal;
		return [section("Research handoff", [
			result?.stateModified !== undefined ? `research/STATE.md · edited ${age(result.stateModified, now)} ago` : `Handoff source ${sourceState(project.value)}`,
			`Declared evidence index: ${result?.indexState ?? "pending"}`,
			goal ? `Native goal: ${goal.status} · ${cell(goal.tokensUsed)} / ${cell(goal.tokenBudget)} tokens · ${cell(goal.timeUsedSeconds)} s` : "No live native goal exposed by this session.",
		]), section("Evidence and run receipts", [
			`${result?.receipts ?? UNKNOWN} receipt directories sampled${result?.capped ? " · sample capped" : ""}`,
			...observedRows(result?.events ?? [], 12),
		]), section("Scientific acceptance", [
			...observedRows((ledger.value?.state === "ready" ? ledger.value.value.events : []).filter(event => event.kind === "science"), 8),
			"Execution success, an operator declaration and verified scientific acceptance are distinct.",
		])];
	}

	function contextSections(now: number) {
		const revision = owner?.contextUsageRevision;
		if (revision !== undefined && (!lastContext || (revision !== lastContext.revision && now - lastContext.at >= 1500))) {
			const c = isLocalAgentSession(owner!) ? owner!.getContextBreakdown() : undefined;
			const boundaries = c && getSessionCompactionBoundaries(owner!.settings, c.contextWindow, ctx.models.current());
			lastContext = { at: now, revision, section: section("Context composition · native estimate", c ? [
				`${cell(c.usedTokens)} / ${cell(c.contextWindow)} tokens · ${c.anchored ? "provider anchored + local tail" : "local estimate"}`,
				`Messages ${cell(c.messagesTokens)} · tools ${cell(c.systemToolsTokens)} · skills ${cell(c.skillsTokens)}`,
				`Instructions ${cell(c.instructionFilesTokens)} · system ${cell(c.systemPromptTokens)} · system context ${cell(c.systemContextTokens)}`,
				boundaries ? `Auto threshold ${boundaries.thresholdPercent.toFixed(1)}% · speculation ${boundaries.speculationPercent?.toFixed(1) ?? UNKNOWN}%` : "No automatic boundary exposed.",
			] : ["Native breakdown unavailable for this session."]) };
		}
		const events = branch.value?.events.filter(event => event.kind === "context") ?? [];
		const tool = events.findLast(event => event.label === "research_view" || event.label === "clm_packet");
		const carry = events.findLast(event => event.label === "Evidence Carry");
		return [lastContext?.section ?? section("Context composition", ["Native breakdown unavailable."]),
			section("Evidence admission", [
				`CLM ${process.env.OMP_CLM_MANIFEST ? "requested this launch" : "not requested this launch"} · ${tool?.state ?? "no result in sampled branch"}`,
				`Evidence Carry ${process.env.OMP_RESEARCH_CARRY_PLAN ? "requested this launch" : "not requested this launch"} · ${carry?.state ?? "no admission receipt in sampled branch"}`,
			]), section("Compaction and cache decisions", [
				`${branch.value?.compactions ?? UNKNOWN} compactions in sampled branch · ${owner?.isCompacting ? "running" : owner?.compactionSpeculation ?? "runtime unknown"}`,
				...observedRows([...events, ...live.filter(event => event.kind === "context")], 16),
			])];
	}

	function memorySections() {
		const store = memory.value?.state === "ready" ? memory.value.value : undefined;
		const backend = owner && lookup("memory.backend")?.get(owner.settings);
		return [section("Mnemopi · current project retain bank", [
			`Backend ${typeof backend === "string" && ["off", "local", "mnemopi", "hindsight"].includes(backend) ? backend : UNKNOWN} · ${sourceState(memory.value)}`,
			store ? `${store.working} working · ${store.episodic} episodic${store.capped ? " · recent metadata capped" : ""}` : "No readable project-scoped retain bank exposed. Shared banks are excluded.",
			`${branch.value?.recallChanges ?? UNKNOWN} recall-change deliveries in sampled branch`,
		]), section("Retention, recall and revision", observedRows([...(store?.events ?? []), ...(branch.value?.events.filter(event => event.kind === "memory") ?? [])], 16))];
	}

	function harnessSections() {
		const value = lab.value?.state === "ready" ? lab.value.value : undefined;
		return [section("Harness² · development evidence", [
			value ? `${value.selection} · ${value.recent} recent development contrasts${value.capped ? " · capped" : ""}` : `Lab ${sourceState(lab.value)}`,
			...(value?.stable.map(row => `${row.model} stable revision ${row.revision} · Lab pointer, not production deployment`) ?? []),
			"Held-out cases and protocol bodies are excluded.",
		]), section("Contrasts, lessons and pointer history", observedRows(value?.events ?? [], 16)),
			section("Evidence quality", ["Matched dev grades, recorded arm tokens and wall time are available in event detail.",
				"No production gain, actual spend or transfer is inferred from a complete contrast or a retained lesson."])];
	}

	function timeline(now: number): Observation[] {
		if (indexed !== requests.value) {
			indexed = requests.value;
			indexEvents = indexed?.state === "ready" ? indexed.value.requests.map(row => requestObservation(row)) : [];
			indexedIds = new Set(indexEvents.map(event => event.id));
		}
		const events = [...indexEvents, ...live];
		for (const event of branch.value?.events ?? []) if (!indexedIds.has(event.id)) events.push(event);
		for (const source of [ledger.value, project.value, memory.value, lab.value]) if (source?.state === "ready") events.push(...source.value.events);
		const jobs = owner?.getAsyncJobTree({ recentLimit: 10 }) ?? ctx.getAsyncJobSnapshot();
		for (const job of [...(jobs?.running ?? []), ...(jobs?.recent ?? [])].slice(0, 32)) {
			const key = alias("job", job.id), state = known(job.status, jobStates);
			events.push({ id: `${key}:${state}`, at: job.endTime ?? job.startTime, source: "jobs", kind: "job", state, current: true,
				session: sessionTag, label: `${known(job.type, jobTypes)} · ${key}`, link: key,
				details: [`Native owner-tree snapshot · ${age(job.startTime, job.endTime ?? now)} elapsed`, "Completion is not proof that a wake was consumed."] });
		}
		const refs = registry.list().filter(ref => ref.id === ctx.agent.id || Boolean(rootFile && ref.sessionFile && sessionFileBelongsToRoot(ref.sessionFile, rootFile)));
		for (const ref of refs.slice(0, 64)) {
			const key = alias("agent", ref.id);
			const tag = ref.sessionFile ? sessionAlias(ref.sessionFile) : ref.id === ctx.agent.id ? sessionTag : undefined;
			events.push({ id: key, at: ref.createdAt, source: "registry", kind: "agent", state: known(ref.status, agentStates), current: true,
				session: tag, agent: ref.id === ctx.agent.id ? "main" : "subagent", label: `Registered agent · ${key}`,
				model: modelName(ref.session?.model?.provider, ref.session?.model?.id), details: [ref.parentId ? `Parent ${alias("agent", ref.parentId)}` : "No parent exposed", "Status is current, not the state at creation."] });
		}
		return events;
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
			`Panel samples ${TICK_MS} ms  ·  disk I/O off the TUI thread`,
			`Synchronous sample  ${refreshCost.toFixed(2)} ms latest · ${refreshPeak.toFixed(2)} ms peak dispatch · ${projectionPeak.toFixed(2)} ms peak projection`,
			`Index ${sourceState(requests.value)} · ledger ${sourceState(ledger.value)} · memory ${sourceState(memory.value)} · Lab ${sourceState(lab.value)}`,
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
		const last = branch.value?.events.findLast(event => event.label === "Compaction");
		const advisors = owner?.getAdvisorStatusOverview()?.advisors;
		const jobs = ctx.getAsyncJobSnapshot();
		const live = usage.snapshot(now);
		return [section("Session", [
			`Project tasks: ${taskBadge(tasks())}`,
			{ text: `${name} / ${effort}   ·   ${ctx.isIdle() ? "Idle" : "Working"}${ctx.hasPendingMessages() ? "  ·  follow-up queued" : ""}`, tone: "success" },
			`Sol ${live[0].recorded} · Astra ${live[1].recorded} settled model observations`,
			`Live generation  ${owner?.tokenRate.rate(now)?.toFixed(1) ?? UNKNOWN} tok/s (OMP meter)`,
		]), section("Context budget  /  OMP estimate", [
			`${cell(occupied)} / ${cell(cap)} tokens  ·  ${percent(share)}`,
			`Window headroom ${cell(cap !== undefined && occupied !== undefined ? Math.max(0, cap - occupied) : undefined)} tokens`,
			`Compaction  ${owner?.isCompacting ? "running" : owner?.compactionSpeculation ?? UNKNOWN}`
				+ (boundaries ? `  ·  trigger at ${boundaries.thresholdPercent.toFixed(0)}%` : ""),
			last ? `Latest ${last.state} · ${last.details[0]}` : `${branch.value?.compactions ?? UNKNOWN} compactions recorded in sampled branch`,
		]), section("Collaboration", [
			`Advisor  ${advisors?.length ?? UNKNOWN} configured runtime(s)  ·  ${advisors?.reduce((sum, row) => sum + row.backlog, 0) ?? UNKNOWN} queued reviews`,
			`Main-session background jobs  ${jobs?.running.length ?? UNKNOWN} running`,
			"Team shows the active tree. Work shows jobs and host resources.",
		]), section("Evidence", [
			`Project index: ${sourceState(requests.value)} · project records, not provider attempt totals`,
			"Context · Timeline · Memory · Harness · Hardware",
		])];
	}

	function read(page: Page, selected?: string): Frame {
		const now = Date.now();
		const started = performance.now();
		let sections: Section[];
		if (page === "Work") {
			const [jobs, host] = workSections(now);
			const [queue, ...details] = taskSections(tasks(), selected, now);
			sections = [jobs, queue, gpuSection(gpu.value, now), ...details, host];
		} else {
			sections = page === "Team" ? teamSections(now) : page === "Usage" ? usageSections(now)
				: page === "Project" ? projectSections(now) : page === "Context" ? contextSections(now) : page === "Memory" ? memorySections()
					: page === "Harness" ? harnessSections() : page === "Hardware" ? hardware.sections(gpu.value, now)
						: page === "Timeline" ? [] : page === "Health" ? healthSections() : overview(now);
		}
		const events = page === "Timeline" ? timeline(now) : undefined;
		const capped = Boolean(branch.value?.capped || (requests.value?.state === "ready" && requests.value.value.capped)
			|| (ledger.value?.state === "ready" && ledger.value.value.capped) || (lab.value?.state === "ready" && lab.value.value.capped)
			|| (project.value?.state === "ready" && project.value.value.capped) || (memory.value?.state === "ready" && memory.value.value.capped));
		projectionPeak = Math.max(projectionPeak, performance.now() - started);
		return { note: `LOCAL · ${new Date(sampledAt).toLocaleTimeString("en-GB", { hour12: false })}`, sections, events,
			coverage: events ? `${capped ? "Bounded / partial" : "Recorded evidence"} · Index ${sourceState(requests.value)} · Ledger ${sourceState(ledger.value)} · Lab ${sourceState(lab.value)} · Bank ${sourceState(memory.value)}` : undefined };
	}
	return { read, refresh };
}

export default function controlCenter(pi: ExtensionAPI) {
	const configuredRelease = process.env.OMP_RU_RELEASE;
	if (!configuredRelease || !/^\d+\.\d+\.\d+$/.test(configuredRelease)) return;
	const release = configuredRelease;
	let usage = new UsageLog();
	const live: Observation[] = [];
	let serial = 0;
	function observe(ctx: ExtensionContext, kind: "context" | "agent" | "science", label: string, state: string, details: string[]) {
		if (!runContext(ctx)) return;
		const file = ctx.sessionManager.getSessionFile();
		live.push({ id: `live:${++serial}`, at: Date.now(), current: true, kind, source: "live", label, state,
			session: file ? sessionAlias(file) : alias("s", ctx.sessionManager.getSessionId()), agent: "main", details });
		if (live.length > 128) live.shift();
	}
	let session: { command: (name: string) => void; dispose: () => void } | undefined;

	function start(ctx: ExtensionContext) {
		if (!runContext(ctx)) return;
		session?.dispose();
		const lifetime = new AbortController();
		const worker = diskReader();
		const shortcutConflict = pi.getShortcutConflict(SHORTCUT) !== undefined;
		const tasks = signal<TaskSnapshot | undefined>(undefined);
		const badge = signal("No project tasks yet");
		const activeLine = signal<string | undefined>(undefined);
		const path = resolve(ctx.cwd, ".ru-tasks", "view.json");
		let pending = false;
		let overlay: AbortController | undefined;
		let sampleDashboard: (() => void) | undefined;
		let lastDisk = 0;

		const collapsed = new UiNode("col", { children: () => [
			textNode(`${shortcutConflict ? "/research" : "Alt+X"} open · /jobs · RU ${release} · ${badge()}`, "accent"),
			...(activeLine() ? [textNode(activeLine()!, "dim")] : []),
		] });
		async function open(initial: Page = "Overview", help = false) {
			if (overlay || lifetime.signal.aborted) return;
			const view = new AbortController();
			overlay = view;
			const unavailable = () => {
				view.abort();
				ctx.ui.notify("Research Ultra control center is unavailable.", "warning");
			};
			try {
				const reader = createReader(ctx, pi, usage, release, view.signal, shortcutConflict, tasks, worker.read, live);
				lastDisk = 0;
				tick();
				await ctx.ui.custom<void>((host, _theme, _keymap, done) => {
					const panel = createPanel(host, {
						...reader, initial, help, release, shortcut: shortcutConflict ? undefined : SHORTCUT,
						signal: view.signal, close: () => done(undefined), unavailable,
						taskIds: () => tasks()?.tasks.map(task => task.id) ?? [],
					});
					sampleDashboard = panel.sample;
					queueMicrotask(panel.sample);
					return panel.node;
				}, { overlay: true, fullscreen: true, signal: view.signal });
			} catch {
				if (!view.signal.aborted) unavailable();
			} finally {
				view.abort();
				sampleDashboard = undefined;
				overlay = undefined;
			}
		}
		ctx.ui.setWidget(NS, () => collapsed);
		ctx.ui.setStatus(NS, shortcutConflict ? `RU ${release} /research` : `RU ${release} Alt+X`);

		const toggle = () => {
			if (overlay) overlay.abort();
			else void open();
		};
		// A free Alt+X switches views even when the terminal is focused away from the composer.
		const removeInput = shortcutConflict ? undefined : ctx.ui.onTerminalInput(raw => {
			if (raw.length > 32 || raw[0] !== "\x1b") return undefined;
			const key = decodeKey(raw, { kitty: true, backspaceIsCtrl: false });
			if (key?.id !== SHORTCUT) return undefined;
			if (key.kind === "press") toggle();
			return { consume: true };
		});
		const removeKey = shortcutConflict ? undefined : ctx.ui.composer?.addKeyHandler(key => {
			if (key.id !== SHORTCUT) return false;
			if (key.kind === "press") toggle();
			return true;
		});

		const tick = () => {
			if (lifetime.signal.aborted) return;
			const now = Date.now();
			sampleDashboard?.();
			if (pending || now - lastDisk < (overlay ? TICK_MS : 3000)) return;
			lastDisk = now;
			pending = true;
			void Bun.file(path).exists().then(exists => {
				if (!exists || lifetime.signal.aborted) { pending = false; if (!exists) tasks.set(undefined); return; }
				worker.read("tasks", path, now, value => {
					pending = false;
					if (lifetime.signal.aborted) return;
					if (value.state === "ready") tasks.set(value.value as TaskSnapshot);
					else if (value.state !== "same") tasks.set(undefined);
				});
			}).catch(() => { pending = false; });
			const view = tasks();
			const selected = view?.tasks.find(row => row.state === "running" || row.state === "external");
			const stale = view?.scheduler?.state === "running" && now / 1000 - view.at > 4;
			badge.set(`${stale ? "Last recorded: " : ""}${taskBadge(view)}`);
			const progress = selected?.telemetry?.progress;
			activeLine.set(selected ? `${selected.id}${selected.telemetry?.phase ? `  ·  ${selected.telemetry.phase}` : ""}` +
				(progress ? `  ·  ${progress.total === null ? `${progress.done} ${progress.unit}` : `${progress.done}/${progress.total} ${progress.unit}`}` : "") : undefined);
		};
		const timer = setInterval(tick, TICK_MS);
		timer.unref?.();
		const command = (name: string) => {
			if (!name) { toggle(); return; }
			if (name === "close") { overlay?.abort(); return; }
			if (name === "help") { void open("Overview", true); return; }
			if (name === "run" || name.startsWith("run ")) { launchWave(ctx, name.split(/\s+/).slice(1)); return; }
			const page = PAGES.find(value => value.toLowerCase() === name);
			if (page) void open(page);
			else ctx.ui.notify(`/research [${PAGES.map(item => item.toLowerCase()).join("|")}|help|close|run]`, "info");
		};
		session = { command, dispose: () => {
			lifetime.abort(); overlay?.abort(); worker.stop(); clearInterval(timer);
			removeInput?.(); removeKey?.(); ctx.ui.setWidget(NS, undefined); ctx.ui.setStatus(NS, undefined);
		} };
		queueMicrotask(tick);
	}

	pi.registerCommand("research", { description: "Toggle the read-only Research Ultra dashboard", handler: async (args, ctx) => {
		if (!runContext(ctx)) return;
		if (!session) start(ctx);
		session?.command(args.trim().toLowerCase());
	} });
	pi.on("session_start", (_event, ctx) => start(ctx));
	pi.on("auto_compaction_start", ({ reason, action }, ctx) => {
		observe(ctx, "context", "Automatic compaction", reason, [`Method ${action} · live native decision`]);
	});
	pi.on("auto_compaction_end", ({ aborted, skipped, willRetry, action, result }, ctx) => {
		observe(ctx, "context", "Automatic compaction result", aborted ? "aborted" : skipped ? "skipped" : result ? "completed" : "no result", [
			`Method ${action} · ${willRetry ? "retry scheduled" : "no retry announced"}`]);
	});
	pi.on("cache_warming_decision", ({ action, method, warmCost, missCost }, ctx) => {
		observe(ctx, "context", "Cache warmer decision", typeof action === "string" ? action : "evaluated", [
			`Proposed mode ${method ?? "none"} · estimated refresh ${currency(nonnegative(warmCost))} · estimated miss ${currency(nonnegative(missCost))}`,
			"Recommendation before other hooks; not a sent request.",
		]);
	});
	pi.on("auto_retry_start", ({ attempt, maxAttempts, delayMs }, ctx) => {
		observe(ctx, "agent", "Provider retry", "scheduled", [`Attempt ${attempt}/${maxAttempts} · wait ${delayMs} ms`]);
	});
	pi.on("agent_end", ({ awaitingAsyncWork, willContinue }, ctx) => {
		if (awaitingAsyncWork || willContinue) observe(ctx, "agent", "Native continuation", awaitingAsyncWork ? "awaiting background work" : "scheduled", []);
	});
	pi.on("message_end", ({ message }, ctx) => {
		if (!runContext(ctx) || message.role !== "assistant" || !message.usage) return;
		const model = modelName(message.provider, message.model);
		if (!model) return;
		usage.add({ at: Date.now(), model, input: nonnegative(message.usage.input), read: nonnegative(message.usage.cacheRead),
			write: nonnegative(message.usage.cacheWrite), output: nonnegative(message.usage.output),
			estimate: nonnegative(message.usage.cost.total), ttft: nonnegative(message.ttft), duration: nonnegative(message.duration),
			failed: message.stopReason === "error" || message.stopReason === "aborted" });
	});
	pi.on("session_switch", (_event, ctx) => { live.length = 0; usage = new UsageLog(); start(ctx); });
	pi.on("session_clear", (_event, ctx) => { live.length = 0; usage = new UsageLog(); start(ctx); });
	pi.on("session_shutdown", () => { session?.dispose(); session = undefined; });
}
