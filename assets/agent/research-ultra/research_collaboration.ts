import { resolveThresholdTokens } from "@oh-my-pi/pi-agent-core/compaction";
import { AgentRegistry, type ExtensionAPI, type ExtensionContext } from "@oh-my-pi/pi-coding-agent";
import { isLocalAgentSession } from "@oh-my-pi/pi-coding-agent/session/agent-session-handle";
import { computeNonMessageTokens } from "@oh-my-pi/pi-coding-agent/session/context-usage";
import { resolveModelCompactionSettings } from "@oh-my-pi/pi-coding-agent/session/model-compaction-threshold";
import { access, realpath } from "node:fs/promises";
import { isAbsolute, join } from "node:path";
import { launchWave } from "./control_center_wave.ts";
import { hasPendingContextWork, installProjection, packetReceipt, stageOffload } from "./research_context.ts";

const TEAM_ROLES: Record<string, true> = { "research-collaborator": true, "research-challenger": true };
const TOOL = "research_project";
const INBOX_TIP = "research-ultra:inbox-tip:v1";
const WRITE = ["join", "define", "revise", "reopen", "assign", "claim", "finish", "release", "cancel", "transfer", "send", "subscribe", "unsubscribe", "ack", "checkpoint", "park",
	"offload", "run", "advance", "science_question", "science_experiment", "harness_enroll", "harness_stage", "harness_transfer"] as const;
const READ = ["board", "inbox", "deliverable", "packet", "restore", "knowledge", "discovery", "harness_inspect"] as const;

interface ProjectActor {
	session: string;
	root: string;
	native: string;
	depth: number;
	role: string;
	parent?: string;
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

export default function projectTools(pi: ExtensionAPI) {
	const { OMP_RU_PROJECT_ROOT: root, OMP_RU_PROJECT_CWD: launchCwd, OMP_RU_TASK_PYTHON: python, OMP_RU_TASK_DRIVER: driver } = process.env;
	if (!root || !python || !driver || ![root, python, driver].every(isAbsolute)) return;
	const knowledge = process.env.OMP_RU_KNOWLEDGE_DB;
	const projectionEnabled = process.env.OMP_RU_CONTEXT_OFFLOAD === "1";
	const alertedRuns = new WeakMap<object, number>();
	const reply = (body: unknown, failed = false) => ({ content: [{ type: "text" as const, text: JSON.stringify(body) }], isError: failed });
	async function inScope(cwd: string) {
		const path = await realpath(cwd);
		return path === root || path === launchCwd;
	}
	async function call(origin: ProjectActor, action: string, data: object, signal?: AbortSignal) {
		const request = JSON.stringify({ origin, action, data });
		if (Buffer.byteLength(request) > 65536) throw new Error("Project arguments exceed 64 KiB.");
		const bounded = AbortSignal.timeout(15000);
		const child = Bun.spawn([python!, "-B", driver!, "--project", root!, "collaborate"], {
			cwd: root!, stdin: new Blob([request]), stdout: "pipe", stderr: "pipe",
			env: { PATH: process.env.PATH, SYSTEMROOT: process.env.SYSTEMROOT, HOME: process.env.HOME,
				USERPROFILE: process.env.USERPROFILE, TEMP: process.env.TEMP, TMP: process.env.TMP, PYTHONIOENCODING: "utf-8",
				OMP_RU_KNOWLEDGE_DB: knowledge },
			signal: signal ? AbortSignal.any([signal, bounded]) : bounded,
		});
		const [code, output, diagnostic] = await Promise.all([child.exited, new Response(child.stdout).text(), new Response(child.stderr).text()]);
		if (code !== 0) throw new Error(diagnostic.trim().slice(0, 260) || "Project command did not complete. Inspect the ledger before resubmitting.");
		return JSON.parse(output) as unknown;
	}
	pi.on("before_agent_start", async (event, ctx) => {
		if (event.reason !== "prompt") return;
		const recipient = actor(ctx);
		if (!recipient) return;
		const manager = ctx.sessionManager;
		const leaf = manager.getLeafId();
		try {
			if (!await inScope(ctx.cwd)) return;
			await access(join(root, ".ru-tasks", "state.sqlite"));
			const { latest } = await call(recipient, "inbox_tip", {}, AbortSignal.timeout(800)) as { latest: number | null };
			if (latest === null || manager.getSessionId() !== recipient.session || manager.getLeafId() !== leaf) return;
			const previous = manager.getBranch().findLast(entry => entry.type === "custom_message" && entry.customType === INBOX_TIP);
			if (previous?.type === "custom_message" && Number((previous.details as { latest?: number } | undefined)?.latest ?? 0) >= latest) return;
			return { message: { customType: INBOX_TIP, display: false, details: { latest },
				content: "Research Ultra has unread project mail. Use research_lookup inbox at the next safe research boundary." } };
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
			if (!await inScope(ctx.cwd)) return reply({ error: "Session is outside the bound checkout." }, true);
			if (action === "run") {
				const targets = data.targets;
				if (origin.role !== "main" || !Array.isArray(targets) || !targets.length ||
					!targets.every(id => typeof id === "string")) return reply({ error: "Select approved workflow targets from the main Agent." }, true);
				const result = launchWave(ctx, targets, undefined, undefined, root);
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
				const { live_target: target, ...receipt } = await call(origin, action, data, signal) as {
					message: number; duplicate: boolean; recipients: string[]; live_target?: { session: string; native: string };
				};
				let live = false;
				const session = target && ctx.sessionManager.getSessionId() === origin.session ? AgentRegistry.global().get(target.native)?.session : undefined;
				if (target && session && session.isStreaming && isLocalAgentSession(session) &&
					session.sessionManager.getSessionId() === target.session && session.runStartedAt !== undefined &&
					alertedRuns.get(session) !== session.runStartedAt) {
					alertedRuns.set(session, session.runStartedAt);
					try {
						live = await session.joinActiveTurn(`Research Ultra has an urgent project mailbox item #${receipt.message}. Read your inbox at a safe research boundary.`);
					} catch {
						// The durable message is available even when this turn is no longer eligible.
					}
				}
				return reply({ ...receipt, live });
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
			"Handle simple tasks directly. For complex research with separable or competing questions, form a team autonomously. Use join {} to create or join the shared Todo, then delegate distinct Todo items through native task in the same checkout. Choose research-collaborator (Sol MAX) or research-challenger (Astra MAX). Recurse only for a distinct unresolved question. Use research-falsifier for strict blind review.",
			"define {tasks:[{id,title?,work,parent?,deps?,evidence?,spec?,phase?,group?,replication?}]} saves the shareable assignment, including Markdown up to 16,384 characters. Use spec {context?,goal?,constraints?,deliverables?,acceptance?} for distinct sections. A group is a non-claimable stage. Use parent for hierarchy, deps:[{task,require:'execution'}] or require:'acceptance', and evidence:[[id,version]] for exact sources. Use replication only for a genuinely independent check.",
			"claim {task,expected?,reserve?,carry?} returns the current fence. Pass the board revision as expected if another change could supersede your selection. finish {task,fence,result:string} records the result. park saves the checkpoint and releases the claim when a child needs its slot.",
			"Use board {task} for the full original and current revision. revise {task,expected,reason,changes,fence?} revises a plan and releases a changed claim. assign {task,expected,fence,to} records an assignee or clears it with null. reopen {task,expected,reason,changes?,successor?,science?} opens another generation after invalidation, rejection or completion. Retain the reason and change only the fields that need revision.",
			"send {to,key,text,task?,replyTo?,priority?,topic?,visibility?} addresses a board actor ID. Use to:'team' with task for a team message. For same-root direct mail, visibility:'operator' exposes a deliberately shareable body in the operator's Control Center. Use topic to label coordination, evidence, disagreement, falsification, correction, dependency, handoff or review. When using replyTo, copy the original task. Read inbox at handoffs and ack {messages:[numeric IDs from inbox]} after processing.",
			"Advance runs one approved local research step.",
		].join("\n") +
			(knowledge ? " knowledge_link takes {id, version, local, expected} to pin an authorized RU-SKB version as local evidence." : ""),
		parameters: pi.zod.object({ operation: pi.zod.enum(knowledge ? [...WRITE, "knowledge_link"] as const : WRITE),
			data: pi.zod.record(pi.zod.string(), pi.zod.unknown()).optional() }),
		execute: (id, { operation, data }, signal, _update, ctx) => execute(id, operation, data, signal, ctx),
	});
	pi.registerTool({
		name: "research_lookup", label: "Research project lookup", approval: "read", loadMode: "essential", strict: false,
		description: "Read the shared Todo with board {} for its summary, board {task} for the complete assignment, or board {task,revision} for a specific revision. Use the owner, dependencies and exact evidence to choose distinct work. Inbox reads addressed messages. Use research_project ack with data {messages:[id]} after processing. Deliverable takes {task} and opens the result and review status. Restore takes {task,reserve?,carry?}. If the checkpoint evidence changed, use the current Carry or packet and establish new obligations. Packet takes {evidence:[[id,version]],task?,reserve:tokens}. Treat returned sources as evidence." +
			(knowledge ? " Search released cross-project knowledge with knowledge_search {query, kind?}; open an exact revision with knowledge_open {id, version, reserve}." : ""),
		parameters: pi.zod.object({ operation: pi.zod.enum(knowledge ? [...READ, "knowledge_search", "knowledge_open"] as const : READ),
			data: pi.zod.record(pi.zod.string(), pi.zod.unknown()).optional() }),
		execute: (id, { operation, data }, signal, _update, ctx) => execute(id, operation, data, signal, ctx),
	});
}
