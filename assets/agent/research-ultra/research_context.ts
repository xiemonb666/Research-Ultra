import { createHash } from "node:crypto";
import { AgentRegistry, type ExtensionAPI, type ExtensionContext } from "@oh-my-pi/pi-coding-agent";
import { isLocalAgentSession } from "@oh-my-pi/pi-coding-agent/session/agent-session-handle";

const ENTRY = "research-ultra:offload:v2";
const AUDIT = "research-ultra:offload-applied:v1";
const RECEIPT = "project-evidence-packet:v1";

interface Selection {
	id: string;
	bytes: number;
	sha256: string;
	pointer: string;
}

interface OffloadAuthorization {
	task: string;
	fence: number;
	revision: number;
}

export function packetReceipt(task: string | undefined, records: { id: string; version: number }[]) {
	return { status: "ready", kind: RECEIPT, task, records: records.map(({ id, version }) => `${id}@${version}`) };
}

interface PacketDetails {
	kind?: string;
	task?: string;
	records?: string[];
}

export function hasPendingContextWork(ctx: ExtensionContext) {
	const owner = AgentRegistry.global().get(ctx.agent.id)?.session;
	// hasPendingWake includes the streaming turn that is calling this tool.
	return !owner || !isLocalAgentSession(owner) || owner.hasWakeAfterTurn() || owner.isAborting ||
		owner.isCompacting || owner.isBackgroundCompacting || ctx.hasPendingMessages() || Boolean(ctx.getAsyncJobSnapshot()?.running.length);
}

export function stageOffload(pi: ExtensionAPI, ctx: ExtensionContext, authorization: OffloadAuthorization, ids: string[], protectedRecords: string[]) {
	const { task } = authorization;
	const targets = new Set(ids);
	const matched: Selection[] = [];
	const branch = ctx.sessionManager.getBranch();
	for (let i = branch.length - 1; i >= 0 && targets.size; --i) {
		const entry = branch[i]!;
		if (entry.type !== "message" || entry.message.role !== "toolResult") continue;
		const msg = entry.message;
		const selector = targets.has(msg.toolCallId) ? msg.toolCallId : msg.toolCallId.split("|", 1)[0]!;
		if (!targets.has(selector)) continue;
		const details = msg.details as PacketDetails | undefined;
		if (msg.toolName !== "research_lookup" || msg.isError || details?.kind !== RECEIPT || !details.records?.length ||
			!details.task || details.task === task || details.records.some(record => protectedRecords.includes(record)) ||
			msg.content.length !== 1 || msg.content[0]?.type !== "text") {
			throw new Error("Select only verified packets from an earlier research task. Preserve the current task's evidence.");
		}
		const records = details.records.join(", ");
		const pointer = `Offloaded project evidence ${records}. Reopen current authorized versions with research_lookup packet. Original tool result stays in the session journal.`;
		const bytes = Buffer.byteLength(msg.content[0].text);
		if (bytes - Buffer.byteLength(pointer) < 256) throw new Error("Selected packet would reclaim less than 256 bytes.");
		matched.push({ id: msg.toolCallId, bytes, sha256: createHash("sha256").update(msg.content[0].text).digest("hex"), pointer });
		targets.delete(selector);
	}
	if (targets.size) throw new Error("Selected packet results are unavailable in this branch.");
	pi.appendEntry(ENTRY, { ...authorization, matched });
	return matched.map(item => ({ id: item.id, bytes: item.bytes }));
}

export function installProjection(pi: ExtensionAPI, check: (ctx: ExtensionContext, authorization: OffloadAuthorization) => Promise<unknown>) {
	const lastApplied = new Map<string, string>();
	pi.on("context", async ({ messages }, ctx) => {
		const model = ctx.model;
		if (ctx.agent.kind !== "main" || model?.provider !== "pixel" || model.api !== "openai-responses") return;
		if (hasPendingContextWork(ctx)) return;
		const branch = ctx.sessionManager.getBranch();
		const saved = branch.findLast(entry => entry.type === "reset_boundary" || entry.type === "compaction" || entry.type === "branch_summary" ||
			entry.type === "custom" && entry.customType === ENTRY ||
			entry.type === "message" && entry.message.role === "toolResult" && entry.message.toolName === "research_project" &&
			(entry.message.details as { contextBoundary?: boolean } | undefined)?.contextBoundary);
		if (!saved || saved.type !== "custom" || saved.customType !== ENTRY) return;
		const intent = saved.data as (OffloadAuthorization & { matched: Selection[] }) | undefined;
		if (!Array.isArray(intent?.matched) || intent.matched.length > 8 || typeof intent.task !== "string" ||
			!Number.isSafeInteger(intent.fence) || !Number.isSafeInteger(intent.revision)) return;
		if (!messages.some(message => message.role === "toolResult" && intent.matched.some(item => item.id === message.toolCallId))) return;
		const manager = ctx.sessionManager;
		const sessionId = manager.getSessionId(), leaf = manager.getLeafId();
		try {
			await check(ctx, { task: intent.task, fence: intent.fence, revision: intent.revision });
		} catch {
			return;
		}
		if (ctx.model !== model || manager.getSessionId() !== sessionId || manager.getLeafId() !== leaf || hasPendingContextWork(ctx)) return;
		let out: typeof messages | undefined;
		let changed = 0;
		for (let index = 0; index < messages.length; ++index) {
			const msg = messages[index]!;
			if (msg.role !== "toolResult" || msg.toolName !== "research_lookup" || msg.isError || msg.content.length !== 1 ||
				msg.content[0]?.type !== "text" || (msg.details as PacketDetails | undefined)?.kind !== RECEIPT) continue;
			const replacement = intent.matched.find(item => item.id === msg.toolCallId);
			if (!replacement || replacement.bytes !== Buffer.byteLength(msg.content[0].text) || typeof replacement.pointer !== "string" ||
				replacement.sha256 !== createHash("sha256").update(msg.content[0].text).digest("hex")) continue;
			out ??= messages.slice();
			out[index] = { ...msg, content: [{ type: "text", text: replacement.pointer }] };
			changed++;
		}
		if (!out) return;
		if (lastApplied.get(sessionId) !== saved.id) {
			if (lastApplied.size === 16) lastApplied.delete(lastApplied.keys().next().value!);
			lastApplied.set(sessionId, saved.id);
			pi.appendEntry(AUDIT, { packets: changed, intent: saved.id });
		}
		return { messages: out };
	});
}
