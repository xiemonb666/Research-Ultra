import type { ExtensionAPI, ExtensionContext } from "@oh-my-pi/pi-coding-agent";
import type { AgentSession } from "@oh-my-pi/pi-coding-agent/session/agent-session";
import { Database } from "bun:sqlite";
import { lstatSync, realpathSync, watch, type FSWatcher } from "node:fs";
import { isAbsolute, join } from "node:path";
import type { launchWave } from "./control_center_wave";
import type { ProjectInstruction } from "./research_instructions";
import { inProject, projectRequest, type ProjectActor, type ProjectDriver } from "./research_project_client";

const OVERLAY = "research-ultra:behavior:v1";
const GOAL_WORKFLOW = "research-ultra:goal-workflow:v1";
const GOAL_CONTINUATION = "research-ultra:goal-continuation:v1";
const GOAL_GUIDANCE = "Research Ultra goal workflow for the main Agent: For substantive user research, use research_project join if needed and research_lookup goal to reuse relevant goals. " +
	"Use goal_create for each independently verifiable outcome, with a named title, written criterion and concrete next action. Use an exact accuracy protocol only when justified. " +
	"Use goal_focus only when starting, switching, or explicitly resuming work at an exact goal revision. Browsing or explaining another goal uses research_lookup goal and leaves the work focus in place. Link existing Todo task revisions before delegating or executing work. " +
	"Continue within current permissions. Use goal_complete once a deliverable is independently reviewed against its exact criterion. Report open or blocked goals and their next actions separately from completed goals. " +
	"Answer mid-task user messages first, then continue eligible work for the same goal unless the user pauses, stops, or changes scope. " +
	"Keep quick questions and routine requests lightweight.";
const FOLLOW_UP_GUIDANCE = "Keep the current work focus. The initial run can authorize one bounded science step after a read-only follow-up. Use goal_continue {id,revision,pause:true} for pause or stop. Use goal_patch with hold:true for a material revision awaiting approval. An ambiguous follow-up clears automatic continuation. Use goal_continue to stage work that the latest user input explicitly authorizes.";
const STEP_FIELDS = { id: true, revision: true, question: true, remaining: true, mode: true } as const;
const WORK_SUBJECT = /(?:experiment|run|goal|task|control|work)/u.source;
const ENGLISH_TOPIC = `(?:(?:the|our|my|a) )?(?:(?:current|latest|last|quick) )?(?:${WORK_SUBJECT} )?` +
	`(?:progress|status|results?|evidence|reason|basis|(?:progress |status )?updates?)(?: (?:on|of|for) (?:the|our|this) ${WORK_SUBJECT})?`;
const CHINESE_TOPIC = /(?:(?:当前|目前|现在|最新|这个|另一个)的?)?(?:(?:实验|任务|目标|对照)的?)?(?:进度|进展|状态|结果|证据|依据)/u.source;
// Match the entire observational request before spending an earlier run's grant.
const READ_ONLY_REQUESTS = [
	new RegExp(`^(?:(?:please )?(?:show (?:me )?|give me |report |summari[sz]e |explain )|` +
		`(?:can|could|may) i (?:see|view) |(?:can|could|would) you (?:show me |give me |report |summari[sz]e |explain ))${ENGLISH_TOPIC}[.!?]?$`, "iu"),
	new RegExp(`^(?:what (?:is|are|was|were) ${ENGLISH_TOPIC}|(?:any )?(?:updates?|progress|status))\\?$`, "iu"),
	/^what did (?:the |this |that )?(?:other |current |first |second )?(?:goal|experiment|run|task|control) (?:conclude|find|show)(?:,? and what evidence supports it)?\?$/iu,
	/^what evidence (?:is (?:left|available)|supports (?:it|the results?))\?$/iu,
	/^where did (?:the )?(?:last |current )?(?:numbers?|results?|evidence|data) come from\?$/iu,
	new RegExp(`^how (?:is (?:it|the ${WORK_SUBJECT}) going|did the ${WORK_SUBJECT} go|much progress have (?:we|you) made)\\?$`, "iu"),
	new RegExp(`^(?:请[ \\t]*)?(?:汇报|报告|说说|说一下|说明|解释|查看|看看)(?:一下)?[ \\t]*${CHINESE_TOPIC}(?:[、和及与]${CHINESE_TOPIC})?[。！？.!?]?$`, "u"),
	new RegExp(`^(?:${CHINESE_TOPIC}(?:怎么样了?|如何|是什么)|(?:现在|目前)?(?:做到|跑到|进行到)哪一步了?)[？?]$`, "u"),
];
const READ_TIMEOUT_MS = 1000;
const CONTINUATION_READ_TIMEOUT_MS = 2500;
const CACHE_MS = 15_000;
const FAILURE_MS = 2000;
const OBSERVE_DELAY_MS = 250;
const BRIEF = { brief: true, context: true } as const;
const CORE = "Consider structurally different explanations and approaches, including outside the current implementation. " +
	"Carry out a bounded check that can change the decision using the grants and resources already available. " +
	"Match effort and risk to the stage. Record exactly what ran, source versions, observations and counterevidence. " +
	"Keep exploratory findings provisional and require independent confirmation for promotion.";
const MODES = {
	"radical-exploration": "Seek a structural alternative with a plausible mechanism and give it a cheap falsification check.",
	"rapid-validation": "Run the smallest authorized check that distinguishes the options. Keep the observation and its limit.",
	"mechanism-discovery": "Derive competing predictions, then test an intervention or counterexample that distinguishes the mechanisms.",
	integration: "Compose the supported mechanisms and test their boundaries and interactions against a shared baseline.",
	"scientific-confirmation": "Use a frozen question, protocol, evidence and acceptance criteria. Keep confirmation independent and report disconfirming cases.",
} as const;
const SOURCES = {
	"operator-override": "operator override", rpg: "approved RPG rule", "operator-strategy": "operator strategy",
	goal: "released goal", discovery: "released discovery", default: "project default", evidence: "project evidence",
} as const;
const RPG_SCOPES = { global: true, project: true, stage: true, session: true } as const;
const OBSERVED_ACTIONS = {
	join: true, define: true, revise: true, reopen: true, assign: true, claim: true, finish: true, release: true, cancel: true, transfer: true, park: true,
	science_question: true, science_experiment: true, harness_enroll: true, harness_stage: true, harness_transfer: true,
	goal_create: true, goal_focus: true, goal_link: true, goal_complete: true,
	goal_patch: true, goal_candidate: true, goal_note: true, goal_score: true, behavior_respond: true,
} as const;

type Mode = keyof typeof MODES;
type Source = keyof typeof SOURCES;
type Versioned = { id: string; version: number };
type Question = { id: string; version: string };
type Rule = Versioned & { scope: keyof typeof RPG_SCOPES };
type Scope = { project: string; session: string; question: string | null; focus: string | null };
interface GoalRef { id: string; revision: number }
interface GoalWork { goal: GoalRef; paused: boolean; authorization?: RunContinuation }
interface RunContinuation { step: ScienceStep; user: string; job: string; consumed: boolean }
interface HostedInput {
	text: string;
	anchor: string | null;
	prior?: GoalWork;
	readOnly: boolean;
	lifetime: AbortController;
	closed?: boolean;
	nativeContinuation?: boolean;
	stop?: { timestamp: number; signal: AbortSignal };
	intent?: Continuation;
}
interface ScienceStep {
	goal: GoalRef;
	question: string;
	remaining: { seconds: number; quota: 0; gpu_seconds: 0 };
	mode?: "exploration" | "investigation" | "confirmation";
}
interface Continuation {
	work: GoalWork;
	user: string;
	step: ScienceStep;
	consumed: boolean;
	authorization?: RunContinuation;
}
interface ContinuationReport {
	goal: GoalRef;
	status: "registered" | "blocked" | "paused";
	reason?: string;
	task?: string;
	authorizedBy?: { user: string; job: string };
	job?: string;
}
interface Pointer {
	schema: 1;
	scope: Scope;
	session: string;
	cursor: string;
	version: string;
	revision: number;
	mode: Mode;
	source: Source;
	rule?: Rule;
	stage?: Versioned;
	goal?: Versioned;
	question?: Question;
	task?: Versioned;
	intervention?: { id: string; type: string; state: "suggested" | "accepted" };
}
interface Overlay {
	role: "custom";
	customType: typeof OVERLAY;
	content: string;
	details: Pointer;
	attribution: "agent";
	display: false;
	timestamp: 0;
}
export interface BehaviorIdentity {
	origin: ProjectActor;
	instance?: string;
	generation?: number;
	parents?: readonly { native: string; session: string; instance: string; generation: number }[];
}
interface Projection { recheck: number; message?: Overlay; goalFocus?: Versioned }
interface Cache { stamp: string; at: number; until: number; message?: Overlay; goalFocus?: Versioned }
interface Attachment {
	identity: BehaviorIdentity;
	cwd: string;
	manager: ExtensionContext["sessionManager"];
	file: string | null | undefined;
	lifetime: AbortController;
	cache?: Cache;
	work?: GoalWork;
	input?: HostedInput;
	watcher?: Pick<FSWatcher, "close">;
	observedHead?: string;
	flight?: { stamp: string; promise: Promise<Cache | undefined> };
}
interface Target { ctx: ExtensionContext; attachment: Attachment; leaf: string | null }
interface Services {
	inProject(project: ProjectDriver, ctx: Pick<ExtensionContext, "cwd">): Promise<boolean>;
	stamp(project: ProjectDriver): string | undefined;
	head(project: ProjectDriver): string | undefined;
	watch(project: ProjectDriver, changed: () => void, lost: () => void): Pick<FSWatcher, "close"> | undefined;
	now(): number;
	request(project: ProjectDriver, origin: ProjectActor, action: "behavior" | "behavior_startup" | "behavior_observe" | "goal" | "discovery",
		data: object, signal: AbortSignal): Promise<unknown>;
}
interface NativeContinuation {
	owner(ctx: ExtensionContext): AgentSession | undefined;
	launch: typeof launchWave;
}

function fileStamp(path: string, optional?: "wal" | "signal") {
	const stat = lstatSync(path, { bigint: true, throwIfNoEntry: false });
	if (optional && (!stat || optional === "wal" && stat.isFile() && stat.size <= 32n)) return "absent";
	if (!stat?.isFile() || (!optional && realpathSync(path) !== path)) throw new Error("Behavior source is unavailable.");
	return `${stat.dev}:${stat.ino}:${stat.birthtimeNs}:${stat.size}:${stat.mtimeNs}:${stat.ctimeNs}`;
}

function sourceStamp(project: ProjectDriver) {
	const catalog = process.env.OMP_RU_ASSETS_DB, registry = process.env.OMP_RU_ASSETS_NETWORK;
	if (Boolean(catalog) !== Boolean(registry)) return;
	const dir = join(project.root, ".ru-tasks");
	const paths = new Set([join(dir, "state.sqlite"), catalog, registry, process.env.OMP_RU_NETWORK_DB]);
	try {
		const stamps = [fileStamp(join(dir, "events.signal"), "signal")];
		// Metadata only. The bridge authenticates the actor and projects behavior from committed data.
		// A WAL commit can leave the database file byte-identical until checkpointing.
		for (const path of paths) {
			if (!path) continue;
			if (!isAbsolute(path)) return;
			stamps.push(path, fileStamp(path), fileStamp(`${path}-wal`, "wal"));
		}
		return JSON.stringify(stamps);
	} catch {
		return undefined;
	}
}

function observationHead(project: ProjectDriver) {
	// Observe the committed cursor only. The Python projection decides which events are usable.
	const path = join(project.root, ".ru-tasks", "state.sqlite");
	const stat = lstatSync(path, { bigint: true });
	const db = new Database(path, { readonly: true, create: false });
	try {
		db.exec("PRAGMA busy_timeout=0; PRAGMA trusted_schema=OFF");
		const row = db.query<{ seq: number }, []>(`SELECT seq FROM events WHERE name NOT IN
			('behavior_suggested','behavior_deduplicated','behavior_expired','behavior_withdrawn') ORDER BY seq DESC LIMIT 1`).get();
		return row ? `${stat.dev}:${stat.ino}:${stat.birthtimeNs}:${row.seq}` : undefined;
	} finally {
		db.close();
	}
}

function watchCommits(project: ProjectDriver, changed: () => void, lost: () => void) {
	const directory = join(project.root, ".ru-tasks"), signal = join(directory, "events.signal");
	try {
		if (realpathSync(directory) !== directory) return;
		let seen = fileStamp(signal, "signal");
		const watcher = watch(directory, { persistent: false }, (_event, file) => {
			if (file !== "events.signal" && file !== null) return;
			try {
				const stamp = fileStamp(signal, "signal");
				if (stamp === "absent" || stamp === seen) return;
				seen = stamp;
				changed();
			} catch { /* The next durable tool or context boundary can check the ledger. */ }
		});
		watcher.on("error", () => watcher.close()).once("close", lost);
		return watcher;
	} catch {
		return undefined;
	}
}

const SERVICES: Services = { inProject, stamp: sourceStamp, head: observationHead, watch: watchCommits, now: Date.now, request: projectRequest };
const TOKEN = /^[A-Za-z0-9][A-Za-z0-9_.:/-]{0,127}$/;
const record = (value: unknown): Record<string, unknown> | undefined => value !== null && typeof value === "object" &&
	!Array.isArray(value) ? value as Record<string, unknown> : undefined;
const token = (value: unknown) => typeof value === "string" && TOKEN.test(value) ? value : undefined;
const version = (value: unknown) => typeof value === "number" && Number.isSafeInteger(value) && value > 0 ? value : undefined;
function versioned(value: unknown): Versioned | undefined {
	const item = record(value), id = token(item?.id), number = version(item?.version);
	return id && number !== undefined ? { id, version: number } : undefined;
}

function goalRef(value: unknown): GoalRef | undefined {
	const goal = record(value), id = token(goal?.id), revision = version(goal?.revision);
	return id && revision !== undefined ? { id, revision } : undefined;
}

function sameGoal(left: GoalRef, right: GoalRef | undefined) {
	return left.id === right?.id && left.revision === right?.revision;
}

function scienceStep(data: Record<string, unknown>, goal: GoalRef): ScienceStep | undefined {
	const question = token(data.question), remaining = record(data.remaining), { mode } = data;
	if (!question || !remaining || Object.keys(remaining).length !== 3 ||
		!Object.keys(data).every(key => Object.hasOwn(STEP_FIELDS, key)) ||
		typeof remaining.seconds !== "number" || !Number.isSafeInteger(remaining.seconds) || remaining.seconds <= 0 ||
		remaining.quota !== 0 || remaining.gpu_seconds !== 0 ||
		(mode !== undefined && mode !== "exploration" && mode !== "investigation" && mode !== "confirmation")) return;
	return { goal, question, remaining: { seconds: remaining.seconds, quota: 0, gpu_seconds: 0 }, ...(mode && { mode }) };
}

function nativeBlocker(owner: AgentSession, ctx: ExtensionContext, awaiting: boolean) {
	if (owner.isDisposed || owner.isAborting || owner.isSessionTransitioning || owner.agent.isPaused ||
		owner.isCompacting || owner.isBackgroundCompacting || !ctx.isIdle() || owner.hasAdmittedSubmission || ctx.hasPendingMessages() ||
		owner.agent.hasQueuedMessages() || owner.sessionManager.isOwnedElsewhere()) return "Native session or input changed.";
	const modes = ctx.sessionModes?.getState();
	if (owner.clientBridge?.deferAgentInitiatedTurns || owner.getGoalModeState() ||
		(modes && (modes.goal.status !== "inactive" || modes.plan.status !== "inactive" ||
			modes.loop.status !== "inactive" || modes.vibe.status !== "inactive"))) return "The current native mode controls continuation.";
	const budget = owner.sessionManager.getTurnBudget();
	if (owner.costGate.check() || (budget.total !== null && budget.spent >= budget.total)) return "Native budget exhausted.";
	const wakes = owner.wakeSources;
	if (!wakes) return awaiting || owner.isRunActive ? "The native wait ended." : undefined;
	if (!awaiting || !owner.isRunActive || wakes.queued || wakes.agents.length) return "A native continuation is pending.";
	// Only live jobs may be disregarded here. A queued delivery already owns the next
	// native turn. Discovery and the scheduler decide dependencies and reservations.
	const running = ctx.getAsyncJobSnapshot()?.running;
	if (!running || !wakes.jobs.length || !wakes.jobs.every(id => running.some(job => job.id === id))) {
		return "A native job delivery is pending.";
	}
}

function projection(value: unknown, origin: ProjectActor, now: number): Projection | undefined {
	const view = record(value), state = record(view?.state), scope = record(view?.scope), effective = record(view?.effective);
	const cursor = token(view?.cursor), project = token(scope?.project);
	if (!scope || !state || !effective || scope.session !== origin.root || !project || !cursor) return;
	const question = scope.question === null ? null : token(scope.question);
	const focus = scope.focus === null ? null : token(scope.focus);
	const revision = state.revision === 0 ? 0 : version(state.revision);
	if (question === undefined || focus === undefined || revision === undefined ||
		(state.setting !== "auto" && state.setting !== "override" && state.setting !== "pause")) return;
	const boundary = effective.recheckAt;
	if (boundary !== null && (typeof boundary !== "number" || !Number.isFinite(boundary))) return;
	const recheck = boundary === null ? Infinity : boundary * 1000;
	if (recheck <= now) return;
	const selected = record(view?.goalFocus), selectedRevision = version(selected?.revision);
	const goalFocus = focus && selected?.id === focus && selectedRevision !== undefined ? { id: focus, version: selectedRevision } : undefined;
	const mode = token(effective.mode), source = token(effective.source), key = token(effective.version);
	if (!mode || !source || !key || !Object.hasOwn(MODES, mode) || !Object.hasOwn(SOURCES, source) || state.setting === "pause") {
		return { recheck, goalFocus };
	}
	const ruleValue = versioned(effective.rule), ruleScope = record(effective.rule)?.scope;
	const rule = ruleValue && typeof ruleScope === "string" && Object.hasOwn(RPG_SCOPES, ruleScope)
		? { ...ruleValue, scope: ruleScope as Rule["scope"] } : undefined;
	if (source === "rpg" && !rule) return;
	const configured = version(state.configuredRevision) ?? revision;
	if (!rule && configured === 0) return { recheck, goalFocus };
	const stage = versioned(effective.stage), goal = versioned(effective.goal), task = versioned(effective.task);
	const query = record(effective.question), questionId = token(query?.id), questionVersion = token(query?.version);
	const inquiry = questionId && questionVersion ? { id: questionId, version: questionVersion } : undefined;
	const candidate = record(view?.candidate), id = token(candidate?.id), type = token(candidate?.type);
	const expires = candidate?.expires, status = candidate?.state;
	const expiresAt = expires == null ? Infinity : typeof expires === "number" && Number.isFinite(expires) ? expires * 1000 : 0;
	const intervention = (status === "suggested" || status === "accepted") && id && type && expiresAt > now
		? { id, type, state: status } : undefined;
	// The verified child startup view strips the intervention but retains its selected mode and expiry.
	if (source === "evidence" && !intervention && !(origin.depth > 0 && view?.policyOnly === true)) return;
	const pointer: Pointer = { schema: 1, scope: { project, session: origin.root, question, focus }, session: origin.session, cursor,
		version: key, revision, mode: mode as Mode, source: source as Source, rule, stage, goal, question: inquiry, task, intervention };
	const lines = ["Research Ultra behavior guidance (current scoped policy and advice).", CORE,
		`Mode ${pointer.mode} (${SOURCES[pointer.source]}, policy ${pointer.version.slice(0, 16)}). ${MODES[pointer.mode]}`];
	const selection = [stage && `stage ${stage.id}@${stage.version}`, goal && `goal ${goal.id}@${goal.version}`,
		inquiry && `question ${inquiry.id}@${inquiry.version}`, task && `task ${task.id}@${task.version}`].filter(Boolean);
	if (selection.length) lines.push(`Current scope ${selection.join(", ")}.`);
	if (rule) lines.push(`Applicable RPG mode rule ${rule.id}@${rule.version} (${rule.scope}). Guidance applies within current permissions and gates.`);
	if (intervention?.state === "suggested") lines.push(`Advisory ${intervention.type} (${intervention.id}). Open research_lookup behavior for its exact evidence and proposed action.`);
	return {
		recheck: intervention || source === "evidence" ? Math.min(recheck, expiresAt) : recheck,
		goalFocus,
		message: { role: "custom", customType: OVERLAY, content: lines.join("\n"), details: pointer,
			attribution: "agent", display: false, timestamp: 0 },
	};
}

function sameIdentity(left: BehaviorIdentity, right: BehaviorIdentity | undefined) {
	if (!right || left.instance !== right.instance || left.generation !== right.generation) return false;
	const a = left.origin, b = right.origin;
	if (a.session !== b.session || a.root !== b.root || a.native !== b.native || a.depth !== b.depth ||
		a.role !== b.role || a.parent !== b.parent) return false;
	const parents = right.parents;
	if (!left.parents || !parents) return left.parents === parents;
	return left.parents.length === parents.length && left.parents.every((parent, index) => {
		const current = parents[index]!;
		return parent.native === current.native && parent.session === current.session && parent.instance === current.instance &&
			parent.generation === current.generation;
	});
}

export function installBehavior(pi: ExtensionAPI, project: ProjectDriver, identify: (ctx: ExtensionContext) => BehaviorIdentity | undefined,
	native: NativeContinuation, projectInstruction: ProjectInstruction, services: Services = SERVICES) {
	let attachment: Attachment | undefined;
	let shutDown = false;
	let queued: Target | undefined;
	let timer: NodeJS.Timeout | undefined;
	let observing = false;

	function reset() {
		const old = attachment;
		attachment = undefined;
		queued = undefined;
		clearTimeout(timer);
		timer = undefined;
		old?.lifetime.abort();
		old?.watcher?.close();
	}
	const rebuild = async (_event: unknown, ctx: ExtensionContext, compact = false) => {
		const previous = compact ? target(ctx)?.attachment : undefined;
		reset();
		const t = target(ctx);
		if (t && previous) {
			// Compaction appends on the active journal path. The next dispatch still
			// requires the same real user entry and re-reads the current ledger.
			t.attachment.work = previous.work;
			t.attachment.input = previous.input;
		}
		if (!t || !await services.inProject(project, { cwd: t.attachment.cwd }).catch(() => false) || !attached(t)) return;
		if (t.attachment.identity.origin.role === "main") {
			watchAttachment(t);
		} else if (t.attachment.identity.parents) {
			// OMP has attached the child and all ancestor handles before session_start.
			const stamp = services.stamp(project);
			if (stamp !== undefined) await current(t, stamp);
		}
	};
	pi.on("session_start", (event, ctx) => { shutDown = false; return rebuild(event, ctx); });
	pi.on("session_switch", rebuild);
	pi.on("session_branch", rebuild);
	pi.on("session_clear", rebuild);
	pi.on("session_tree", rebuild);
	pi.on("session_compact", (event, ctx) => rebuild(event, ctx, true));
	pi.on("session_shutdown", () => { shutDown = true; reset(); });

	function target(ctx: ExtensionContext): Target | undefined {
		const identity = identify(ctx), origin = identity?.origin, manager = ctx.sessionManager;
		if (shutDown || !identity || !origin || manager.getSessionId() !== origin.session) {
			reset();
			return;
		}
		const file = manager.getSessionFile();
		const cwd = manager.getCwd();
		if (!attachment || attachment.manager !== manager || attachment.file !== file || attachment.cwd !== cwd || !sameIdentity(attachment.identity, identity)) {
			reset();
			attachment = { manager, file, cwd, identity, lifetime: new AbortController() };
		}
		return { ctx, attachment, leaf: manager.getLeafId() };
	}
	function attached(t: Target) {
		const a = t.attachment;
		return a === attachment && a.manager.getCwd() === a.cwd && a.manager.getSessionFile() === a.file &&
			a.manager.getSessionId() === a.identity.origin.session && sameIdentity(a.identity, identify(t.ctx));
	}
	function sameLeaf(t: Target) {
		return attached(t) && t.attachment.manager.getLeafId() === t.leaf;
	}
	function sameBranch(t: Target) {
		if (!attached(t)) return false;
		const manager = t.attachment.manager;
		return t.leaf === null || manager.getLeafId() === t.leaf || manager.getBranch().some(entry => entry.id === t.leaf);
	}
	function userEntry(t: Target, input: HostedInput) {
		if (!attached(t) || t.attachment.input !== input || input.lifetime.signal.aborted) return;
		const branch = t.attachment.manager.getBranch();
		const anchor = input.anchor === null ? -1 : branch.findIndex(entry => entry.id === input.anchor);
		if (anchor < 0 && input.anchor !== null) return;
		for (let i = branch.length - 1; i > anchor; i--) {
			const entry = branch[i]!;
			if (entry.type === "reset_boundary") return;
			if (entry.type !== "message" || entry.message.role !== "user") continue;
			if (entry.message.synthetic || entry.message.attribution !== "user") return;
			const content = entry.message.content;
			let text = typeof content === "string" ? content : "";
			if (Array.isArray(content)) for (const part of content) if (part.type === "text") text += part.text;
			if (text.trim() === input.text) return entry.id;
			return;
		}
	}
	function disarm(a: Attachment | undefined) {
		a?.input?.lifetime.abort();
		if (a) a.input = undefined;
	}
	function revokeContinuation(a: Attachment | undefined) {
		if (a?.work?.authorization) a.work.authorization.consumed = true;
		disarm(a);
	}
	pi.on("input", ({ source, text }, ctx) => {
		if (source !== "interactive" && source !== "rpc") return;
		const t = target(ctx);
		if (!t || t.attachment.identity.origin.role !== "main") return;
		const message = text.trim();
		if (message === "/research progress") return;
		const a = t.attachment;
		disarm(a);
		if (/^\/compact(?:\s|$)/u.test(message)) return;
		const readOnly = READ_ONLY_REQUESTS.some(pattern => pattern.test(message));
		if (!readOnly && a.work?.authorization) a.work.authorization.consumed = true;
		if (message && !message.startsWith("/")) a.input = {
			text: message, anchor: t.leaf, prior: a.work, readOnly, lifetime: new AbortController(),
		};
	});
	pi.on("session_before_switch", () => revokeContinuation(attachment));
	pi.on("session_before_branch", () => revokeContinuation(attachment));
	pi.on("session_before_tree", () => revokeContinuation(attachment));
	pi.on("session_before_shutdown", () => revokeContinuation(attachment));
	pi.on("mode_changed", () => revokeContinuation(attachment));
	pi.on("goal_updated", () => revokeContinuation(attachment));

	function report(t: Target, result: ContinuationReport) {
		if (!attached(t)) return;
		pi.appendEntry(GOAL_CONTINUATION, result);
		if (t.ctx.hasUI) {
			const { id, revision } = result.goal;
			const description = result.job ? `workflow ${result.job} registered` : result.reason ?? result.status;
			t.ctx.ui.notify(`Goal ${id}@${revision} continuation: ${description}`, result.status === "blocked" ? "warning" : "info");
		}
	}
	function pause(t: Target, work: GoalWork, reason: string) {
		work.paused = true;
		revokeContinuation(t.attachment);
		report(t, { status: "paused", goal: work.goal, reason });
	}
	function goalAction(ctx: ExtensionContext, action: "goal_focus" | "goal_patch", data: Record<string, unknown>, result: unknown) {
		const t = target(ctx);
		if (!t || t.attachment.identity.origin.role !== "main") return;
		const a = t.attachment, goal = goalRef(result);
		if (!goal || goal.id !== data.id || goal.revision !== data.expected) return;
		if (action === "goal_patch") {
			if (a.work && sameGoal(a.work.goal, goal) && data.hold === true) pause(t, a.work, "Goal revision awaiting approval.");
			return;
		}
		if (a.work && !sameGoal(a.work.goal, goal)) a.work = undefined;
		if (!a.input || a.input.closed || !userEntry(t, a.input) || ctx.hasPendingMessages()) return;
		if (!a.work || a.work.paused || !sameGoal(a.work.goal, goal)) a.work = { goal, paused: false };
	}
	function prepareRunContinuation(ctx: ExtensionContext, raw: unknown) {
		const t = target(ctx), a = t?.attachment, work = a?.work, input = a?.input;
		const data = record(raw), goal = goalRef(data), step = data && goal && scienceStep(data, goal);
		const user = t && input && userEntry(t, input);
		if (!t || !a || a.identity.origin.role !== "main" || !work || !input || !goal || !step || !user ||
			!sameGoal(work.goal, goal) || work.paused || input.closed || input.readOnly) {
			return { error: "Authorize continuation with the current execution request, its exact goal revision and a bounded local science step." };
		}
		const guard = () => a.work === work && !work.paused && !input.closed && userEntry(t, input) === user &&
			!ctx.hasPendingMessages() && work.authorization?.user !== user;
		if (!guard()) return { error: "This execution request already bound a continuation or its scope changed." };
		return { guard, bind(job: string) {
			if (!guard()) return false;
			work.authorization = { step, user, job, consumed: false };
			return true;
		} };
	}

	function availableContinuation(work: GoalWork, input: HostedInput, user: string) {
		const authorization = work.authorization;
		if (input.prior === work && input.readOnly && !input.nativeContinuation && authorization &&
			!authorization.consumed && authorization.user !== user) return authorization;
	}
	function continueGoal(ctx: ExtensionContext, data: Record<string, unknown>) {
		const t = target(ctx), goal = goalRef(data), work = t?.attachment.work, input = t?.attachment.input;
		const user = t && input && userEntry(t, input);
		if (!t || t.attachment.identity.origin.role !== "main" || !goal || !work || !sameGoal(work.goal, goal) || !input || input.closed || !user) {
			return { error: "Use the exact work focus and the current user input for goal continuation." };
		}
		if (data.pause === true && Object.keys(data).length === 3) {
			pause(t, work, "Paused by the current user request.");
			return { status: "paused", goal };
		}
		if (input.prior !== work || work.paused || input.nativeContinuation || ctx.hasPendingMessages()) {
			return { error: "This follow-up cannot continue the goal selected before the user message." };
		}
		if (input.intent) return { status: "already_staged", goal };
		const step = scienceStep(data, goal);
		if (!step) return { error: "Provide the exact question, optional science mode and positive remaining seconds, with zero quota and GPU seconds." };
		const authorization = availableContinuation(work, input, user);
		if (input.readOnly && work.authorization && !authorization) {
			return { error: "The continuation authorized by the original run is no longer available." };
		}
		if (authorization && (step.question !== authorization.step.question || step.mode !== authorization.step.mode ||
			step.remaining.seconds > authorization.step.remaining.seconds)) {
			return { error: "Use the question, mode and remaining budget already authorized by the original run." };
		}
		input.intent = { work, user, step, consumed: false, authorization };
		return { status: "staged", goal };
	}

	pi.on("session_stop", ({ last_assistant_message: last, signal }, ctx) => {
		const a = target(ctx)?.attachment, input = a?.input;
		if (signal.aborted || last?.role === "assistant" && last.stopReason === "aborted") {
			revokeContinuation(a);
		} else if (last?.role === "assistant" && last.stopReason === "stop" && input && !input.closed) {
			input.stop = { timestamp: last.timestamp, signal };
		}
	});
	async function dispatch(t: Target, input: HostedInput, intent: Continuation, timestamp: number, awaiting: boolean) {
		const { ctx, attachment: a } = t, { goal } = intent.step;
		const authorizedBy = intent.authorization && { user: intent.authorization.user, job: intent.authorization.job };
		const relevant = () => a.work === intent.work && !intent.work.paused && userEntry(t, input) === intent.user;
		const blocked = (reason: string) => {
			if (relevant()) report(t, { goal, status: "blocked", reason, ...(authorizedBy && { authorizedBy }) });
		};
		try {
			const owner = native.owner(ctx);
			if (!relevant()) return;
			if (!owner) { blocked("The local native session is unavailable."); return; }
			const stillCurrent = () => relevant() && ctx.cwd === a.cwd && !input.stop?.signal.aborted &&
				(awaiting || input.stop !== undefined) && owner.getLastAssistantMessage()?.timestamp === timestamp;
			if (!stillCurrent()) return;
			const blocker = nativeBlocker(owner, ctx, awaiting);
			if (blocker) { blocked(blocker); return; }
			if (!await services.inProject(project, ctx) || !stillCurrent()) return;
			const signal = AbortSignal.any([a.lifetime.signal, input.lifetime.signal, AbortSignal.timeout(CONTINUATION_READ_TIMEOUT_MS),
				...(input.stop ? [input.stop.signal] : [])]);
			const origin = a.identity.origin;
			const current = record(await services.request(project, origin, "goal", { ...goal, detail: false }, signal));
			if (signal.aborted || !stillCurrent()) return;
			const objective = Array.isArray(current?.goals) && current.goals.length === 1 ? record(current.goals[0]) : undefined;
			if (!sameGoal(goal, goalRef(current?.focus)) || !sameGoal(goal, goalRef(objective))) {
				blocked("Work focus or goal revision changed.");
				return;
			}
			if (objective?.status !== "open" && objective?.status !== "awaiting_review") {
				blocked(`Current goal is ${token(objective?.status) ?? "unavailable"}.`);
				return;
			}
			const stamp = services.stamp(project);
			const view = record(await services.request(project, origin, "discovery", intent.step, signal));
			if (signal.aborted || !stillCurrent()) return;
			const selected = record(view?.research_step), task = token(selected?.task);
			if (selected?.state !== "selected" || !task || !sameGoal(goal, goalRef(selected.goal)) ||
				selected.question !== intent.step.question || (intent.step.mode && selected.mode !== intent.step.mode)) {
				const experiment = Array.isArray(view?.experiments) ? view.experiments.find(experiment =>
					typeof record(experiment)?.ledger_blocker === "string") : undefined;
				const detail = selected?.reason ?? record(experiment)?.ledger_blocker;
				const reason = typeof detail === "string" ? detail.slice(0, 180) :
					token(selected?.state)?.replaceAll("_", " ") ?? "No current executable step.";
				blocked(reason);
				return;
			}
			const guard = () => !signal.aborted && stillCurrent() && native.owner(ctx) === owner && stamp !== undefined &&
				services.stamp(project) === stamp && !nativeBlocker(owner, ctx, awaiting);
			const wave = await native.launch(ctx, [], JSON.stringify({ kind: "science", data: intent.step }), undefined, { guard });
			if (!relevant()) return;
			if (wave.state === "registered") report(t, { goal, status: "registered", task, job: wave.job, ...(authorizedBy && { authorizedBy }) });
			else blocked(wave.state === "already_running" ? "The same workflow already owns a native job." : "Admission changed before registration.");
		} catch {
			blocked("The current goal and selected step could not be verified.");
		}
	}
	pi.on("agent_end", ({ willContinue, awaitingAsyncWork, messages }, ctx) => {
		const t = target(ctx), a = t?.attachment, input = a?.input, work = a?.work;
		const user = t && input && userEntry(t, input);
		if (!t || !a || !input || input.closed || !user) return;
		if (willContinue && !awaitingAsyncWork) {
			input.nativeContinuation = true;
			if (input.intent) input.intent.consumed = true;
			return;
		}
		input.closed = true;
		const last = messages.findLast(message => message.role === "assistant");
		if (last?.role === "assistant" && last.stopReason === "aborted") revokeContinuation(a);
		if (!work || work.paused || last?.role !== "assistant" || last.stopReason !== "stop" ||
			last.content.some(part => part.type === "toolCall") || (!awaitingAsyncWork && input.stop?.timestamp !== last.timestamp)) return;
		const authorization = availableContinuation(work, input, user);
		const intent = input.intent ?? (authorization && { work, user, step: authorization.step, consumed: false, authorization });
		if (!input.intent && !last.content.some(part => part.type === "text" && part.text.trim())) return;
		if (!intent || intent.consumed || intent.work !== work) return;
		intent.consumed = true;
		if (intent.authorization) intent.authorization.consumed = true;
		return dispatch(t, input, intent, last.timestamp, awaitingAsyncWork === true);
	});

	function current(t: Target, stamp: string) {
		const a = t.attachment, at = services.now(), cached = a.cache;
		if (cached?.stamp === stamp && at >= cached.at && at < cached.until) return cached;
		a.cache = undefined;
		if (a.flight) return a.flight.promise;
		const promise = (async () => {
			const signal = AbortSignal.any([a.lifetime.signal, AbortSignal.timeout(READ_TIMEOUT_MS)]);
			let read: Projection | undefined;
			try {
				const { parents, origin } = a.identity;
				const result = parents
					? await services.request(project, origin, "behavior_startup", { parents: parents.map(({ native, session }) => ({ native, session })) }, signal)
					: await services.request(project, origin, "behavior", BRIEF, signal);
				if (!signal.aborted) read = projection(result, origin, services.now());
			} catch { /* Unavailable or unauthorized: forget the former projection. */ }
			if (!sameLeaf(t) || services.stamp(project) !== stamp) return;
			const until = Math.min(at + (read ? CACHE_MS : FAILURE_MS), read?.recheck ?? Infinity);
			return a.cache = { stamp, at, until, message: read?.message, goalFocus: read?.goalFocus };
		})().finally(() => { a.flight = undefined; });
		a.flight = { stamp, promise };
		return promise;
	}

	// before_agent_start replacements are opaque per-turn prompts, and revive discards the result.
	// Context runs for the user prompt, continuations and agent-authored wakes with the native prompt intact.
	// Guide only this provider call. The journal and continuation grants remain independent.
	pi.on("context", async ({ messages }, ctx) => {
		const transient = (message: (typeof messages)[number]) => message.role === "custom" &&
			(message.customType === OVERLAY || message.customType === GOAL_WORKFLOW);
		const stale = messages.some(transient);
		const prior = stale ? messages.filter(message => !transient(message)) : messages;
		const t = target(ctx);
		if (t && await services.inProject(project, { cwd: t.attachment.cwd }).catch(() => false) && sameBranch(t)) {
			watchAttachment(t);
			let verifiedContext: Cache | undefined;
			for (let attempt = 0; attempt < 2 && sameBranch(t); attempt++) {
				const leaf = t.attachment.manager.getLeafId(), stamp = services.stamp(project);
				if (stamp === undefined) { t.attachment.cache = undefined; break; }
				const currentTarget = { ...t, leaf };
				const verified = current(currentTarget, stamp);
				const cached = verified instanceof Promise ? await verified : verified;
				if (!sameLeaf(currentTarget) || services.stamp(project) !== stamp || cached?.stamp !== stamp) continue;
				const now = services.now();
				if (cached && cached === t.attachment.cache && now >= cached.at && now < cached.until) verifiedContext = cached;
				break;
			}
			const isMain = t.attachment.identity.origin.role === "main";
			if (sameBranch(t) && (isMain || verifiedContext?.message)) {
				const outgoing = [...prior];
				const authority = verifiedContext;
				const currentAuthority = authority && (() => {
					const now = services.now();
					return sameBranch(t) && now >= authority.at && now < authority.until && services.stamp(project) === authority.stamp;
				});
				if (isMain) {
					const focus = verifiedContext?.goalFocus;
					const { work, input } = t.attachment;
					const followUpCurrent = () => work && input && t.attachment.work === work && work === input.prior && !work.paused && !input.closed &&
						focus?.id === work.goal.id && focus.version === work.goal.revision && userEntry(t, input);
					const followUp = Boolean(followUpCurrent());
					const guidance = GOAL_GUIDANCE + (focus ? ` Current goal: ${focus.id}@${focus.version}.` : "") +
						(followUp ? ` ${FOLLOW_UP_GUIDANCE}` : "");
					outgoing.push(projectInstruction(ctx, { role: "custom", customType: GOAL_WORKFLOW, attribution: "agent", display: false,
						timestamp: 0, content: guidance }, focus ? () => Boolean(currentAuthority?.() && (!followUp || followUpCurrent())) : undefined));
				}
				if (verifiedContext?.message) outgoing.push(projectInstruction(ctx, { ...verifiedContext.message }, currentAuthority));
				return { messages: outgoing };
			}
		}
		return stale ? { messages: prior } : undefined;
	});

	async function observe(t: Target) {
		const a = t.attachment;
		if (!attached(t) || !await services.inProject(project, { cwd: a.cwd }) || !attached(t)) return;
		watchAttachment(t);
		const stamp = services.stamp(project);
		if (stamp === undefined) return;
		const head = services.head(project);
		if (head === undefined || head === a.observedHead) return;
		const { manager, lifetime } = a;
		// A committed tool result may advance the leaf before this timer fires. It must remain on the same branch.
		if (t.leaf !== null && manager.getLeafId() !== t.leaf && !manager.getBranch().some(entry => entry.id === t.leaf)) return;
		const verified = current({ ...t, leaf: manager.getLeafId() }, stamp);
		const snapshot = verified instanceof Promise ? await verified : verified;
		if (!attached(t) || snapshot === undefined || snapshot !== a.cache || services.now() >= snapshot.until || services.stamp(project) !== stamp) return;
		// A read-only view may recommend a mode before the operator turns on governance.
		if (snapshot.message) {
			await services.request(project, a.identity.origin, "behavior_observe", BRIEF, AbortSignal.any([lifetime.signal, AbortSignal.timeout(READ_TIMEOUT_MS)]));
		}
		if (attached(t)) a.observedHead = head;
	}
	function scheduleObservation() {
		if (observing || timer !== undefined || !queued) return;
		timer = setTimeout(() => {
			timer = undefined;
			const t = queued;
			queued = undefined;
			if (!t) return;
			observing = true;
			void observe(t).catch(() => {}).finally(() => { observing = false; scheduleObservation(); });
		}, OBSERVE_DELAY_MS);
		timer.unref?.();
	}
	function watchAttachment(t: Target) {
		const a = t.attachment;
		if (a.identity.origin.role !== "main" || a.watcher) return;
		a.watcher = services.watch(project, () => {
			if (!attached(t)) return;
			queued = { ...t, leaf: a.manager.getLeafId() };
			scheduleObservation();
		}, () => {
			if (attached(t)) a.watcher = undefined;
		});
	}
	pi.on("tool_result", (event, ctx) => {
		if (!event.isError && event.toolName === "research_project" && (event.input.operation === "advance" || event.input.operation === "run")) {
			const t = target(ctx), input = t?.attachment.input, work = t?.attachment.work;
			const user = t && input && userEntry(t, input);
			if (input && work && user && input.prior === work) {
				input.nativeContinuation = true;
				if (input.intent) input.intent.consumed = true;
				const authorization = work.authorization;
				if (authorization && authorization.user !== user) authorization.consumed = true;
			}
		}
		if (event.isError) return;
		const { toolName, input } = event;
		const relevant = toolName === "research_project" && typeof input.operation === "string" && Object.hasOwn(OBSERVED_ACTIONS, input.operation) ||
			toolName === "todo" && record(event.details)?.sharedTodo !== undefined;
		if (!relevant) return;
		const t = target(ctx);
		if (t?.attachment.identity.origin.role === "main") {
			queued = t;
			scheduleObservation();
		}
	});
	return { goalAction, continueGoal, prepareRunContinuation };
}
