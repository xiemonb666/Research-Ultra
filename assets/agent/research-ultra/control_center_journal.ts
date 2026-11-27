import type { SessionEntry } from "@oh-my-pi/pi-coding-agent";
import { modelName, nonnegative } from "./control_center_data";
import { alias, dateMs, object, requestObservation, type Observation } from "./control_center_observation";

const LIMIT = 2048;
const methods = ["remote", "handoff", "soft", "snapcompact", "shake", "headless", "context-full"];
const toolStates = ["ready", "catalog", "pointers_only", "unchanged_pointer", "unverified_headroom", "over_budget", "unknown_packet",
	"unknown_view", "publication_unavailable", "unavailable", "unauthorized_role", "branch_advanced_retry_if_needed",
	"updated", "deleted", "invalidated", "not_found", "not_editable"];
const mechanismTools = ["clm_packet", "research_view", "retain", "recall", "memory_edit", "reflect"];
const deliveries = ["completed", "failed", "cancelled"];
const stopReasons = ["stop", "length", "toolUse", "error", "aborted", "content_filter"];
const fallbackTriggers = ["request-error", "agent-loop", "usage-preflight", "missing-credential"];

const carryReasons = ["branch or pending work changed", "unsupported active model or effort", "live history changed",
	"not an isolated direct input", "direct input not found", "all exact bindings already visible", "complete evidence exceeds packet bound",
	"current authorization changed", "capacity unverified", "insufficient native headroom", "exact evidence or authorization unverified"];

export interface JournalProjection {
	events: Observation[];
	notes: { nit: number; concern: number; blocker: number };
	compactions: number;
	recallChanges: number;
	capped: boolean;
}

export function journalProjection(branch: readonly SessionEntry[], session: string): JournalProjection {
	const events: Observation[] = [];
	let priorPrompt: { model: string; epoch: number; total: number } | undefined;
	const notes = { nit: 0, concern: 0, blocker: 0 };
	let compactions = 0, recallChanges = 0;
	const calls = new Map<string, { link: string; memory?: string }>();
	for (let i = Math.max(0, branch.length - LIMIT); i < branch.length; i++) {
		const entry = branch[i]!;
		const at = dateMs(entry.timestamp);
		if (!at) continue;
		const id = `${session}:${alias("e", entry.id)}`;
		const base = { id, at, current: true, session, source: "journal", agent: "main" } as const;
		if (entry.type === "compaction") {
			compactions++;
			events.push({ ...base, kind: "context", label: "Compaction", state: methods.includes(entry.method ?? "") ? entry.method! : "method unknown",
				link: id, details: [`Before ${nonnegative(entry.tokensBefore) ?? "—"} · after ${nonnegative(entry.tokensAfter) ?? "—"} tokens`,
					`Retained from ${alias("e", entry.firstKeptEntryId)}`, entry.warning ? "Native progress guard recorded a warning." : "No warning recorded.",
					"Reason is not carried by this journal entry. Token estimates do not prove evidence or cache recovery."] });
		} else if (entry.type === "model_change") {
			const [provider, model] = entry.model.split("/", 2);
			const trigger = fallbackTriggers.find(value => value === entry.fallback?.trigger);
			events.push({ ...base, kind: "agent", label: "Model selection", model: modelName(provider, model),
				state: trigger ?? "recorded", details: [entry.resolvedModelIsFallback ? "Fallback model selected" : "Session model changed"] });
		} else if (entry.type === "model_usage" && entry.cacheRefresh) {
			events.push({ ...base, id: `${id}:warm`, kind: "context", label: "Cache refresh", state: entry.cacheRefresh.hit ? "cache read" : "no cache read",
				model: modelName(entry.provider, entry.model), link: id, details: ["Native cache refresh receipt; separate from ordinary prompt reuse."] });
		} else if (entry.type === "reset_boundary" || entry.type === "branch_summary") {
			events.push({ ...base, kind: "context", label: entry.type === "reset_boundary" ? "Context reset" : "Branch summary", state: "recorded", details: [] });
		} else if (entry.type === "custom" && entry.customType === "research-ultra:view:v1") {
			const focus = object(entry.data);
			const link = typeof focus?.callId === "string" ? alias("call", focus.callId) : undefined;
			events.push({ ...base, kind: "context", label: "Phase focus pointer", state: "recorded", link,
				details: [`Scope ${focus?.scope === "expanded" ? "expanded" : focus?.scope === "required" ? "required" : "unknown"}`,
					"A focus pointer is not a current revalidation of evidence."] });
		} else if (entry.type === "custom" && entry.customType === "research-ultra:carry:v1") {
			const receipt = object(entry.data);
			const state = receipt?.state;
			if (state !== "declined" && state !== "admitted" && state !== "not reached") continue;
			events.push({ ...base, kind: "context", label: "Evidence Carry", state, details: [
				...(typeof receipt.reason === "string" && carryReasons.includes(receipt.reason) ? [`Reason: ${receipt.reason}`] : []),
				...(nonnegative(receipt.bytes) !== undefined ? [`${receipt.bytes} admitted bytes · not billed tokens`] : []),
				"Plugin decision receipt, not proof of delivery or scientific use.",
			] });
		} else if ((entry.type === "custom" && entry.customType === "memory_recall") ||
			(entry.type === "custom_message" && entry.customType === "memory-recall-changes")) {
			const changes = entry.type === "custom_message";
			const data = object(changes ? entry.details : entry.data);
			if (changes) recallChanges++;
			const memories = Array.isArray(data?.memories) ? data.memories : [];
			const links = memories.slice(0, 12).flatMap(item => typeof object(item)?.id === "string" ? [alias("mem", object(item)!.id as string)] : []);
			events.push({ ...base, kind: "memory", label: changes ? "Recall change delivered" : "Initial recall journal",
				state: memories.length ? "recorded" : "no items listed", link: links.length === 1 ? links[0] : undefined,
				details: [`${memories.length} item references in the snapshot. Relevance and causal effect are unmeasured.`, ...links] });
		} else if (entry.type === "custom_message" && entry.customType === "async-result") {
			const list = object(entry.details)?.jobs;
			for (const [i, value] of (Array.isArray(list) ? list.slice(0, 32) : []).entries()) {
				const job = object(value);
				if (typeof job?.jobId !== "string" || !job.jobId) continue;
				const link = alias("job", job.jobId);
				events.push({ ...base, id: `${id}:job:${i}`, kind: "job", label: "Native async result", state: "delivery journaled", link,
					details: [`Job ${link} · ${deliveries.find(value => value === job.status) ?? "unknown status"} · ${nonnegative(job.durationMs) ?? "—"} ms`,
						"Result entered the owning transcript; this alone does not identify a billed attempt."] });
			}
		} else if (entry.type === "custom_message" && entry.customType === "advisor") {
			const found = object(entry.details)?.notes;
			const counts = { nit: 0, concern: 0, blocker: 0 };
			for (const item of Array.isArray(found) ? found.slice(0, 128) : []) {
				const severity = object(item)?.severity;
				if (severity === "nit" || severity === "concern" || severity === "blocker") { counts[severity]++; notes[severity]++; }
			}
			events.push({ ...base, agent: "advisor", kind: "advisor", label: "Advisor delivery", state: counts.blocker ? "blocker" : counts.concern ? "concern" : "recorded",
				details: [`${counts.nit} nit · ${counts.concern} concern · ${counts.blocker} blocker · findings not copied`] });
		} else if (entry.type === "message") {
			const message = entry.message;
			if (message.role === "assistant") {
				const model = modelName(message.provider, message.model);
				const usage = message.usage;
				if (usage) events.push(requestObservation({ at, entry: alias("e", entry.id), session, current: true, lane: "main", model,
					stop: stopReasons.includes(message.stopReason) ? message.stopReason : "unknown",
					input: nonnegative(usage.input), output: nonnegative(usage.output), read: nonnegative(usage.cacheRead), write: nonnegative(usage.cacheWrite),
					total: nonnegative(usage.totalTokens), ttft: nonnegative(message.ttft), duration: nonnegative(message.duration),
					estimate: nonnegative(usage.cost?.total) || undefined }, "journal"));
				const anchor = message.contextSnapshot;
				const total = nonnegative(anchor?.promptTokens);
				if (anchor && total !== undefined && anchor.compactionEpoch !== undefined) {
					const route = `${message.provider}/${message.model}`;
					const delta = priorPrompt?.epoch === anchor.compactionEpoch && priorPrompt.model === route ? total - priorPrompt.total : undefined;
					priorPrompt = { model: route, epoch: anchor.compactionEpoch, total };
					const removed = nonnegative(anchor.historyRewriteTokensRemoved);
					events.push({ ...base, id: `${id}:anchor`, kind: "context", label: "Provider prompt anchor", state: "recorded", model, link: id,
						details: [`Prompt ${total} tokens · delta ${delta ?? "—"} against preceding recorded same route/epoch`,
							`Non-message ${nonnegative(anchor.nonMessageTokens) ?? "—"} · tool schema ${nonnegative(anchor.toolSchemaTokens) ?? "—"} · local rewrite ${removed ?? "—"}`] });
				}
				for (const block of message.content ?? []) {
					if (block.type !== "toolCall" || !mechanismTools.includes(block.name)) continue;
					const target = block.name === "memory_edit" && typeof block.arguments?.id === "string" ? alias("mem", block.arguments.id) : undefined;
					calls.set(block.id, { link: id, memory: target });
				}
			} else if (message.role === "toolResult" && mechanismTools.includes(message.toolName)) {
				const memory = message.toolName === "memory_edit" || message.toolName === "retain" || message.toolName === "recall" || message.toolName === "reflect";
				const status = object(message.details)?.status;
				const state = typeof status === "string" && toolStates.includes(status) ? status : message.isError ? "error" : "result recorded";
				const call = calls.get(message.toolCallId);
				events.push({ ...base, kind: memory ? "memory" : "context", label: message.toolName, state,
					link: call?.link ?? alias("call", message.toolCallId), related: [alias("call", message.toolCallId), ...(call?.memory ? [call.memory] : [])], details: [
						...(call ? [`Model entry: ${call.link}`] : []),
						state === "ready" ? "Tool reported verified admission. Subsequent use is not measured." : "Tool result metadata only; arguments and contents are omitted."] });
			}
		}
	}
	return { events, notes, compactions, recallChanges, capped: branch.length > LIMIT };
}
