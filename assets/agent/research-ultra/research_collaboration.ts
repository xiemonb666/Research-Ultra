import { resolveThresholdTokens } from "@oh-my-pi/pi-agent-core/compaction";
import { AgentRegistry, type AgentRef, type ExtensionAPI, type ExtensionContext } from "@oh-my-pi/pi-coding-agent";
import { AgentLifecycleManager } from "@oh-my-pi/pi-coding-agent/registry/agent-lifecycle";
import type { AgentRegistryApi } from "@oh-my-pi/pi-coding-agent/registry/agent-registry";
import { isLocalAgentSession, type AgentSessionHandle } from "@oh-my-pi/pi-coding-agent/session/agent-session-handle";
import { computeNonMessageTokens } from "@oh-my-pi/pi-coding-agent/session/context-usage";
import { resolveModelCompactionSettings } from "@oh-my-pi/pi-coding-agent/session/model-compaction-threshold";
import { watch, type FSWatcher } from "node:fs";
import { access } from "node:fs/promises";
import { join } from "node:path";
import { launchWave } from "./control_center_wave.ts";
import { hasPendingContextWork, installProjection, packetReceipt, stageOffload } from "./research_context.ts";
import { inProject, projectDriver, projectRequest, type ProjectActor, type ProjectDriver } from "./research_project_client";
import { installNetwork } from "./research_network_runtime";
import { registerSharedTodo } from "./shared_todo_native";
import { installAssets } from "./research_assets_runtime";

const TEAM_ROLES: Record<string, true> = { "research-collaborator": true, "research-challenger": true };
const TOOL = "research_project";
const INBOX_TIP = "research-ultra:inbox-tip:v1";
const WRITE = ["join", "define", "revise", "reopen", "assign", "claim", "finish", "release", "cancel", "transfer", "send", "subscribe", "unsubscribe", "ack", "checkpoint", "park",
	"offload", "run", "advance", "science_question", "science_experiment", "harness_enroll", "harness_stage", "harness_transfer"] as const;
const READ = ["board", "inbox", "wait", "deliverable", "packet", "restore", "knowledge", "discovery", "harness_inspect"] as const;

interface MailTarget {
	session: string;
	native: string;
}

type MailWake = "durable_only" | "ineligible" | "coalesced" | "injected" | "woken" | "failed";
interface WakeAttempt {
	root: string;
	session: string;
	message: number;
	run: number | undefined;
	at: number;
}

// Extension factories can be loaded again for another session or on reload.
// Coalesce across all senders on this thread against the actual recipient instance.
const WAKE_ATTEMPTS = Symbol.for("research-ultra:mail-wake:v1");
const wakeHost = globalThis as typeof globalThis & { [WAKE_ATTEMPTS]?: WeakMap<AgentSessionHandle, WakeAttempt> };
const wakeAttempts = wakeHost[WAKE_ATTEMPTS] ??= new WeakMap<AgentSessionHandle, WakeAttempt>();
const WAKE_INTERVAL_MS = 30_000;

function rootHandle(registry: AgentRegistryApi, ref: AgentRef): AgentSessionHandle | undefined {
	let current: AgentRef | undefined = ref;
	for (let depth = 0; current && depth <= 32; depth++) {
		if (current.kind === "main") return current.session ?? undefined;
		if (current.kind !== "sub" || !current.parentId) return;
		current = registry.get(current.parentId);
	}
}

async function wakeMailbox(origin: ProjectActor, sender: AgentSessionHandle, target: MailTarget, message: number): Promise<MailWake> {
	try {
		const registry = AgentRegistry.global();
		const from = registry.get(origin.native);
		const to = registry.get(target.native);
		const session = to?.session;
		// A peer proxy can dispatch to its home thread, but accepts no expected
		// transcript ID. Only a local handle can be checked and dispatched without a race.
		// A fenced worker path must reject a held delivery after the same handle switches transcripts.
		if (!from || from.session !== sender || !isLocalAgentSession(sender) || sender.isDisposed || sender.isAborting ||
			sender.isSessionTransitioning || sender.sessionManager.getSessionId() !== origin.session ||
			!to || !session || session === sender || !isLocalAgentSession(session) ||
			session.sessionManager.getSessionId() !== target.session ||
			(to.status !== "running" && to.status !== "idle") || session.isDisposed || session.isAborting ||
			session.isSessionTransitioning || session.agent.isPaused || session.isCompacting ||
			AgentLifecycleManager.global().isParking(to.id, to)) return "ineligible";
		const root = rootHandle(registry, from);
		if (!root || root !== rootHandle(registry, to) || root.sessionManager.getSessionId() !== origin.root) return "ineligible";

		const run = session.runStartedAt;
		if (session.isStreaming) {
			if (run === undefined) return "ineligible";
		} else if (to.kind !== "sub" || to.status !== "idle" || session.isRunActive || session.hasAdmittedSubmission ||
			session.getLastAssistantMessage()?.stopReason === "aborted") {
			return "ineligible";
		}

		const at = performance.now();
		const last = wakeAttempts.get(session);
		if (last?.root === origin.root && last.session === target.session &&
			(message <= last.message || (run !== undefined && last.run === run) || at - last.at < WAKE_INTERVAL_MS ||
				(run === undefined && session.ircWakesPending))) return "coalesced";
		// Reserve synchronously before native dispatch. No retries: an interrupted or
		// coalesced hand-off is recoverable from inbox, including after process restart.
		wakeAttempts.set(session, { root: origin.root, session: target.session, message, run, at });
		return await session.deliverIrcMessage({
			id: `research-ultra:mail:${origin.root}:${message}`,
			from: origin.native, to: target.native, ts: Date.now(),
			// Use the native relay guard to suppress automatic wake-turn replies.
			// A real RU reply belongs in the mailbox with its own exact replyTo.
			wakeRelay: true,
			body: `Research Ultra urgent project mail #${message}. Open research_lookup inbox at the next safe research boundary. If a reply is needed, use research_project send with replyTo:${message}. Acknowledge the mailbox item after processing.`,
		});
	} catch {
		return "failed";
	}
}

function actor(ctx: ExtensionContext): ProjectActor | undefined {
	const session = ctx.sessionManager.getSessionId();
	const { id, kind, name, depth, parentId } = ctx.agent;
	if (kind === "main") return { session, root: session, native: id, depth: 0, role: "main" };
	if (!name || !Object.hasOwn(TEAM_ROLES, name) || depth <= 0 || !parentId) return undefined;
	const registry = AgentRegistry.global();
	let parent = registry.get(parentId);
	for (let i = depth - 1; parent && i > 0; i--) parent = parent.parentId ? registry.get(parent.parentId) : undefined;
	if (parent?.kind !== "main" || !parent.session) return undefined;
	return { session, root: parent.session.sessionManager.getSessionId(), native: id, depth, parent: parentId, role: name };
}

function headroom(ctx: ExtensionContext, reserve: number) {
	const owner = AgentRegistry.global().get(ctx.agent.id)?.session;
	if (!owner || !isLocalAgentSession(owner) || owner.isCompacting || owner.isBackgroundCompacting) return 0;
	const usage = ctx.getContextUsage();
	if (!usage || !Number.isFinite(usage.tokens) || usage.tokens < 0 || !Number.isSafeInteger(usage.contextWindow) || usage.contextWindow <= 0) return 0;
	const policy = resolveModelCompactionSettings(owner.settings, ctx.model);
	const ceiling = policy.enabled && policy.strategy !== "off" ? resolveThresholdTokens(usage.contextWindow, policy) : usage.contextWindow;
	const tokenizer = owner.agent.tokenizer;
	const stored = computeNonMessageTokens(owner, tokenizer, owner.settings.revision) +
		tokenizer.countMessages(owner.messages, { excludeEncryptedReasoning: true });
	if (!Number.isFinite(stored) || stored < 0) return 0;
	return Math.min(65536, Math.floor(Math.min(ceiling, usage.contextWindow) - Math.max(usage.tokens, stored) - reserve));
}

function branchUnchanged(ctx: ExtensionContext, sessionId: string, leaf: string | null, callId: string) {
	if (ctx.sessionManager.getSessionId() !== sessionId) return false;
	if (ctx.sessionManager.getLeafId() === leaf) return true;
	const entries = ctx.sessionManager.getBranch();
	for (let i = entries.length - 1; i >= 0; --i) {
		const entry = entries[i]!;
		if (entry.id === leaf) return true;
		if (entry.type !== "custom" || entry.customType !== "tool_execution_start" ||
			(entry.data as { toolCallId?: string } | undefined)?.toolCallId !== callId) return false;
	}
	return leaf === null;
}

async function waitForMailbox(project: ProjectDriver, origin: ProjectActor, query: object, seconds: number,
	sameBranch: () => boolean, signal?: AbortSignal) {
	const deadline = seconds ? AbortSignal.timeout(seconds * 1000) : undefined;
	let watcher: FSWatcher | undefined;
	let notify: (() => void) | undefined;
	let changed = false;
	let unavailable = false;
	const wake = () => { changed = true; notify?.(); };
	const watchLost = () => { unavailable = true; wake(); };
	if (deadline) {
		try {
			watcher = watch(join(project.root, ".ru-tasks"), { persistent: false }, (_event, file) => {
				if (file === "events.signal" || file === null) wake();
			});
			watcher.on("error", watchLost).on("close", watchLost);
		} catch { watchLost(); }
		deadline.addEventListener("abort", wake, { once: true });
		signal?.addEventListener("abort", wake, { once: true });
	}
	try {
		// Open the watch before the first snapshot. Latch changes during a read and
		// take a final snapshot on timeout or watch loss. Hints never imply readiness.
		for (;;) {
			signal?.throwIfAborted();
			if (!sameBranch()) return { status: "session_changed" };
			changed = false;
			const terminal = unavailable ? "watch_unavailable" : deadline?.aborted ? "timeout" : undefined;
			const result = await projectRequest<{ status: "ready" | "waiting" }>(project, origin, "mail_wait", query, signal);
			signal?.throwIfAborted();
			if (!sameBranch()) return { status: "session_changed" };
			if (result.status === "ready" || !deadline) return result;
			if (terminal) return { status: terminal };
			if (!changed) {
				const { promise, resolve } = Promise.withResolvers<void>();
				notify = resolve;
				await promise;
				notify = undefined;
			}
		}
	} finally {
		watcher?.close();
		deadline?.removeEventListener("abort", wake);
		signal?.removeEventListener("abort", wake);
	}
}

export default function projectTools(pi: ExtensionAPI) {
	const project = projectDriver();
	if (!project) return;
	const { root, knowledge } = project;
	registerSharedTodo(pi, project, actor);
	installNetwork(pi, project, actor);
	const govern = installAssets(pi, project, actor);
	const projectionEnabled = process.env.OMP_RU_CONTEXT_OFFLOAD === "1";
	const waiting = new Set<string>();
	const reply = (body: unknown, failed = false) => ({ content: [{ type: "text" as const, text: JSON.stringify(body) }], isError: failed });
	const call = (origin: ProjectActor, action: string, data: object, signal?: AbortSignal) => projectRequest(project, origin, action, data, signal);
	pi.on("before_agent_start", async (event, ctx) => {
		if (event.reason !== "prompt") return;
		const recipient = actor(ctx);
		if (!recipient) return;
		const manager = ctx.sessionManager;
		const leaf = manager.getLeafId();
		try {
			if (!await inProject(project, ctx)) return;
			await access(join(root, ".ru-tasks", "state.sqlite"));
			const tip = await call(recipient, "inbox_tip", { includeSubscriptions: true }, AbortSignal.timeout(800)) as {
				latest: number | null; notice_latest?: number;
			};
			if ((tip.latest === null && tip.notice_latest === undefined) ||
				manager.getSessionId() !== recipient.session || manager.getLeafId() !== leaf) return;
			const previous = manager.getBranch().findLast(entry => entry.type === "custom_message" && entry.customType === INBOX_TIP);
			const seen = previous?.type === "custom_message" ? previous.details as typeof tip | undefined : undefined;
			const newMail = (tip.latest ?? 0) > (seen?.latest ?? 0);
			const newNotice = (tip.notice_latest ?? 0) > (seen?.notice_latest ?? 0);
			if (!newMail && !newNotice) return;
			return { message: { customType: INBOX_TIP, display: false, details: {
				latest: Math.max(tip.latest ?? 0, seen?.latest ?? 0),
				notice_latest: Math.max(tip.notice_latest ?? 0, seen?.notice_latest ?? 0),
			}, content: (newMail ? "Research Ultra has unread project mail. " : "") +
				(newNotice ? "Research Ultra has an actionable project notice. " : "") +
				"Use research_lookup inbox at the next safe research boundary." } };
		} catch {
			// Prompt preparation may precede joining the project or encounter an unavailable ledger.
		}
	});
	if (projectionEnabled) installProjection(pi, async (ctx, authorization) => {
		const origin = actor(ctx);
		if (!origin) throw new Error("No current project identity.");
		await call(origin, "offload_ready", authorization);
	});
	async function execute(callId: string, action: string, raw: Record<string, unknown> | undefined, signal: AbortSignal | undefined, ctx: ExtensionContext) {
		const origin = actor(ctx);
		if (!origin) return reply({ error: "Project tool access is limited to the main Agent and its research-collaborator or research-challenger descendants." }, true);
		const data = raw ?? {};
		try {
			signal?.throwIfAborted();
			if (!await inProject(project, ctx)) return reply({ error: "Session is outside the bound checkout." }, true);
			await govern?.(ctx, origin, action, data, callId, signal);
			if (action === "wait") {
				const { seconds = 60, ...query } = data;
				if (typeof seconds !== "number" || !Number.isSafeInteger(seconds) || seconds < 0 || seconds > 86400) {
					return reply({ error: "Set the wait bound to an integer from 0 to 86400 seconds." }, true);
				}
				if (waiting.has(origin.session)) return reply({ status: "already_waiting" });
				const manager = ctx.sessionManager;
				const branch = manager.getLeafId();
				// Native job deliveries can append entries while this tool is waiting.
				const stillAttached = () => manager.getSessionId() === origin.session &&
					(branch === null || manager.getLeafId() === branch || manager.getBranch().some(entry => entry.id === branch));
				waiting.add(origin.session);
				try {
					return reply(await waitForMailbox(project, origin, query, seconds, stillAttached, signal));
				} finally {
					waiting.delete(origin.session);
				}
			}
			if (action === "run") {
				const targets = data.targets;
				if (origin.role !== "main" || !Array.isArray(targets) || !targets.length ||
					!targets.every(id => typeof id === "string")) return reply({ error: "Select approved workflow targets from the main Agent." }, true);
				const result = launchWave(ctx, targets, undefined, undefined, root, { wait: true });
				return reply(result, result.state === "unavailable" || result.state === "refused");
			}
			if (action === "advance") {
				const { kind } = data;
				const request = JSON.stringify(data);
				if (origin.role !== "main" || (kind !== "harness" && kind !== "science") || Buffer.byteLength(request) > 8192) {
					return reply({ error: "Select a bounded local research step from the main Agent." }, true);
				}
				const result = launchWave(ctx, [], request, undefined, root);
				return reply(result, result.state === "unavailable" || result.state === "refused");
			}
			if (action === "offload") {
				const { task, fence, calls } = data;
				if (!projectionEnabled || origin.role !== "main") return reply({ status: "offload_disabled" }, true);
				if (typeof task !== "string" || !Array.isArray(calls) || !calls.length || calls.length > 8 ||
					!calls.every(id => typeof id === "string" && id.length <= 256)) return reply({ error: "Select 1–8 exact earlier packet tool-call IDs." }, true);
				if (typeof fence !== "number" || !Number.isSafeInteger(fence) || fence < 1) return reply({ error: "Use the current claim fence." }, true);
				if (hasPendingContextWork(ctx)) return reply({ status: "pending_context_work" }, true);
				const branch = ctx.sessionManager.getLeafId();
				const checkpoint = await call(origin, "offload_ready", { task, fence }, signal) as { revision: number; evidence: [string, number][] };
				signal?.throwIfAborted();
				if (hasPendingContextWork(ctx)) return reply({ status: "pending_context_work" }, true);
				if (!branchUnchanged(ctx, origin.session, branch, callId)) return reply({ status: "branch_or_capacity_changed" }, true);
				const selected = stageOffload(pi, ctx, { task, fence, revision: checkpoint.revision }, calls,
					checkpoint.evidence.map(([id, version]) => `${id}@${version}`));
				return { ...reply({ status: "offload_staged", selected }), details: { status: "offload_staged" } };
			}
			if (action === "claim" || action === "restore") {
				const { task, reserve, carry } = data;
				const selection = action === "claim" ? { task, expected: data.expected } : { task };
				const details = action === "claim" ? { operation: action, contextBoundary: true } : { operation: action };
				if (carry === false) {
					const record = await call(origin, action, selection, signal) as { status?: string };
					return { ...reply(record), details: { ...details, status: record.status } };
				}
				const model = ctx.model;
				const keep = reserve ?? model?.maxTokens;
				if (reserve !== undefined && (typeof reserve !== "number" || !Number.isSafeInteger(reserve) || reserve < 1024)) {
					return reply({ error: "Reserve must be an integer of at least 1024 tokens." }, true);
				}
				const branch = ctx.sessionManager.getLeafId();
				const bytes = typeof keep === "number" && Number.isSafeInteger(keep) && keep > 0 ? Math.max(0, headroom(ctx, keep) - 512) : 0;
				const { carry: evidence, ...record } = await call(origin, `${action}_with_evidence`, { ...selection, bytes }, signal) as {
					carry: { status: string; reason?: string; records?: unknown[] }; status?: string; [key: string]: unknown;
				};
				const sameBranch = branchUnchanged(ctx, origin.session, branch, callId) && ctx.model === model;
				const rechecked = sameBranch && evidence.status === "ready" && typeof keep === "number"
					? Math.max(0, headroom(ctx, keep) - 512) : undefined;
				const admission = { reserve: typeof keep === "number" ? keep : undefined, offered: bytes, rechecked };
				if (!sameBranch || (evidence.status === "ready" && (rechecked === undefined ||
					Buffer.byteLength(JSON.stringify({ ...record, carry: evidence })) > rechecked))) {
					const status = "branch_or_capacity_changed";
					const safe = action === "claim" ? record : { task };
					return { ...reply({ ...safe, carry: { status } }), details: { ...details, status, admission } };
				}
				return { ...reply({ ...record, carry: evidence }), details: { ...details, status: record.status ?? evidence.status, admission } };
			}
			if (action === "knowledge_search") {
				const result = await call(origin, action, data, signal) as { status: string };
				return { ...reply(result), details: { status: result.status, operation: action } };
			}
			if (action === "packet" || action === "knowledge_open") {
				const { reserve, ...selection } = data;
				if (typeof reserve !== "number" || !Number.isSafeInteger(reserve) || reserve < 1024 || reserve > 1_050_000) {
					return reply({ error: "Declare an integer output and review reserve of at least 1024 tokens." }, true);
				}
				const branch = ctx.sessionManager.getLeafId();
				const model = ctx.model;
				const before = Math.max(0, headroom(ctx, reserve) - 512);
				if (before === 0) {
					const status = "unverified_or_insufficient_headroom";
					return { ...reply({ status }), details: { status, admission: { reserve, offered: before } } };
				}
				const result = await call(origin, action, action === "packet" ? { ...selection, bytes: before } : selection, signal);
				const sameBranch = branchUnchanged(ctx, origin.session, branch, callId) && ctx.model === model;
				const rechecked = sameBranch ? Math.max(0, headroom(ctx, reserve) - 512) : undefined;
				const admission = { reserve, offered: before, rechecked };
				if (rechecked === undefined || Buffer.byteLength(JSON.stringify(result)) > rechecked) {
					const status = "branch_or_capacity_changed";
					return { ...reply({ status }), details: { status, admission } };
				}
				if (action === "knowledge_open") return { ...reply(result), details: { status: "ready", operation: action, admission } };
				const evidence = result as { records: { id: string; version: number }[] };
				const details = packetReceipt(typeof selection.task === "string" ? selection.task : undefined, evidence.records);
				return { ...reply({ ...evidence, call: callId, status: "ready" }), details: { ...details, admission } };
			}
			if (action === "send") {
				const sender = AgentRegistry.global().get(origin.native)?.session;
				const { live_target: target, ...receipt } = await call(origin, action, data, signal) as {
					message: number; duplicate: boolean; recipients: string[]; live_target?: MailTarget;
				};
				let wake: MailWake = "durable_only";
				if (target && !receipt.duplicate && receipt.recipients.length === 1 && receipt.recipients[0] === data.to &&
					data.priority === 2 && data.replyTo == null && Number.isSafeInteger(receipt.message) && receipt.message > 0) {
					wake = sender && !signal?.aborted && ctx.sessionManager.getSessionId() === origin.session
						? await wakeMailbox(origin, sender, target, receipt.message) : "ineligible";
				}
				return reply({ ...receipt, live: wake === "injected" || wake === "woken", wake });
			}
			const result = await call(origin, action, data, signal);
			if (action === "knowledge_link") return { ...reply(result), details: { status: "ready", operation: action } };
			if (["checkpoint", "park", "release", "transfer", "finish", "cancel", "revise", "reopen"].includes(action)) {
				return { ...reply(result), details: { contextBoundary: true } };
			}
			return reply(result);
		} catch (error) {
			signal?.throwIfAborted();
			return reply({ error: error instanceof Error ? error.message : "Project tool unavailable" }, true);
		}
	}
	pi.registerTool({
		name: TOOL, label: "Shared research Todo and team", approval: "write", loadMode: "essential", strict: false,
		description: [
			"Use the Research Ultra workstation queue for new local experiments, including a single CPU or GPU run. The owning main Agent submits the plan and records existing approval with the tasks CLI, uses run {targets:[...]} to dispatch approved IDs, and continues on native completion. Subagents hand their plan or approved task IDs to the main Agent for dispatch.",
			"Handle read-only work directly. For complex research with separable or competing questions, form a team autonomously. Use join {} to create or join the shared Todo, then delegate distinct Todo items through native task in the same checkout. Choose research-collaborator (Sol MAX) or research-challenger (Astra MAX). Recurse only for a distinct unresolved question. Use research-falsifier for strict blind review.",
			'Use {"operation":"define","data":{"tasks":[...]}} to declare 1–12 tasks atomically. Each task requires id and work. Put the full assignment in work as Markdown (1–16,384 Unicode characters), even when supplying spec.goal. Optional fields are title, parent, deps, evidence, spec, phase, group, and replication. Use spec {context?,goal?,constraints?,deliverables?,acceptance?} for sections up to 4,096 characters each. Use a replication label only for a genuinely independent check.',
			"parent is a task ID in the ledger or this batch and only establishes hierarchy. group:true marks a non-claimable stage with neither dependencies nor evidence. deps:[{task,require}] sets work gates on existing or same-batch non-group tasks: execution for successful completion, acceptance/evidence/decision/authorization for the corresponding attestation, receipt for a declared receipt, or artifact with path for a declared output. evidence:[[id,version]] binds exact current records and their required sources.",
			...(process.env.OMP_RU_NETWORK_DB ? ["When an addressed research_network inbox message directly informs a new task, set fromNetwork to its exact integer message ID on that task. Original evidence and local independent acceptance keep their separate gates."] : []),
			"claim {task,expected?,reserve?,carry?} returns the current fence. Pass the board revision as expected if another change could supersede your selection. finish {task,fence,result:string} records the result. park saves the checkpoint and releases the claim when a child needs its slot.",
			"Use board {task} for the full original and current revision. revise {task,expected,reason,changes,fence?} revises a plan and releases a changed claim. assign {task,expected,fence,to} records an assignee or clears it with null. reopen {task,expected,reason,changes?,successor?,science?} opens another generation after invalidation, rejection or completion. Retain the reason and change only the fields that need revision.",
			"send {to,key,text,task?,replyTo?,priority?,topic?,visibility?,evidence?,science?} addresses an actor ID. Use to:'subscribers' for the task's subscribers or to:'team' for the same-root team. Use visibility:'operator' for eligible same-root direct mail. Send the question or finding with exact evidence:[[id,version]] and science:{question?,experiment?,protocol?,hypothesis?}. Use topic for coordination, evidence_request, evidence, experiment_result, disagreement, falsification, correction, dependency, handoff or review.",
			"When replying, use the inbox item's exact replyTo ID and copy its task. Reserve priority:2 for a new time-sensitive action for one same-root peer. Replies and ordinary updates stay in the inbox. The send receipt's live flag reports native pointer acceptance. Use ack {messages:[id],notices:[id]} after processing the corresponding inbox items.",
			"Advance runs one approved local research step.",
		].join("\n") +
			(knowledge ? " knowledge_link takes {id, version, local, expected} to pin an authorized RU-SKB version as local evidence." : ""),
		// Keep the provider's object root and let define reject unexpected fields instead of OMP healing them away.
		parameters: pi.zod.object({ operation: pi.zod.enum(knowledge ? [...WRITE, "knowledge_link"] as const : WRITE),
			data: pi.zod.record(pi.zod.string(), pi.zod.unknown()).optional() }).passthrough(),
		execute: async (id, args, signal, _update, ctx) => {
			if (args.operation === "define") {
				for (const key in args) {
					if (!Object.hasOwn(args, key) || key === "operation" || key === "data") continue;
					return reply({ error: `Unexpected top-level argument ${JSON.stringify(key.slice(0, 80))}. No part of the batch was committed. Keep only operation and data at the top level and put the task list in data.tasks.` }, true);
				}
			}
			return execute(id, args.operation, args.data, signal, ctx);
		},
	});
	pi.registerTool({
		name: "research_lookup", label: "Research project lookup", approval: "read", loadMode: "essential", strict: false,
		description: [
			"Read the shared Todo with board {} for its summary, board {task} for the complete assignment, or board {task,revision} for a specific revision. Use the owner, dependencies and exact evidence to choose distinct work.",
			"Read inbox at handoffs. Use inbox {task,mode:'summary'} for compact items and replyTo for a discussion thread. Open an addressed item with inbox {message:id} or inbox {notice:id}. An acknowledgment does not remove retained messages. Acknowledge IDs once processed.",
			"Wait for a relevant committed item with wait {task,kind?,replyTo?,after?,seconds?}. Use kind:'message', kind:'notice' or the exact notice kind. Pass an earlier ready event as after when appropriate. On ready, inspect the returned message or notice IDs and verify the current evidence. On timeout, proceed at a safe handoff or recover from the durable inbox.",
			"Deliverable takes {task} and opens the result and review status. Restore takes {task,reserve?,carry?}. If the checkpoint evidence changed, use the current Carry or packet and establish new obligations. Packet takes {evidence:[[id,version]],task?,reserve:tokens}. Treat returned sources as evidence.",
		].join(" ") + (knowledge ? " Search released cross-project knowledge with knowledge_search {query, kind?}; open an exact revision with knowledge_open {id, version, reserve}." : ""),
		parameters: pi.zod.object({ operation: pi.zod.enum(knowledge ? [...READ, "knowledge_search", "knowledge_open"] as const : READ),
			data: pi.zod.record(pi.zod.string(), pi.zod.unknown()).optional() }),
		execute: (id, { operation, data }, signal, _update, ctx) => execute(id, operation, data, signal, ctx),
	});
}
