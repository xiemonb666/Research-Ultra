import { AgentRegistry, type ExtensionAPI, type ExtensionContext } from "@oh-my-pi/pi-coding-agent";
import { lookup } from "@oh-my-pi/pi-coding-agent/config/registry";
import { sessionFileBelongsToRoot } from "@oh-my-pi/pi-coding-agent/registry/persisted-agents";
import { isLocalAgentSession } from "@oh-my-pi/pi-coding-agent/session/agent-session-handle";
import { getSessionCompactionBoundaries } from "@oh-my-pi/pi-coding-agent/session/context-usage-runtime";
import { formatPhaseDisplayName } from "@oh-my-pi/pi-coding-agent/tools/details/todo";
import { signal, UiNode } from "@oh-my-pi/pi-tui";
import { decodeKey } from "@oh-my-pi/pi-tui/driver/input/keys";
import { getAgentDir, getSessionsDir, getStatsDbPath, VERSION } from "@oh-my-pi/pi-utils";
import { createHash } from "node:crypto";
import { homedir } from "node:os";
import { isAbsolute, resolve } from "node:path";
import { cacheShare, modelName, nonnegative, recordedBilling, UsageLog, type BillingModel, type DailyRow, type Source } from "./control_center_data";
import { type LabEvidence, type MemoryEvidence, type ProjectEvidence } from "./control_center_evidence";
import { HardwareMonitor } from "./control_center_hardware";
import { journalProjection, type JournalProjection } from "./control_center_journal";
import { alias, projectDirectory, requestObservation, sessionAlias, type EventSlice, type Observation, type RequestIndex } from "./control_center_observation";
import { createObservatory, openReadyNetworkSession, type ObservatoryView } from "./control_center_observatory";
import type { OperationalEvidence, ReleaseHealth } from "./control_center_operations";
import { block as section, indexSections, observedRows, sourceState } from "./control_center_sections";
import type { DiskKind, DiskRequest } from "./control_center_worker";
import { createPanel, PAGES, textNode, type Frame, type Page, type Row, type Section } from "./control_center_view";
import { collaborationSections, taskBadge, taskSections, type TaskSnapshot } from "./control_center_tasks";
import { admissionGpuSample, queueBrowser, queueTaskTarget, withLiveTelemetry, type QueueChange, type QueueSnapshot, type QueueTaskTarget } from "./control_center_queue";
import { createAssetPanel, openAssetWorkbench } from "./control_center_assets";
import { launchWave } from "./control_center_wave";
import { gpuSection, readGpu, type GpuRead } from "./control_center_gpu";
import { eventText, language, readLanguage, readUiPreference, saveLanguage, saveUiPreference, setLanguage, term, tr, type Language } from "./control_center_i18n";
import { intelligenceSections, researchBrowser, taskResearchSections, type IntelligenceSources } from "./control_center_intelligence";
import type { ResearchEvidence } from "./control_center_research";
import type { LinkedProjects, ProjectScope } from "./control_center_scope";
import { todoView, type TodoOwnerInfo, type TodoView } from "./control_center_todo";
import { conversationBrowser } from "./control_center_conversations";
import { mechanismBrowser } from "./control_center_mechanisms";
import { organizationBrowser, type OrganizationAgent } from "./control_center_organization";
import type { PanelBrowser } from "./control_center_panels";
import { connectTodoDock, installTodoDockPort } from "./shared_todo_dock";
import { EMPTY_PLAN, planBrowser, unifiedPlan, type UnifiedPlan } from "./shared_todo_plan";
import { editGoal, goalBrowser, goalHeadline, type GoalView } from "./control_center_goals";
import { behaviorBrowser, editBehavior, type BehaviorView } from "./control_center_governance";

const NS = "research-ultra.center";
const SHORTCUT = "alt+x";
const DOCK_FLAG = "ru-shared-todo-dock";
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
type DiskData = History | RequestIndex | LabEvidence | OperationalEvidence | ReleaseHealth | ProjectEvidence | MemoryEvidence | EventSlice | TaskSnapshot | ProjectScope | LinkedProjects | ResearchEvidence | QueueSnapshot | GoalView | BehaviorView;
type DiskValue = Source<DiskData> | { state: "same" };
type ReadDisk = (kind: DiskKind, path: string, now: number, done: (value: DiskValue) => void, scope?: string, rootFile?: string, session?: string) => void;
interface ReadSlot<T> { at: number; pending: boolean; path?: string; value?: Source<T> }

interface TodoPreferences { mode: "compact" | "standard" }

const todoPreferenceLimit = 6144;
const taskId = /^[a-z0-9][a-z0-9_-]{0,71}$/;

function taskOwners(ctx: ExtensionContext, snapshot: TaskSnapshot | undefined) {
	const registry = AgentRegistry.global(), result = new Map<string, TodoOwnerInfo>();
	const root = ctx.sessionManager.getSessionId(), file = ctx.sessionManager.getSessionFile();
	for (const member of snapshot?.collaboration?.members ?? []) {
		const ref = registry.get(member.native);
		const session = ref?.session;
		const inTree = ref?.id === ctx.agent.id || Boolean(file && ref?.sessionFile && sessionFileBelongsToRoot(ref.sessionFile, file));
		if (!session || !inTree || member.root && member.root !== root || member.session && member.session !== session.sessionManager.getSessionId()) continue;
		const model = session.model;
		result.set(member.id, { name: member.native, model: modelName(model?.provider, model?.id) ?? model?.id,
			effort: session.thinkingLevel, status: known(ref?.status, agentStates), role: member.role });
	}
	return result;
}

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
	const read: ReadDisk = (kind, path, now, finish, scope, rootFile, session) => {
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
			worker.postMessage({ id, kind, path, now, scope, rootFile, session } satisfies DiskRequest);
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
	shortcutConflict: boolean, tasks: () => TaskSnapshot | undefined, selectedScope: () => Source<ProjectScope> | undefined,
	plan: () => UnifiedPlan, disk: ReadDisk, live: readonly Observation[]) {
	const registry = AgentRegistry.global();
	const hardware = new HardwareMonitor();
	const observatory = createObservatory(ctx, release, lifetime);
	const assets = createAssetPanel(ctx, lifetime);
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
	const workstation: ReadSlot<QueueSnapshot> = { at: 0, pending: false };
	const goals: ReadSlot<GoalView> = { at: 0, pending: false };
	const behavior: ReadSlot<BehaviorView> = { at: 0, pending: false };
	const queuePath = resolve(homedir(), ".research-ultra-workstation", "queue-v1.sqlite");
	const lab: ReadSlot<LabEvidence> = { at: 0, pending: false };
	const operations: ReadSlot<OperationalEvidence> = { at: 0, pending: false };
	const incidents: ReadSlot<ReleaseHealth> = { at: 0, pending: false };
	let serviceHealth: Record<string, unknown> = {};
	try { serviceHealth = JSON.parse(process.env.OMP_RU_SERVICE_HEALTH ?? "{}") ?? {}; } catch { /* legacy launch */ }
	const project: ReadSlot<ProjectEvidence> = { at: 0, pending: false };
	const memory: ReadSlot<MemoryEvidence> = { at: 0, pending: false };
	const ledger: ReadSlot<EventSlice> = { at: 0, pending: false };
	const research: ReadSlot<ResearchEvidence> = { at: 0, pending: false };
	const native: ReadSlot<EventSlice> = { at: 0, pending: false };
	const linked: ReadSlot<LinkedProjects> = { at: 0, pending: false };
	const knowledge: ReadSlot<EventSlice> = { at: 0, pending: false };
	const scope = () => { const value = selectedScope(); return value?.state === "ready" ? value.value : undefined; };
	let indexEvents: Observation[] = [];
	let indexedIds = new Set<string>();
	let indexed: Source<RequestIndex> | undefined;
	let lastContext: { at: number; revision: number; locale: Language; section: Section } | undefined;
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
		force: boolean, scope?: string, file?: string, session?: string) {
		const key = path ? `${path}\0${scope ?? ""}\0${file ?? ""}\0${session ?? ""}` : undefined;
		if (slot.path !== key) { slot.path = key; slot.at = 0; slot.pending = false; slot.value = undefined; }
		if (!path) { slot.value = { state: "unset" }; return; }
		if (slot.pending || (!force && now - slot.at < DISK_MS)) return;
		slot.pending = true;
		slot.at = now;
		disk(kind, path, now, value => {
			if (lifetime.aborted || slot.path !== key) return;
			slot.pending = false;
			if (value.state !== "same") slot.value = value as Source<T>;
		}, scope, file, session);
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

	function refresh(page: Page, force: boolean, selected?: string, view?: ObservatoryView) {
		if (lifetime.aborted) return;
		measure(() => {
			const now = Date.now();
			sampledAt = now;
			observatory.refresh(view, force, now);
			if (page === "Impact" || page === "Harness" || page === "Health")
				load(incidents, "release-health", process.env.OMP_RU_HEALTH_LOG, now, force);
			if (page === "Network" || page === "Impact") return;
			if (page === "Principles" || page === "Knowledge") { assets.refresh(page, force, now); return; }
			const root = scope()?.root;
			const ledgerPath = root ? resolve(root, ".ru-tasks", "state.sqlite") : undefined;
			if (page === "Overview" || page === "Goal" || page === "Work") load(goals, "goals", ledgerPath, now, true);
			if (page === "Governance") load(behavior, "behavior", ledgerPath, now, true, undefined, undefined, id);
			if (page === "Goal" || page === "Governance") return;
			if (page !== "Hardware" && page !== "Work" && page !== "Health" && page !== "Queue") {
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
					branch.value = journalProjection(entries.reverse(), sessionTag, { actorSession: alias("native", id) });
				}
			}
			if (page === "Work" || page === "Hardware" || page === "Queue") hardware.sample();
			if (page === "Work" || page === "Queue") load(workstation, "queue", queuePath, now, true);
			if (page === "Usage") load(history, "history", useDb, now, force);
			if (["Overview", "Team", "Usage", "Timeline", "Intelligence"].includes(page)) load(requests, "requests", useDb, now, force, projectDir, rootFile);
			if (["Project", "Harness", "Timeline"].includes(page)) {
				load(lab, "lab", root, now, force, process.env.OMP_RU_LAB_STATE);
				load(project, "project", root, now, force);
			}
			if (["Harness", "Timeline", "Intelligence"].includes(page)) load(operations, "operations", root, now, force);
			if (["Memory", "Timeline", "Intelligence"].includes(page)) load(memory, "memory", bankPath(), now, force);
			if (["Timeline", "Work", "Project", "Harness", "Team", "Memory", "Intelligence", "Context", "Communication"].includes(page)) {
				const path = root ? resolve(root, ".ru-tasks", "state.sqlite") : undefined;
				load(ledger, "ledger", path, now, force);
				const focus = page === "Work" ? selected ?? plan().active?.shared?.task.id : undefined;
				load(research, "research", path, now, force, root, focus, id);
			}
			if (["Team", "Context", "Memory", "Harness", "Project", "Timeline", "Intelligence", "Communication"].includes(page)) load(native, "native", rootFile, now, force, getSessionsDir(), root);
			if (["Memory", "Project", "Harness", "Timeline", "Intelligence"].includes(page)) {
				load(knowledge, "knowledge", root ? process.env.OMP_RU_KNOWLEDGE_DB : undefined, now, force, root);
				load(linked, "linked", root, now, force, process.env.OMP_RU_OBSERVABILITY_PROJECTS);
			}
			if (page === "Usage" && (force || now - billing.at >= DISK_MS) && (refreshing & 1) === 0) {
				refreshing |= 1;
				billing.at = now;
				void recordedBilling(process.env.OMP_RU_BILLING_FILE).then(value => {
					if (!lifetime.aborted) billing.value = value;
				}).finally(() => { refreshing &= ~1; });
			}
			if ((page === "Work" || page === "Hardware" || page === "Queue") && (force || now - gpu.at >= GPU_MS) && (refreshing & 4) === 0) {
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
		const summaries = usage.snapshot(now).map(model => section(tr`${model.model}  /  current session observations`, [
			tr`${model.recorded} settled · ${model.failed} error/abort · ${model.metered} with tokens`,
			tr`Tokens  in ${cell(model.input)}  read ${cell(model.read)}  write ${cell(model.write)}  out ${cell(model.output)}`,
			tr`Prompt read ${percent(model.cache)}  ${spark(model.trend)}`,
			tr`Last 60s  ${model.lastMinute} records/min  ${cell(model.tokensMinute)} tokens/min`,
			tr`TTFT p50/p95  ${cell(model.ttftMedian)}/${cell(model.ttftP95)} ms  ·  n=${model.ttftN}`,
			tr`Completion rate  ${model.generationRate?.toFixed(1) ?? UNKNOWN} tok/s after first item`,
			tr`OMP estimate  ${currency(model.priced ? model.estimate : undefined)}  ·  priced ${model.priced}/${model.recorded}`,
			...(model.metered < model.recorded ? [tr("Partial usage coverage")] : []),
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
			return tr`${label.padEnd(5)}  ${trend}  ${cell(records)} records  ${currency(records > unpriced ? cost : undefined)} est.`;
		}) : [tr("Indexed history unavailable. Use the selected OMP profile’s stats index.")];
		const billed = billing.value;
		const billRows = billed?.state === "ready" ? [
			...billed.value.rows.map(row => tr`${row.model.padEnd(5)}  ${currency(row.usd)} gross USD equivalent  ·  ${row.receipts} receipts`),
			tr`Export age ${age(billed.value.modified, now)}  ·  token-scoped coverage`,
		] : [tr(billed?.state === "unavailable" ? "Selected billing export unavailable." : "Pixel gross spend unavailable. Select a saved billing export.")];
		return [...summaries,
			section(tr("Historical cache  /  7 UTC days"), [...historyRows, tr(historical?.capped ? "Latest 10,000 indexed Pixel records." : "Source: selected profile’s existing stats index.")]),
			section(tr("Pixel billing  /  saved receipt export"), billRows),
			...indexSections(requests.value, now),
			section(tr("Coverage"), [tr("Live counters are settled main-session messages since launch. Indexed history can overlap."),
				tr("TTFT uses the provider’s first event. Cache share includes cache-write tokens."),
				...(usage.dropped ? [tr`${usage.dropped} older observations aged out of the local buffer.`] : [])]),
		];
	}

	function teamBrowser(researchValue: ResearchEvidence | undefined) {
		const refs = registry.list().filter(ref => ref.kind !== "advisor" && (ref.id === ctx.agent.id
			|| Boolean(rootFile && ref.sessionFile && sessionFileBelongsToRoot(ref.sessionFile, rootFile))));
		const actors = new Map(researchValue?.members.map(member => [member.nativeSession, member]));
		const waits = new Map<string, string[]>();
		for (const ref of refs) for (const waiter of registry.awaits.waitersOn(ref.id)) {
			const targets = waits.get(waiter.waiter) ?? [];
			targets.push(ref.displayName || ref.id);
			waits.set(waiter.waiter, targets);
		}
		const agents: OrganizationAgent[] = refs.map(ref => {
			const session = ref.session?.sessionManager.getSessionId();
			const actor = session ? actors.get(alias("native", session)) : undefined;
			const model = ref.session?.model;
			return { id: ref.id, name: ref.displayName || ref.id, parent: ref.parentId, actor: actor?.id,
				role: actor?.role ?? ref.kind, model: modelName(model?.provider, model?.id) ?? model?.id ?? ref.history?.resolvedModel,
				effort: ref.session?.thinkingLevel, status: known(ref.status, agentStates),
				wait: waits.get(ref.id)?.join(" · "), result: ref.lifecycle?.acceptedAt ? "accepted" : ref.lifecycle?.responseAt ? "responded" : undefined };
		});
		const browser = organizationBrowser(researchValue, agents, tasks());
		const advisors = owner?.getAdvisorStatusOverview();
		const notes = branch.value?.notes;
		browser.sections.push(section(tr("Advisor  /  runtime and delivered findings"), [
				...advisors?.advisors.map((item, index) => `${index + 1}. ${term(known(item.status, advisorStates))}${item.isPaused ? tr(" (paused)") : ""}`
					+ tr`  ·  backlog ${item.backlog}  ·  ${tr(item.yielded ? "yielded" : "no yield observed")}`) ?? [],
				...(!advisors?.advisors.length ? [tr(advisors?.configured === false ? "Advisor disabled for this session." : "Advisor runtime unavailable.")] : []),
				notes ? tr`Bounded branch notes  ${notes.nit} nit · ${notes.concern} concern · ${notes.blocker} blocker` : tr("Branch review metadata pending."),
			tr("Alt+A Agent Hub  ·  /advisor status"), tr("y opens delivered Advisor findings"),
		]));
		return browser;
	}

	function workSections(now: number) {
		const jobs = owner?.getAsyncJobTree({ recentLimit: 10 }) ?? ctx.getAsyncJobSnapshot();
		const rows = jobs ? [...jobs.running, ...jobs.recent].slice(0, 20).map(job => {
			return `${job.id}  ${term(known(job.type, jobTypes))}  ·  ${term(known(job.status, jobStates))}  ·  ${age(job.startTime, job.endTime ?? now)}`;
		}) : [];
		return [section(tr("Session jobs · /jobs"), [
			tr("Press u for the workstation queue across sessions."),
			jobs ? { text: tr`${jobs.running.length} running  ·  ${jobs.recent.length} recent`, tone: jobs.running.length ? "accent" : "dim" }
				: { text: tr("Job manager unavailable."), tone: "warning" },
			...rows,
		]), hostSection()] as const;
	}

	function hostSection() {
		return section(tr("Host resources"), [
			hardware.host ? tr`CPU  ${percent(hardware.host.cpu)} busy  ·  ${hardware.host.cores} logical cores` : tr("CPU: sampling"),
			hardware.host ? `RAM  ${((hardware.host.total - hardware.host.free) / GIB).toFixed(1)} / ${(hardware.host.total / GIB).toFixed(1)} GiB` : tr("RAM: sampling"),
		]);
	}

	function projectSections(now: number) {
		const result = project.value?.state === "ready" ? project.value.value : undefined;
		const goal = owner?.getGoalModeState()?.goal;
		return [section(tr("Research handoff"), [
			result?.stateModified !== undefined ? tr`research/STATE.md · edited ${age(result.stateModified, now)} ago` : tr`Handoff source ${term(sourceState(project.value))}`,
			tr`Declared evidence index: ${term(result?.indexState ?? "pending")}`,
			goal ? tr`Native goal: ${term(goal.status)} · ${cell(goal.tokensUsed)} / ${cell(goal.tokenBudget)} tokens · ${cell(goal.timeUsedSeconds)} s` : tr("No live native goal exposed by this session."),
		]), section(tr("Evidence and run receipts"), [
			tr`${result?.receipts ?? UNKNOWN} receipt directories sampled${result?.capped ? tr(" · sample capped") : ""}`,
			...observedRows(result?.events ?? [], 12),
		]), section(tr("Scientific acceptance"), [
			...observedRows((ledger.value?.state === "ready" ? ledger.value.value.events : []).filter(event => event.kind === "science"), 8),
			tr("Execution success, an operator declaration and verified scientific acceptance are distinct."),
		])];
	}

	function contextSections(now: number) {
		const revision = owner?.contextUsageRevision;
		if (revision !== undefined && (!lastContext || lastContext.locale !== language() || (revision !== lastContext.revision && now - lastContext.at >= 1500))) {
			const c = isLocalAgentSession(owner!) ? owner!.getContextBreakdown() : undefined;
			const boundaries = c && getSessionCompactionBoundaries(owner!.settings, c.contextWindow, ctx.models.current());
			lastContext = { at: now, revision, locale: language(), section: section(tr("Context composition · native estimate"), c ? [
				tr`${cell(c.usedTokens)} / ${cell(c.contextWindow)} tokens · ${tr(c.anchored ? "provider anchored + local tail" : "local estimate")}`,
				tr`Messages ${cell(c.messagesTokens)} · tools ${cell(c.systemToolsTokens)} · skills ${cell(c.skillsTokens)}`,
				tr`Instructions ${cell(c.instructionFilesTokens)} · system ${cell(c.systemPromptTokens)} · system context ${cell(c.systemContextTokens)}`,
				boundaries ? tr`Auto threshold ${boundaries.thresholdPercent.toFixed(1)}% · speculation ${boundaries.speculationPercent?.toFixed(1) ?? UNKNOWN}%` : tr("No automatic boundary exposed."),
			] : [tr("Native breakdown unavailable for this session.")]) };
		}
		const events = branch.value?.events.filter(event => event.kind === "context") ?? [];
		const tool = events.findLast(event => event.label === "research_view" || event.label === "clm_packet");
		const carry = events.findLast(event => event.label === "Evidence Carry");
		return [lastContext?.section ?? section(tr("Context composition"), [tr("Native breakdown unavailable.")]),
			section(tr("Evidence admission"), [
				tr`CLM ${tr(process.env.OMP_CLM_MANIFEST ? "requested this launch" : "not requested this launch")} · ${tool ? term(tool.state) : tr("no result in sampled branch")}`,
				tr`Evidence Carry ${tr(process.env.OMP_RESEARCH_CARRY_PLAN ? "requested this launch" : "not requested this launch")} · ${carry ? term(carry.state) : tr("no admission receipt in sampled branch")}`,
			]), section(tr("Compaction and cache decisions"), [
				tr`${branch.value?.compactions ?? UNKNOWN} compactions in sampled branch · ${term(owner?.isCompacting ? "running" : owner?.compactionSpeculation ?? "runtime unknown")}`,
				...observedRows([...events, ...live.filter(event => event.kind === "context")], 16),
			])];
	}

	function memorySections() {
		const store = memory.value?.state === "ready" ? memory.value.value : undefined;
		const backend = owner && lookup("memory.backend")?.get(owner.settings);
		return [section(tr("Mnemopi · current project retain bank"), [
			tr`Backend ${typeof backend === "string" && ["off", "local", "mnemopi", "hindsight"].includes(backend) ? tr(backend) : UNKNOWN} · ${term(sourceState(memory.value))}`,
			store ? tr`${store.working} working · ${store.episodic} episodic${store.capped ? tr(" · recent metadata capped") : ""}` : tr("No readable project-scoped retain bank exposed. Shared banks are excluded."),
			tr`${branch.value?.recallChanges ?? UNKNOWN} recall-change deliveries in sampled branch`,
		]), section(tr("Retention, recall and revision"), observedRows([...(store?.events ?? []), ...(branch.value?.events.filter(event => event.kind === "memory") ?? [])], 16))];
	}

	function releaseHealthSection() {
		const current = incidents.value?.state === "ready" ? incidents.value.value : undefined;
		const rows = current?.rows.slice(0, 8).map(row => ({
			text: `${new Date(row.at * 1_000).toISOString().slice(0, 19)}Z · ${row.release} · ${row.component}: ${row.phase} · ${row.code}\n${row.id}`,
			tone: row.phase === "detected" ? "warning" as const : undefined,
		})) ?? [];
		const zh = language() === "zh-CN";
		return section(zh ? "发行健康 · 本机" : "Release health · workstation", [
			...(!current || current.partial ? [current ? (zh ? "只显示可校验的近期记录" : "Partial journal window") : sourceState(incidents.value)] : []),
			...(rows.length ? rows : current ? [zh ? "没有近期事件" : "No recent incidents"] : []),
		]);
	}

	function harnessSections() {
		const value = lab.value?.state === "ready" ? lab.value.value : undefined;
		const loop = operations.value?.state === "ready" ? operations.value.value : undefined;
		const localState = operations.value?.state === "unset" ? tr("No project task ledger. Nothing recorded.")
			: operations.value?.state === "unavailable" ? tr("Task ledger unavailable or bound to a different checkout.")
				: !loop ? tr("Reading project task ledger…") : loop.events.length === 0 ? tr("Ready · no qualifying review-gate block recorded yet.")
					: tr`${loop.retained} retained · ${loop.reused} reused · ${loop.negative} no-gain or rejected${loop.discarded ? tr` · ${loop.discarded} aged out` : ""}`;
		return [section(tr("Harness² · operational loop"), [localState, ...observedRows(loop?.events ?? [], 8)]),
			releaseHealthSection(),
			section(tr("Development Lab · optional"), [
				value ? tr`${term(value.selection)} · ${value.recent} recent development contrasts${value.capped ? tr(" · capped") : ""}`
					: lab.value?.state === "unset" ? tr("Optional · no Development Lab selected. Daily research is available.") : tr`Lab ${term(sourceState(lab.value))}`,
				...(value?.stable.map(row => tr`${row.model} stable revision ${row.revision} · Lab pointer`) ?? []),
				...observedRows(value?.events ?? [], 12),
			])];
	}

	function timeline(now: number, communication = false): Observation[] {
		if (indexed !== requests.value) {
			indexed = requests.value;
			indexEvents = indexed?.state === "ready" ? indexed.value.requests.map(row => requestObservation(row)) : [];
			indexedIds = new Set(indexEvents.map(event => event.id));
		}
		const projects = scope();
		const events = new Map<string, Observation>();
		const members = research.value?.state === "ready" ? research.value.value.members : [];
		const byActor = new Map(members.map(member => [member.id, member]));
		const bySession = new Map(members.flatMap(member => member.nativeSession ? [[member.nativeSession, member] as const] : []));
		const owners = taskOwners(ctx, tasks());
		const displayActor = (key: string) => {
			const member = byActor.get(key);
			const owner = owners.get(key);
			return member ? [member.name, key, term(member.role), owner?.model, owner?.effort ? term(owner.effort) : undefined].filter(Boolean).join(" · ") : key;
		};
		const add = (event: Observation) => {
			const member = !communication && event.origin === "agent" && event.actorSession ? bySession.get(event.actorSession) : undefined;
			const actor = member?.id ?? event.actor;
			const actorDisplay = actor && byActor.has(actor) ? displayActor(actor) : undefined;
			const recipientDisplay = event.recipients?.map(displayActor);
			events.set(event.id, { ...event, actor, actorDisplay, recipientDisplay, project: event.project ?? projects?.id });
		};
		for (const event of indexEvents) add(event);
		for (const event of live) add(event);
		for (const event of native.value?.state === "ready" ? native.value.value.events : []) {
			if (communication ? event.tree && event.session !== sessionTag : !indexedIds.has(event.id)) add(event);
		}
		for (const event of branch.value?.events ?? []) if (communication || !indexedIds.has(event.id)) add(event);
		for (const source of [ledger.value, project.value, memory.value, lab.value, operations.value, research.value, knowledge.value, linked.value]) {
			if (source?.state === "ready") for (const event of source.value.events) {
				if (source === ledger.value && event.kind === "communication") continue;
				add(event);
			}
		}
		const jobs = owner?.getAsyncJobTree({ recentLimit: 10 }) ?? ctx.getAsyncJobSnapshot();
		for (const job of [...(jobs?.running ?? []), ...(jobs?.recent ?? [])].slice(0, 32)) {
			const key = alias("job", job.id), state = known(job.status, jobStates);
			add({ id: `${key}:${state}`, at: job.endTime ?? job.startTime, source: "jobs", kind: "job", state, current: true, origin: "native",
				session: sessionTag, label: `${known(job.type, jobTypes)} · ${key}`, link: key,
				details: [`Native owner-tree snapshot · ${age(job.startTime, job.endTime ?? now)} elapsed`, "Completion is not proof that a wake was consumed."] });
		}
		const refs = registry.list().filter(ref => ref.id === ctx.agent.id || Boolean(rootFile && ref.sessionFile && sessionFileBelongsToRoot(ref.sessionFile, rootFile)));
		for (const ref of refs.slice(0, 64)) {
			const key = alias("agent", ref.id);
			const tag = ref.sessionFile ? sessionAlias(ref.sessionFile) : ref.id === ctx.agent.id ? sessionTag : undefined;
			add({ id: key, at: ref.createdAt, source: "registry", kind: "agent", state: known(ref.status, agentStates), current: true, actor: key,
				level: ref.kind !== "main" && ref.parentId ? "executed" : undefined,
				session: tag, agent: ref.id === ctx.agent.id ? "main" : "subagent", label: `Registered agent · ${key}`,
				model: modelName(ref.session?.model?.provider, ref.session?.model?.id), details: [ref.parentId ? `Parent ${alias("agent", ref.parentId)}` : "No parent exposed", "Status is current, not the state at creation."] });
		}
		return [...events.values()];
	}

	function healthSections() {
		const settings = owner?.settings;
		const healthSetting = (key: string) => {
			const value = settings && lookup(key)?.get(settings);
			return value === true ? "on" : value === false ? "off" : value === "on" || value === "off" || value === "auto" ? value : UNKNOWN;
		};
		const isolated = process.env.PI_CODING_AGENT_DIR && resolve(process.env.PI_CODING_AGENT_DIR) === resolve(getAgentDir());
		return [section(tr("Runtime health"), [
			`OMP ${VERSION}  ·  Bun ${Bun.version}  ·  ${process.platform}/${process.arch}`,
			tr`Research Ultra ${release}  ·  agent directory ${tr(isolated ? "matches launcher" : "unverified")}`,
			tr`Session owner  ${term(owner ? "verified" : "unavailable")}  ·  stats path ${tr(useDb ? "matched" : "unavailable")}`,
			tr(shortcutConflict ? "Alt+X is already bound. Use /research." : "Alt+X opens this panel. /research also works."),
			...(["projects", "queue", "knowledge", "network", "assets", "impact"] as const).flatMap(name => {
				const state = serviceHealth[name];
				return typeof state === "string" && ["ready", "uninitialized", "unenrolled", "disabled", "unavailable"].includes(state)
					? [{ text: `${name} · ${term(state)}`, tone: state === "unavailable" ? "warning" as const : undefined }] : [];
			}),
		]), section(tr("Effective policy"), [
			tr`Advisor ${tr(healthSetting("advisor.enabled"))}  ·  auto compaction ${tr(healthSetting("compaction.enabled"))}`,
			tr`Append-only context ${tr(healthSetting("provider.appendOnlyContext"))}  ·  cache warming ${tr(healthSetting("providers.cacheWarming"))}`,
			tr`Auto recall ${tr(healthSetting("mnemopi.autoRecall"))}  ·  auto retain ${tr(healthSetting("mnemopi.autoRetain"))}`,
		]), section(tr("Panel diagnostics"), [
			tr`Panel samples ${TICK_MS} ms  ·  disk I/O off the TUI thread`,
			tr`Synchronous sample  ${refreshCost.toFixed(2)} ms latest · ${refreshPeak.toFixed(2)} ms peak dispatch · ${projectionPeak.toFixed(2)} ms peak projection`,
			tr`Index ${term(sourceState(requests.value))} · ledger ${term(sourceState(ledger.value))} · memory ${term(sourceState(memory.value))} · Lab ${term(sourceState(lab.value))}`,
		]), releaseHealthSection()];
	}

	function overview(now: number) {
		const model = ctx.models.current();
		const name = modelName(model?.provider, model?.id) ?? (model ? tr("Custom model") : UNKNOWN);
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
		return [goalHeadline(goals.value), section(tr("Session"), [
			tr`Project tasks: ${taskBadge(tasks())}`,
			{ text: `${name} / ${term(effort)}   ·   ${tr(ctx.isIdle() ? "Idle" : "Working")}${ctx.hasPendingMessages() ? tr("  ·  follow-up queued") : ""}`, tone: "success" },
			tr`Sol ${live[0].recorded} · Astra ${live[1].recorded} settled model observations`,
			tr`Live generation  ${owner?.tokenRate.rate(now)?.toFixed(1) ?? UNKNOWN} tok/s (OMP meter)`,
		]), section(tr("Context budget  /  OMP estimate"), [
			tr`${cell(occupied)} / ${cell(cap)} tokens  ·  ${percent(share)}`,
			tr`Window headroom ${cell(cap !== undefined && occupied !== undefined ? Math.max(0, cap - occupied) : undefined)} tokens`,
			tr`Compaction  ${term(owner?.isCompacting ? "running" : owner?.compactionSpeculation ?? UNKNOWN)}`
				+ (boundaries ? tr`  ·  trigger at ${boundaries.thresholdPercent.toFixed(0)}%` : ""),
			last ? tr`Latest ${term(last.state)} · ${eventText(last.details[0] ?? UNKNOWN)}` : tr`${branch.value?.compactions ?? UNKNOWN} compactions recorded in sampled branch`,
		]), section(tr("Collaboration"), [
			tr`Advisor  ${advisors?.length ?? UNKNOWN} configured runtime(s)  ·  ${advisors?.reduce((sum, row) => sum + row.backlog, 0) ?? UNKNOWN} queued reviews`,
			tr`Main-session background jobs  ${jobs?.running.length ?? UNKNOWN} running`,
			tr("👥 counts running subagents · Alt+A opens Agent Hub"),
			tr("Team shows the active tree. Work shows jobs and host resources."),
		]), section(tr("Evidence"), [
			tr`Project index: ${term(sourceState(requests.value))} · project records, not provider attempt totals`,
			tr("i opens Scientific activity · t opens Timeline"),
		])];
	}

	function read(page: Page, selected?: string): Frame {
		if (page === "Network" || page === "Impact") {
			const browser = observatory.browser(page);
			return { note: tr`LOCAL · ${new Date(sampledAt).toLocaleTimeString("en-GB", { hour12: false })}`,
				sections: [], browser: page === "Impact" ? { ...browser, sections: [...browser.sections, releaseHealthSection()] } : browser };
		}
		if (page === "Principles" || page === "Knowledge") return { note: tr`LOCAL · ${new Date(sampledAt).toLocaleTimeString("en-GB", { hour12: false })}`,
			sections: [], browser: assets.browser(page) };
		const now = sampledAt;
		if (page === "Queue") {
			const source = workstation.value, host = hostSection(), reading = gpu.value;
			return { note: tr`LOCAL · ${new Date(now).toLocaleTimeString("en-GB", { hour12: false })}`,
				sections: [], queue: focus => queueBrowser(source, now, host, reading, focus),
				queueTask: focus => queueTaskTarget(source, focus, Date.now()) };
		}
		if (page === "Goal") return { note: tr`LOCAL · ${new Date(sampledAt).toLocaleTimeString("en-GB", { hour12: false })}`,
			sections: [], browser: goalBrowser(goals.value) };
		if (page === "Governance") return { note: tr`LOCAL · ${new Date(sampledAt).toLocaleTimeString("en-GB", { hour12: false })}`,
			sections: [], browser: behaviorBrowser(behavior.value) };
		const started = performance.now();
		const scoped = scope();
		const researchValue = research.value?.state === "ready" ? research.value.value : undefined;
		const needEvents = !["Work", "Overview", "Usage", "Health", "Hardware"].includes(page);
		const recorded = needEvents ? timeline(now, page === "Communication") : [];
		const local = recorded.filter(event => !event.project || event.project === scoped?.id);
		let sections: Section[];
		let browser: PanelBrowser | undefined;
		if (page === "Work") {
			const [jobs, host] = workSections(now);
			const summary = goals.value?.state === "ready" && goals.value.value.goals.length ? [goalHeadline(goals.value), jobs] : [jobs];
			const current = plan();
			const focus = selected ?? current.active?.shared?.task.id;
			const snapshot = withLiveTelemetry(tasks(), workstation.value?.state === "ready" ? workstation.value.value : undefined, scoped?.root, now);
			const [queue, ...details] = taskSections(snapshot, focus, now, true);
			const selectedTask = snapshot?.tasks.find(row => row.id === focus);
			const sample = admissionGpuSample(selectedTask?.admission);
			const taskDetails = [...taskResearchSections(researchValue, focus), ...observatory.delegates(focus, selectedTask?.revision, scoped?.root),
				...details, ...(sample ? [{ title: language() === "zh-CN" ? "任务 GPU 准入观测" : "Task GPU admission observation",
					rows: [{ text: sample }] }] : []), gpuSection(gpu.value, now), host];
			if (current.focus !== "whole" || current.stages.length || current.legacy || current.missing.length ||
				snapshot?.collaboration && (current.history.length || current.background)) {
				browser = planBrowser(current, focus, taskDetails, summary, formatPhaseDisplayName);
				if (selected !== undefined && selectedTask && !browser.rows.some(row => row.task === selected)) {
					browser = { ...browser, rows: [{ id: `task:${selected}`, task: selected, label: selectedTask.title, detail: taskDetails }, ...browser.rows] };
				}
				sections = [];
			} else sections = [...summary, queue, ...taskDetails];
		} else {
			sections = page === "Team" ? [] : page === "Usage" ? usageSections(now)
				: page === "Project" ? projectSections(now) : page === "Context" ? contextSections(now) : page === "Memory" ? memorySections()
					: page === "Harness" ? harnessSections() : page === "Hardware" ? hardware.sections(gpu.value, now)
						: page === "Timeline" || page === "Intelligence" || page === "Communication" ? [] : page === "Health" ? healthSections() : overview(now);
			if (page !== "Team" && (!researchValue || page === "Context")) sections.push(...collaborationSections(tasks(), page));
		}
		if (page === "Communication") browser = conversationBrowser(researchValue, local);
		if (page === "Team") browser = teamBrowser(researchValue);
		if (researchValue && page === "Harness" && researchValue.harness.length) browser = researchBrowser(page, researchValue, sections);
		if (researchValue && page === "Project" && researchValue.questions.length) browser = researchBrowser(page, researchValue, sections);
		const events = page === "Timeline" ? recorded : undefined;
		const capped = Boolean(branch.value?.capped || (requests.value?.state === "ready" && requests.value.value.capped)
			|| (ledger.value?.state === "ready" && ledger.value.value.capped) || (lab.value?.state === "ready" && lab.value.value.capped)
			|| (project.value?.state === "ready" && project.value.value.capped) || (memory.value?.state === "ready" && memory.value.value.capped)
			|| (operations.value?.state === "ready" && operations.value.value.discarded > 0) || researchValue?.capped
			|| (native.value?.state === "ready" && native.value.value.capped) || (linked.value?.state === "ready" && linked.value.value.capped));
		if (page !== "Timeline" && page !== "Communication" && needEvents) {
			const branchEvents = branch.value?.events ?? [];
			const current = branchEvents.filter(event => event.level || event.kind === "memory");
			const knownSetting = (key: string) => { const value = owner && lookup(key)?.get(owner.settings); return typeof value === "boolean" ? value : undefined; };
			const registered = registry.list().filter(ref => ref.id === ctx.agent.id || Boolean(rootFile && ref.sessionFile && sessionFileBelongsToRoot(ref.sessionFile, rootFile)));
			const sources: IntelligenceSources = { scope: selectedScope(), research: research.value, linked: linked.value,
				native: term(sourceState(native.value)), journal: term(branch.value ? "ready" : "unavailable"),
				nativeJournals: native.value?.state === "ready" ? native.value.value.coverage?.journals : undefined,
				capped, concurrent: registered.length ? registered.filter(ref => ref.status === "running").length : undefined,
				enabled: [process.env.OMP_RU_PROJECT_ROOT ? true : undefined, undefined, process.env.OMP_RU_KNOWLEDGE_DB ? true : undefined,
					process.env.OMP_CLM_MANIFEST || process.env.OMP_RESEARCH_CARRY_PLAN ? true : knownSetting("compaction.enabled"),
					owner?.settings ? lookup("memory.backend")?.get(owner.settings) !== "off" : undefined, undefined, knownSetting("advisor.enabled")],
				applicable: [researchValue?.members.length ? true : undefined, researchValue?.harness.length || operations.value?.state === "ready" && operations.value.value.events.length ? true : undefined,
					knowledge.value?.state === "ready" ? true : undefined, owner?.contextUsageRevision !== undefined ? true : undefined,
					memory.value?.state === "ready" || current.some(event => event.kind === "memory") ? true : undefined, researchValue?.questions.length ? true : undefined],
			};
			if (page === "Intelligence") browser = mechanismBrowser(sources, local, now);
			else if (page !== "Team") sections.push(...intelligenceSections(page, sources, local, now));
		}
		projectionPeak = Math.max(projectionPeak, performance.now() - started);
		const scopes = scoped ? [{ id: scoped.id, title: scoped.id }, ...(linked.value?.state === "ready" ? linked.value.value.projects : [])] : undefined;
		return { note: tr`LOCAL · ${new Date(sampledAt).toLocaleTimeString("en-GB", { hour12: false })}`, sections, browser, events, scopes,
			coverage: events ? tr`${tr(capped ? "Bounded / partial" : "Recorded evidence")} · Index ${term(sourceState(requests.value))} · Ledger ${term(sourceState(ledger.value))} · Harness ${term(sourceState(operations.value))} · Lab ${term(sourceState(lab.value))} · Bank ${term(sourceState(memory.value))}` : undefined };
	}
	return { read, refresh, taskIds: () => tasks()?.tasks.map(row => row.id) ?? (research.value?.state === "ready" ? research.value.value.tasks.map(row => row.id) : []) };
}

export default function controlCenter(pi: ExtensionAPI) {
	const configuredRelease = process.env.OMP_RU_RELEASE;
	if (!configuredRelease || !/^\d+\.\d+\.\d+(?:-[a-z0-9.-]+)?$/.test(configuredRelease)) return;
	const release = configuredRelease;
	const todoOnly = process.env.OMP_RU_TODO_ONLY === "1";
	// OMP loads extensions eagerly to resolve CLI flags, including on warm starts.
	// A launch selecting the native dock needs this port before InteractiveMode initializes.
	pi.registerFlag(DOCK_FLAG, { type: "boolean", description: "Show the Research Ultra plan in OMP's native Todo dock" });
	installTodoDockPort();
	let usage = new UsageLog();
	const live: Observation[] = [];
	let serial = 0;
	const preference = resolve(getAgentDir(), "research-ultra-ui.json");
	const todoFile = resolve(getAgentDir(), "research-ultra-todo-ui.json");
	const todoPreference = signal<TodoPreferences>({ mode: "compact" });
	let todoChanges = Promise.resolve(), todoChosen = false;
	const initialTodo = readUiPreference(todoFile, todoPreferenceLimit).then(saved => {
		if (!saved || todoChosen) return;
		todoPreference.set({ mode: saved.mode === "standard" ? "standard" : "compact" });
	});
	function setTodoPreference(patch: Partial<TodoPreferences>, ctx: ExtensionContext) {
		todoChosen = true;
		const next = { ...todoPreference(), ...patch };
		todoPreference.set(next);
		todoChanges = todoChanges.then(() => saveUiPreference(todoFile, next as unknown as Record<string, unknown>, todoPreferenceLimit)).catch(() => {
			ctx.ui.notify(tr("Todo display preference could not be saved."), "warning");
		});
	}
	let languageChanges = Promise.resolve();
	let languageChosen = false;
	const initialLanguage = readLanguage(preference).then(value => { if (!languageChosen) setLanguage(value); });
	function selectLanguage(value: Language, ctx: ExtensionContext) {
		languageChosen = true;
		setLanguage(value);
		languageChanges = languageChanges.then(() => saveLanguage(preference, value)).catch(() => {
			ctx.ui.notify(tr("Language preference could not be saved."), "warning");
		});
	}
	function observe(ctx: ExtensionContext, kind: Observation["kind"], label: string, state: string, details: string[], origin: Observation["origin"] = "native", level?: Observation["level"]) {
		if (!runContext(ctx)) return;
		const file = ctx.sessionManager.getSessionFile();
		live.push({ id: `live:${++serial}`, at: Date.now(), current: true, kind, source: "live", label, state, origin, level,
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
		const selectedScope = signal<Source<ProjectScope> | undefined>(undefined);
		const sharedTodo = signal<TodoView | undefined>(undefined);
		const rootHint = process.env.OMP_RU_CENTER_ROOT ?? process.env.OMP_RU_PROJECT_ROOT;
		let path = resolve(rootHint ?? ctx.cwd, ".ru-tasks", "state.sqlite");
		const checkout = signal(createHash("sha256").update(path).digest("hex"));
		let lastScope = 0;
		let scopePending = false;
		let pending = false;
		let overlay: AbortController | undefined;
		let sampleDashboard: (() => void) | undefined;
		let lastDisk = 0;

		const collapsed = new UiNode("col", { children: () => [
			textNode(tr`${shortcutConflict ? "/research" : "Alt+X"} open · /jobs · RU ${release}`, "accent"),
		] });
		const dock = pi.getFlag(DOCK_FLAG) === true ? connectTodoDock(ctx, {
			shared: sharedTodo,
			checkout,
			detailed: () => todoPreference().mode === "standard",
			open: (task, history) => { void open("Work", false, task, history); },
			signal: lifetime.signal,
		}) : undefined;
		async function changeQueue(id: string, change: QueueChange, expected?: number | QueueTaskTarget): Promise<Row> {
			const { OMP_RU_TASK_PYTHON: python, OMP_RU_TASK_DRIVER: driver } = process.env;
			if (!python || !driver || !isAbsolute(python) || !isAbsolute(driver)) {
				return { text: tr("Workstation queue controls unavailable."), tone: "warning" };
			}
			const action = typeof change === "number" ? "priority" : change === "withdraw" ? "withdraw" : "move";
			const zh = language() === "zh-CN";
			const target = typeof expected === "object" ? expected : undefined;
			if (target && action === "move") return { text: zh ? "批次排名只接受整个批次。" : "Select a batch to change its dispatch rank.", tone: "warning" };
			try {
				const child = Bun.spawn([python, "-B", driver, "queue", action, id, ...(action === "withdraw" ? [] : [String(change)]),
					...(target ? ["--task", target.task, "--expected-digest", target.digest] :
						typeof expected === "number" ? ["--expected-rank", String(expected)] : [])], {
					stdin: "ignore", stdout: "pipe", stderr: "pipe", signal: AbortSignal.any([lifetime.signal, AbortSignal.timeout(5000)]),
				});
				const [code, out, err] = await Promise.all([child.exited, new Response(child.stdout).text(), new Response(child.stderr).text()]);
				if (code !== 0) {
					if (target) return { text: zh ? `任务 ${target.task} 的状态已变化或不可确认，请刷新队列。` :
						`Task ${target.task} could not be updated. Refresh the queue to check its state.`, tone: "warning" };
					const message = err.trim();
					if (message === "Research Ultra: queue rank changed; refresh before retrying") {
						return { text: zh ? `批次 ${id} 的排名已变化，请查看最新排名后重试。` : `Batch ${id}: pending rank changed. Review the latest rank before retrying.`, tone: "warning" };
					}
					if (message === "Research Ultra: only a waiting workstation job can be withdrawn") {
						return { text: zh ? `批次 ${id} 已不在等待中，撤回未生效。` : `Batch ${id}: withdrawal refused because the batch is no longer waiting.`, tone: "warning" };
					}
					if (message === "Research Ultra: only a workstation job with pending work can change rank") {
						return { text: zh ? `批次 ${id} 已无待派发排名。` : `Batch ${id}: no pending dispatch rank remains.`, tone: "warning" };
					}
					throw new Error("queue result unavailable");
				}
				const result = JSON.parse(out) as { id: string; action: string; state: string; task?: string; digest?: string;
					previous_rank: number; rank: number | null; previous_priority: number; priority: number };
				if (target) {
					if (result.id !== id || result.task !== target.task || result.digest !== target.digest || result.action !== action) throw new Error("invalid task queue receipt");
					if (action === "withdraw" && result.state === "withdrawn") return {
						text: zh ? `已撤回 ${target.task}` : `Withdrawn ${target.task}`, tone: "success" };
					if (action !== "priority" || result.state !== "queued" || result.priority !== change ||
						!Number.isInteger(result.previous_priority)) throw new Error("invalid task priority receipt");
					const priority = result.previous_priority === result.priority ? String(result.priority) : `${result.previous_priority} → ${result.priority}`;
					return { text: zh ? `任务 ${target.task} · 优先级 ${priority}` : `Task ${target.task} · priority ${priority}`, tone: "success" };
				}
				if (result.id !== id || result.action !== (action === "move" ? change : action) ||
					!Number.isSafeInteger(result.previous_rank) || result.previous_rank < 1) throw new Error("invalid queue receipt");
				if (result.state === "withdrawn" && result.rank === null && action === "withdraw") {
					return { text: zh ? `已撤回等待批次 ${id}（原排名 #${result.previous_rank}）` : `Withdrawn ${id} (was pending #${result.previous_rank})`, tone: "success" };
				}
				if (action === "withdraw" || result.rank === null || !Number.isSafeInteger(result.rank) || result.rank < 1 ||
					!Number.isInteger(result.previous_priority) || !Number.isInteger(result.priority)) throw new Error("invalid queue receipt");
				const rank = result.previous_rank === result.rank ? `#${result.rank}` : `#${result.previous_rank} → #${result.rank}`;
				const priority = result.previous_priority === result.priority ? `${result.priority}` : `${result.previous_priority} → ${result.priority}`;
				return { text: zh ? `批次 ${id} · 待派发排名 ${rank} · 优先级 ${priority}` : `Batch ${id} · pending rank ${rank} · priority ${priority}`, tone: "success" };
			} catch {
				const subject = target?.task ?? id;
				return { text: zh ? `暂无法核对 ${subject} 的更新结果，请刷新队列。` : `Cannot verify the update for ${subject}. Refresh the queue to check.`, tone: "warning" };
			}
		}
		async function open(initial: Page = "Overview", help = false, initialTask?: string, initialHistory = false) {
			await Promise.all([initialLanguage, initialTodo]);
			if (overlay || lifetime.signal.aborted) return;
			const view = new AbortController();
			overlay = view;
			let editor: { page: "Goal" | "Governance"; selection?: string } | undefined;
			const unavailable = () => {
				view.abort();
				ctx.ui.notify(tr("Research Ultra control center is unavailable."), "warning");
			};
			try {
				const reader = createReader(ctx, pi, usage, release, view.signal, shortcutConflict, tasks, selectedScope,
					() => dock?.plan() ?? unifiedPlan([], sharedTodo(), ctx.sessionManager.getSessionId(), EMPTY_PLAN), worker.read, live);
				lastDisk = 0;
				tick();
				await ctx.ui.custom<void>((host, _theme, _keymap, done) => {
					const panel = createPanel(host, {
						...reader, initial, initialTask, initialHistory, help, release, shortcut: shortcutConflict ? undefined : SHORTCUT,
						signal: view.signal, close: () => done(undefined), unavailable,
						changeLanguage: () => { selectLanguage(language() === "en" ? "zh-CN" : "en", ctx); },
						changeQueue,
						changeTodoFocus: dock?.cycleFocus,
						openNetworkSession: target => { void openReadyNetworkSession(ctx, target, lifetime.signal); },
						openWorkbench: page => { void openAssetWorkbench(ctx, page, lifetime.signal); },
						editResearch: (page, selection) => { editor = { page, selection }; done(undefined); },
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
			if (editor && !lifetime.signal.aborted) {
				const edit = editor.page === "Goal" ? editGoal : editBehavior;
				await edit(ctx, lifetime.signal, editor.selection);
				void open(editor.page);
			}
		}
		if (!todoOnly) {
			ctx.ui.setWidget(NS, () => collapsed);
			ctx.ui.setStatus(NS, shortcutConflict ? `RU ${release} /research` : `RU ${release} Alt+X`);
		}

		const toggle = () => {
			if (overlay) overlay.abort();
			else void open();
		};
		// A free Alt+X switches views even when the terminal is focused away from the composer.
		const removeInput = todoOnly || shortcutConflict ? undefined : ctx.ui.onTerminalInput(raw => {
			if (raw.length > 32 || raw[0] !== "\x1b") return undefined;
			const key = decodeKey(raw, { kitty: true, backspaceIsCtrl: false });
			if (key?.id !== SHORTCUT) return undefined;
			if (key.kind === "press") toggle();
			return { consume: true };
		});

		const tick = () => {
			if (lifetime.signal.aborted) return;
			const now = Date.now();
			dock?.refresh();
			sampleDashboard?.();
			if (!scopePending && now - lastScope >= DISK_MS) {
				lastScope = now;
				scopePending = true;
				worker.read("scope", ctx.cwd, now, value => {
					scopePending = false;
					if (lifetime.signal.aborted || value.state === "same") return;
					const next = value as Source<ProjectScope>;
					selectedScope.set(next);
					if (next.state !== "ready") {
						tasks.set(undefined);
						sharedTodo.set(undefined);
						return;
					}
					const candidate = resolve(next.value.root, ".ru-tasks", "state.sqlite");
					if (candidate !== path) {
						path = candidate;
						checkout.set(createHash("sha256").update(path).digest("hex"));
						lastDisk = 0;
						tasks.set(undefined);
						sharedTodo.set(undefined);
					}
				}, process.env.OMP_RU_CENTER_ROOT ?? process.env.OMP_RU_PROJECT_ROOT);
			}
			if (selectedScope()?.state !== "ready" || pending || now - lastDisk < TICK_MS) return;
			lastDisk = now;
			pending = true;
			const requestedPath = path;
			worker.read("tasks", requestedPath, now, value => {
				pending = false;
				if (lifetime.signal.aborted || requestedPath !== path || selectedScope()?.state !== "ready") return;
				if (value.state === "ready") {
					const next = value.value as TaskSnapshot;
					tasks.set(next);
					sharedTodo.set(todoView(next, taskOwners(ctx, next)));
				} else if (value.state === "same") {
					const existing = tasks();
					const current = sharedTodo();
					if (existing && current) {
						const owners = taskOwners(ctx, existing);
						if ([...current.nodes.values()].some(node => node.owner && owners.get(node.owner.id)?.status !== node.owner.status)) sharedTodo.set(todoView(existing, owners));
					}
				} else { tasks.set(undefined); sharedTodo.set(undefined); }
			});
		};
		const timer = setInterval(tick, TICK_MS);
		timer.unref?.();
		const command = (name: string) => {
			if (!name) { toggle(); return; }
			if (name === "close") { overlay?.abort(); return; }
			if (name === "help") { void open("Overview", true); return; }
			if (name === "progress") { void open("Work"); return; }
			if (name === "rpg" || name === "rkg") { void open(name === "rpg" ? "Principles" : "Knowledge"); return; }
			if (name === "goal edit") { if (!overlay) void editGoal(ctx, lifetime.signal).then(() => open("Goal")); return; }
			if (name === "governance edit") { if (!overlay) void editBehavior(ctx, lifetime.signal).then(() => open("Governance")); return; }
			if (name === "rpg manage" || name === "rkg manage") {
				void openAssetWorkbench(ctx, name.startsWith("rpg") ? "Principles" : "Knowledge", lifetime.signal);
				return;
			}
			if (name === "language" || name.startsWith("language ")) {
				const requested = name.split(/\s+/)[1];
				if (requested && requested !== "zh-cn" && requested !== "en") { ctx.ui.notify(tr("Use /research language [zh-CN|en]."), "info"); return; }
				const value = requested === "en" || (!requested && language() === "zh-CN") ? "en" : "zh-CN";
				selectLanguage(value, ctx);
				tick();
				ctx.ui.notify(tr`Control Center language: ${value === "en" ? "English" : "简体中文"}`, "info");
				return;
			}
			if (name === "todo" || name.startsWith("todo ")) {
				const option = name.split(/\s+/)[1];
				if (option === "compact" || option === "standard") setTodoPreference({ mode: option }, ctx);
				else if (!option || taskId.test(option)) void open("Work", false, option);
				else ctx.ui.notify("/research todo [task-id|compact|standard]", "info");
				return;
			}
			if (name.startsWith("queue ")) {
				const match = /^queue (move|priority|withdraw) ([a-f0-9]{12})(?: (top|up|down|bottom|withdraw|[-+]?\d{1,3}))?(?: --expected-rank ([1-9]\d*))?$/.exec(name);
				const [, action, id, value, rank] = match ?? [];
				const priority = Number(value);
				const expected = rank === undefined ? undefined : Number(rank);
				let change: QueueChange | undefined;
				if (action === "withdraw" && value === undefined) change = "withdraw";
				else if (action === "move" && (value === "withdraw" || value === "top" || value === "up" || value === "down" || value === "bottom")) change = value;
				else if (action === "priority" && Number.isInteger(priority) && Math.abs(priority) <= 100) change = priority;
				if (id && change !== undefined && (expected === undefined || Number.isSafeInteger(expected))) {
					void changeQueue(id, change, expected).then(reply => ctx.ui.notify(reply.text, reply.tone === "warning" ? "warning" : "info"));
				} else {
					ctx.ui.notify(language() === "zh-CN" ? "使用 /research queue move <ID> <top|up|down|bottom>、priority <ID> <-100…100> 或 withdraw <ID>。可加 --expected-rank N。"
						: "Use /research queue move <ID> <top|up|down|bottom>, priority <ID> <-100…100>, or withdraw <ID>. Add --expected-rank N to guard the observed rank.", "info");
				}
				return;
			}
			if (name === "run" || name.startsWith("run ")) {
				if (lifetime.signal.aborted) return;
				const tokens = name.split(/\s+/).slice(1);
				const priority = tokens[0] === "--priority" ? Number(tokens.splice(0, 2)[1]) : undefined;
				if (priority !== undefined && (!Number.isInteger(priority) || Math.abs(priority) > 100)) {
					ctx.ui.notify(tr("Use /research run [--priority -100…100] <approved task ID>."), "warning");
					return;
				}
				void launchWave(ctx, tokens, undefined, tr, { priority, wait: tokens.length > 0, signal: lifetime.signal }).then(result => {
					if (!lifetime.signal.aborted) observe(ctx, "task", "User workflow request", result.state, [], "user", "invoked");
				});
				return;
			}
			const page = PAGES.find(value => value.toLowerCase() === name);
			if (page) void open(page);
			else ctx.ui.notify(tr`Use /research [${PAGES.map(item => item.toLowerCase()).join("|")}|help|close|run|language|todo]`, "info");
		};
		session = { command, dispose: () => {
			lifetime.abort(); overlay?.abort(); worker.stop(); clearInterval(timer); dock?.dispose();
			removeInput?.(); ctx.ui.setWidget(NS, undefined); ctx.ui.setStatus(NS, undefined);
		} };
		queueMicrotask(tick);
	}

	if (!todoOnly) pi.registerCommand("research", { description: "打开科研控制中心 / Toggle the Research Ultra Control Center", handler: async (args, ctx) => {
		if (!runContext(ctx)) return;
		await initialLanguage;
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
