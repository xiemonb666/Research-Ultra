import type { ExtensionAPI, ExtensionContext } from "@oh-my-pi/pi-coding-agent";
import { Database } from "bun:sqlite";
import { lstatSync, realpathSync, watch, type FSWatcher } from "node:fs";
import { isAbsolute, join } from "node:path";
import { inProject, projectRequest, type ProjectActor, type ProjectDriver } from "./research_project_client";

const OVERLAY = "research-ultra:behavior:v1";
const READ_TIMEOUT_MS = 1000;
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
	goal_patch: true, goal_candidate: true, goal_note: true, goal_score: true, behavior_respond: true,
} as const;

type Mode = keyof typeof MODES;
type Source = keyof typeof SOURCES;
type Versioned = { id: string; version: number };
type Question = { id: string; version: string };
type Rule = Versioned & { scope: keyof typeof RPG_SCOPES };
type Scope = { project: string; session: string; question: string | null; focus: string | null };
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
interface Projection { recheck: number; message?: Overlay }
interface Cache { stamp: string; at: number; until: number; message?: Overlay }
interface Attachment {
	identity: BehaviorIdentity;
	cwd: string;
	manager: ExtensionContext["sessionManager"];
	file: string | null | undefined;
	lifetime: AbortController;
	cache?: Cache;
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
	request(project: ProjectDriver, origin: ProjectActor, action: "behavior" | "behavior_startup" | "behavior_observe",
		data: typeof BRIEF | { parents: readonly { native: string; session: string }[] }, signal: AbortSignal): Promise<unknown>;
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
	const mode = token(effective.mode), source = token(effective.source), key = token(effective.version);
	if (!mode || !source || !key || !Object.hasOwn(MODES, mode) || !Object.hasOwn(SOURCES, source) || state.setting === "pause") {
		return { recheck };
	}
	const ruleValue = versioned(effective.rule), ruleScope = record(effective.rule)?.scope;
	const rule = ruleValue && typeof ruleScope === "string" && Object.hasOwn(RPG_SCOPES, ruleScope)
		? { ...ruleValue, scope: ruleScope as Rule["scope"] } : undefined;
	if (source === "rpg" && !rule) return;
	const configured = version(state.configuredRevision) ?? revision;
	if (!rule && configured === 0) return { recheck };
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
	services: Services = SERVICES) {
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
	const rebuild = async (_event: unknown, ctx: ExtensionContext) => {
		reset();
		const t = target(ctx);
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
	pi.on("session_compact", rebuild);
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
			return a.cache = { stamp, at, until, message: read?.message };
		})().finally(() => { a.flight = undefined; });
		a.flight = { stamp, promise };
		return promise;
	}

	// before_agent_start replacements are opaque per-turn prompts, and revive discards the result.
	// Context runs for the user prompt, continuations and agent-authored wakes with the native prompt intact.
	// This message is per-call provider context and never a transcript, provider system prompt, or permission grant.
	pi.on("context", async ({ messages }, ctx) => {
		const stale = messages.some(message => message.role === "custom" && message.customType === OVERLAY);
		const prior = stale ? messages.filter(message => message.role !== "custom" || message.customType !== OVERLAY) : messages;
		const t = target(ctx);
		if (t && await services.inProject(project, { cwd: t.attachment.cwd }).catch(() => false) && sameBranch(t)) {
			watchAttachment(t);
			for (let attempt = 0; attempt < 2 && sameBranch(t); attempt++) {
				const leaf = t.attachment.manager.getLeafId(), stamp = services.stamp(project);
				if (stamp === undefined) { t.attachment.cache = undefined; break; }
				const currentTarget = { ...t, leaf };
				const verified = current(currentTarget, stamp);
				const cached = verified instanceof Promise ? await verified : verified;
				if (!sameLeaf(currentTarget) || services.stamp(project) !== stamp || cached?.stamp !== stamp) continue;
				const now = services.now();
				if (cached.message && cached === t.attachment.cache && now >= cached.at && now < cached.until) {
					// Keep the cached message immutable while the native runner projects it.
					return { messages: [...prior, { ...cached.message }] };
				}
				break;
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
}
