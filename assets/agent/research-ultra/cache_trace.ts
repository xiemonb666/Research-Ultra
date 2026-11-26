// Explicit, observational hook. Set OMP_CACHE_TRACE_DIR to a private existing directory.
import { randomUUID } from "node:crypto";
import { appendFileSync } from "node:fs";
import { isAbsolute, join } from "node:path";
import type { ExtensionAPI } from "@oh-my-pi/pi-coding-agent";

const models: Record<string, true> = { "gpt-6.2-sol": true, "gpt-6.2-astra": true };
const tokenKinds: Record<string, true> = { message: true, reasoning: true, function_call: true, function_call_output: true,
	custom_tool_call: true, custom_tool_call_output: true, compaction: true, context_compaction: true,
	configuration_update: true, additional_tools: true, web_search_call: true };
const roles: Record<string, true> = { user: true, developer: true, assistant: true, system: true, tool: true };
const opts = ["model", "reasoning", "text", "tool_choice", "parallel_tool_calls", "service_tier", "include", "store",
	"prompt_cache_options", "prompt_cache_retention", "context_management", "session_id", "max_output_tokens", "stream_options"] as const;
const describedKeys = new Set<string>(["input", "tools", "instructions", "prompt_cache_key", "previous_response_id", ...opts]);
const requestHeaders: Record<string, true> = { "x-request-id": true, "request-id": true, "x-new-api-request-id": true,
	"x-oneapi-request-id": true, "x-pixel-request-id": true, "x-requestid": true };

function hash(text: string): string {
	return new Bun.CryptoHasher("sha256").update(text).digest("hex");
}

function fingerprint(value: unknown): string | undefined {
	return value === undefined ? undefined : hash(JSON.stringify(value));
}

export function describeHeaders(event: { status: number; headers: Record<string, string>; requestId?: string;
	metadata?: Readonly<Record<string, unknown>> }) {
	// A fresh Responses WS handshake is not a model response. Reused sockets can be silent here.
	if (event.status === 101 || event.metadata?.transport === "websocket") {
		return { kind: "ws_event" as const, status: event.status, phase: event.metadata?.phase === "handshake" ? "handshake" : null };
	}
	const ids = new Set<string>();
	if (event.requestId) ids.add(hash(event.requestId));
	for (const [name, value] of Object.entries(event.headers)) {
		if (Object.hasOwn(requestHeaders, name.toLowerCase()) && value) ids.add(hash(value));
	}
	return { kind: "http" as const, status: event.status, request_sha256: [...ids] };
}

function itemKind(item: unknown): string {
	if (typeof item !== "object" || item === null) return "other";
	const { type, role } = item as { type?: string; role?: string };
	if ((type === undefined || type === "message") && role && Object.hasOwn(roles, role)) return role;
	return type && Object.hasOwn(tokenKinds, type) ? type : "other";
}

type Wire = Record<string, unknown>;
interface Snapshot {
	tools: string | undefined;
	instructions: string | undefined;
	cacheKey: string | undefined;
	options: (string | undefined)[];
	otherOptions: string;
	items: string[] | null;
	kinds: string[] | null;
	chained: boolean;
	advisor: boolean;
}

/** Compare prepared hook arguments, not final wire bytes, provider tokens or hidden input. */
export function describe(payload: Wire, prior?: Snapshot) {
	const items = Array.isArray(payload.input) && payload.input.length <= 16384 ? payload.input : null;
	const tools = Array.isArray(payload.tools) ? payload.tools : [];
	const advisor = tools.some(tool => tool?.name === "advise");
	const current: Snapshot = {
		tools: fingerprint(payload.tools), instructions: fingerprint(payload.instructions),
		cacheKey: fingerprint(payload.prompt_cache_key), options: opts.map(key => fingerprint(payload[key])),
		otherOptions: hash(JSON.stringify(Object.entries(payload).filter(([key, value]) =>
			value !== undefined && !describedKeys.has(key)))),
		items: items?.map(item => hash(JSON.stringify(item))) ?? null,
		kinds: items?.map(itemKind) ?? null,
		chained: typeof payload.previous_response_id === "string", advisor,
	};
	const changed = prior ? [
		...(prior.tools !== current.tools ? ["tools"] : []),
		...(prior.instructions !== current.instructions ? ["instructions"] : []),
		...(prior.cacheKey !== current.cacheKey ? ["prompt_cache_key"] : []),
		...opts.filter((_, i) => prior.options[i] !== current.options[i]),
		...(prior.otherOptions !== current.otherOptions ? ["other_fields"] : []),
	] : [];
	let commonItems: number | null = null;
	let firstChange: string | null = null;
	if (prior?.items && current.items && !prior.chained && !current.chained) {
		const limit = Math.min(prior.items.length, current.items.length);
		let i = 0;
		while (i < limit && prior.items[i] === current.items[i]) i++;
		commonItems = i;
		if (i < prior.items.length) firstChange = current.kinds?.[i] ?? "removed";
	}
	return { current, summary: {
		advisor, chained: current.chained, toolCount: tools.length, inputItems: items?.length ?? null,
		previousItems: prior?.items?.length ?? null, stablePreparedItems: commonItems, changed, firstChange,
		appendedOnly: commonItems !== null && commonItems === prior?.items?.length && changed.length === 0,
	} };
}

let tracePath: string | undefined;
let disabled = false;
let sequence = 0;

export default function (pi: ExtensionAPI) {
	const dir = process.env.OMP_CACHE_TRACE_DIR;
	if (!dir || !isAbsolute(dir)) throw new Error("OMP_CACHE_TRACE_DIR must be an absolute existing private directory");
	tracePath ??= join(dir, `cache-${process.pid}-${randomUUID()}.jsonl`);
	// No provider calls, payload replacements or arbitrary serialized request/response content.
	const previous = new Map<string, { sequence: number; snapshot: Snapshot }>();
	const pending = new Map<string, { sequence: number; advisor: boolean } | null>();
	function emit(record: object) {
		if (disabled) return;
		try {
			appendFileSync(tracePath!, JSON.stringify({ schema: 2, at_ms: Date.now(), ...record }) + "\n", { mode: 0o600 });
		} catch {
			disabled = true;
			process.stderr.write("[cache trace] local write failed; trace is incomplete\n");
		}
	}
	pi.on("before_provider_request", (event, ctx) => {
		if (disabled || ctx.model?.provider !== "pixel" || !Object.hasOwn(models, ctx.model.id) || ctx.model.api !== "openai-responses") return;
		const payload = event.payload;
		if (!payload || typeof payload !== "object" || Array.isArray(payload)) return;
		const own = `${ctx.sessionManager.getSessionId()}:${ctx.model.id}`;
		const tools = (payload as Wire).tools;
		const isAdvisor = Array.isArray(tools) && tools.some(tool => tool?.name === "advise");
		const lane = isAdvisor ? "advisor" : ctx.agent.kind === "sub" ? "subagent-context" : "main-context";
		const key = `${own}:${lane}`;
		const prior = previous.get(key);
		const { current, summary } = describe(payload as Wire, prior?.snapshot);
		if (previous.size >= 64 && !prior) previous.delete(previous.keys().next().value!);
		const n = ++sequence;
		previous.set(key, { sequence: n, snapshot: current });
		if (pending.size >= 64 && !pending.has(own)) pending.delete(pending.keys().next().value!);
		pending.set(own, pending.has(own) ? null : { sequence: n, advisor: isAdvisor });
		emit({ kind: "payload", model: ctx.model.id, sequence: n, prior_preparation: prior?.sequence ?? null, lane, ...summary });
	});
	pi.on("after_provider_response", (event, ctx) => {
		if (disabled || ctx.model?.provider !== "pixel" || !Object.hasOwn(models, ctx.model.id) || ctx.model.api !== "openai-responses") return;
		const response = describeHeaders(event);
		if (response.kind === "ws_event") {
			emit(response);
			return;
		}
		const own = `${ctx.sessionManager.getSessionId()}:${ctx.model.id}`;
		const linked = pending.get(own);
		// Once overlapping preparations are seen, headers without their own correlation cannot restore certainty.
		if (linked !== null) pending.delete(own);
		emit({ ...response, model: ctx.model.id, payload_hint: linked?.sequence ?? null,
			lane_hint: linked ? linked.advisor ? "advisor" : ctx.agent.kind === "sub" ? "subagent-context" : "main-context" : null,
			boundary: "extension-header-observation; not a complete attempt journal" });
	});
	pi.on("session_switch", () => { previous.clear(); pending.clear(); });
}
