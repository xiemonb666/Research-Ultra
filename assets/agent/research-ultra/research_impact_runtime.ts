import type { ExtensionAPI, ExtensionContext } from "@oh-my-pi/pi-coding-agent";
import { randomUUID } from "node:crypto";
import { realpath } from "node:fs/promises";
import { dirname, isAbsolute, join } from "node:path";
import { describeHeaders } from "./cache_trace";

interface Usage {
	input?: number;
	cache_read?: number;
	cache_write?: number;
	output?: number;
	latency_ms?: number;
	reference_cost?: number;
}
interface Event {
	id: string;
	at: number;
	module: string;
	operation: string;
	phase: string;
	session: string;
	actor: string;
	model?: string;
	effort?: string;
	role: string;
	depth: number;
	task?: string;
	source: string;
	locator: string;
	coverage: string;
	usage?: Usage;
}

const ID = /^[a-zA-Z0-9_.:@/+\-]{1,180}$/;
const TOOLS: Readonly<Record<string, string>> = {
	task: "organization", wait: "wait", advisor: "advisor", advise: "advisor", retain: "memory", recall: "memory", reflect: "memory", memory_edit: "memory",
	research_view: "clm", clm_packet: "clm", research_network: "collaboration_tool",
};
const LOOKUPS: Readonly<Record<string, string>> = {
	inbox: "mail_tool", wait: "wait", knowledge: "knowledge", knowledge_search: "knowledge", knowledge_open: "knowledge",
	packet: "carry", restore: "recovery", discovery: "discovery", harness_inspect: "harness_inner",
};

function toolModule(tool: string, input: unknown) {
	const action = input && typeof input === "object" && "operation" in input ? input.operation : undefined;
	if (tool === "research_lookup") return typeof action === "string" && Object.hasOwn(LOOKUPS, action) ? LOOKUPS[action] : undefined;
	if (tool === "research_project") return action === "offload" ? "work_memory" : action === "knowledge_link" ? "knowledge_tool" : undefined;
	if (tool === "research_network" && action === "wait") return "wait";
	// SQLite commit events own successful task, mail send, grant and experiment actions.
	return Object.hasOwn(TOOLS, tool) ? TOOLS[tool] : undefined;
}

export default function observeResearch(pi: ExtensionAPI) {
	const env = process.env;
	const db = env.OMP_RU_IMPACT_DB, python = env.OMP_RU_TASK_PYTHON, driver = env.OMP_RU_TASK_DRIVER, release = env.OMP_RU_RELEASE;
	const project = env.OMP_RU_PROJECT_ROOT ?? env.OMP_RU_CENTER_ROOT;
	if (!db || !python || !driver || !project || !release || ![db, python, driver, project].every(isAbsolute)) return;
	const argv = [python, "-B", join(dirname(driver), "research_impact.py"), "--db", db, "--project", project, "--release", release, "ingest"];
	const localEnv = { PATH: env.PATH, SYSTEMROOT: env.SYSTEMROOT, USERPROFILE: env.USERPROFILE, HOME: env.HOME,
		TEMP: env.TEMP, TMP: env.TMP, PYTHONIOENCODING: "utf-8", OMP_RU_KNOWLEDGE_DB: env.OMP_RU_KNOWLEDGE_DB,
		OMP_RU_NETWORK_DB: env.OMP_RU_NETWORK_DB };
	const instance = randomUUID();
	const batches: Event[] = [];
	const pending = new Map<string, { module: string; operation: string; task?: string }>();
	let serial = 0;
	let allowed = false;
	let writing: Promise<void> | undefined;
	let timer: NodeJS.Timeout | undefined;
	let loss = 0;
	let synchronizedAt = -Infinity;
	let lastScope: Pick<Event, "session" | "actor" | "role" | "depth"> | undefined;
	let compaction: { module: string; operation: string } | undefined;

	function flush() {
		clearTimeout(timer);
		timer = undefined;
		if (writing || !batches.length) return writing;
		if (loss && lastScope) {
			const id = `${instance}:gap:${++serial}`;
			batches.unshift({ ...lastScope, id, at: Date.now() / 1000, module: "observatory", operation: id,
				phase: "degraded", source: "native", locator: `lost:${loss}`, coverage: "partial" });
			loss = 0;
		}
		const batch = batches.splice(0, 128);
		const now = performance.now();
		const sync = now - synchronizedAt >= 15_000;
		if (sync) synchronizedAt = now;
		writing = (async () => {
			try {
				const child = Bun.spawn(sync ? [...argv, "--sync"] : argv, { cwd: project, env: localEnv, stdin: new Blob([JSON.stringify(batch)]),
					stdout: "ignore", stderr: "ignore", signal: AbortSignal.timeout(sync ? 5000 : 1200) });
				if (await child.exited !== 0) loss += batch.length;
			} catch {
				loss += batch.length;
			} finally {
				writing = undefined;
				if (batches.length) schedule();
			}
		})();
		return writing;
	}
	function schedule() {
		if (timer !== undefined || writing) return;
		timer = setTimeout(flush, 1000);
		timer.unref?.();
	}
	function record(ctx: ExtensionContext, module: string, phase: string, operation?: string, fields?: {
		task?: string; source?: string; locator?: string; usage?: Usage; coverage?: string; model?: string;
	}) {
		if (!allowed) return;
		if (batches.length >= 512) { loss++; return; }
		const id = `${instance}:${++serial}`;
		const scope = { session: ctx.sessionManager.getSessionId(), actor: ctx.agent.id, role: ctx.agent.name ?? ctx.agent.kind,
			depth: ctx.agent.depth };
		lastScope = scope;
		const model = fields?.model ?? ctx.model?.id;
		batches.push({ ...scope, id, at: Date.now() / 1000, module, operation: operation ?? id, phase,
			model: model && ID.test(model) ? model : undefined, effort: pi.getThinkingLevel(), task: fields?.task,
			source: fields?.source ?? "native", locator: fields?.locator ?? `native:${id}`, coverage: fields?.coverage ?? "observed",
			usage: fields?.usage });
		schedule();
	}
	async function start(ctx: ExtensionContext, phase: string) {
		allowed = false;
		compaction = undefined;
		pending.clear();
		const session = ctx.sessionManager.getSessionId();
		const cwd = await realpath(ctx.cwd).catch(() => undefined);
		if (!cwd || (cwd !== project && cwd !== env.OMP_RU_PROJECT_CWD) || ctx.sessionManager.getSessionId() !== session) return;
		allowed = true;
		record(ctx, "agent", phase, `session:${session}`);
		if (ctx.agent.depth > 1) record(ctx, "recursive", "registered", `session:${session}`);
	}

	pi.on("session_start", (_event, ctx) => start(ctx, "registered"));
	pi.on("session_switch", (_event, ctx) => start(ctx, "reopened"));
	pi.on("session_clear", (_event, ctx) => start(ctx, "cleared"));
	pi.on("session_shutdown", async (_event, ctx) => {
		record(ctx, "agent", "closed", `session:${ctx.sessionManager.getSessionId()}`);
		await writing;
		await flush();
	});
	pi.on("agent_end", ({ awaitingAsyncWork, willContinue }, ctx) => {
		if (awaitingAsyncWork || willContinue) record(ctx, "wait", "continued", undefined, { coverage: "native_continuation" });
		if (batches.length) void flush();
	});
	pi.on("tool_call", ({ toolName, toolCallId, input }, ctx) => {
		if (!allowed) return;
		const module = toolModule(toolName, input);
		if (!module || !ID.test(toolCallId)) return;
		const data = "data" in input ? input.data : undefined;
		const raw = data && typeof data === "object" && "task" in data ? data.task : undefined;
		const task = typeof raw === "string" && ID.test(raw) ? raw : undefined;
		const operation = `tool:${ctx.sessionManager.getSessionId()}:${toolCallId}`;
		if (pending.size >= 128) {
			const oldest = pending.keys().next().value;
			if (oldest !== undefined) pending.delete(oldest);
			loss++;
		}
		pending.set(toolCallId, { module, operation, task });
		record(ctx, module, "attempt", operation, { task, locator: operation, coverage: "tool_boundary" });
	});
	pi.on("tool_result", ({ toolCallId, isError }, ctx) => {
		const call = pending.get(toolCallId);
		if (!call) return;
		pending.delete(toolCallId);
		record(ctx, call.module, isError ? "failed" : "succeeded", call.operation,
			{ task: call.task, locator: call.operation, coverage: "tool_boundary" });
	});
	pi.on("before_provider_request", (_event, ctx) => record(ctx, "model", "prepared", undefined,
		{ source: "native-provider", coverage: "preparation_only" }));
	pi.on("after_provider_response", (event, ctx) => {
		if (!allowed || !Number.isInteger(event.status)) return;
		const response = describeHeaders(event);
		if (response.kind !== "http") {
			record(ctx, "cache", "transport", undefined, { source: "native-provider", coverage: "websocket_only" });
			return;
		}
		const operation = response.request_sha256.length ? `response:${response.request_sha256[0]}` : undefined;
		record(ctx, "model", event.status >= 400 ? "http_failed" : "headers", operation,
			{ source: "native-provider", coverage: "response_headers", locator: operation });
	});
	pi.on("message_end", ({ message }, ctx) => {
		if (!allowed) return;
		if (message.role === "custom" && message.customType === "advisor" && message.display === true) {
			record(ctx, "advisor", "delivered", undefined, { coverage: "native_delivery" });
			return;
		}
		if (message.role !== "assistant" || !message.usage) return;
		const known = (n: number | undefined) => n !== undefined && Number.isFinite(n) && n >= 0 ? n : undefined;
		const u = message.usage;
		record(ctx, "model", "metered", undefined, { model: message.model, coverage: "assistant_usage",
			usage: { input: known(u.input), cache_read: known(u.cacheRead), cache_write: known(u.cacheWrite),
				output: known(u.output), latency_ms: known(message.duration), reference_cost: known(u.cost?.total) } });
	});
	pi.on("auto_retry_start", (_event, ctx) => record(ctx, "model", "retry", undefined, { coverage: "retry_scheduled" }));
	pi.on("retry_fallback_applied", (_event, ctx) => record(ctx, "model", "degraded", undefined, { coverage: "fallback_applied" }));
	pi.on("cache_warming_decision", (_event, ctx) => record(ctx, "cache", "evaluated", undefined, { coverage: "native_recommendation" }));
	pi.on("auto_compaction_start", ({ action }, ctx) => {
		if (!allowed) return;
		const module = action === "handoff" ? "handoff" : "context_budget";
		compaction = { module, operation: `${instance}:compaction:${++serial}` };
		record(ctx, module, "attempt", compaction.operation);
	});
	pi.on("auto_compaction_end", ({ aborted, skipped, result }, ctx) => {
		if (!compaction) return;
		const { module, operation } = compaction;
		compaction = undefined;
		record(ctx, module, aborted ? "failed" : skipped ? "skipped" : result ? "succeeded" : "unknown", operation);
	});
}
