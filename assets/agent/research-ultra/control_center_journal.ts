import { createHash } from "node:crypto";
import type { SessionEntry } from "@oh-my-pi/pi-coding-agent";
import { modelName, nonnegative } from "./control_center_data";
import { alias, dateMs, object, requestObservation, type EventKind, type IndexedRequest, type Lane, type Observation } from "./control_center_observation";

const LIMIT = 2048;
const EVENT_LIMIT = 4 * LIMIT;
const methods = ["remote", "handoff", "soft", "snapcompact", "shake", "headless", "context-full"];
const toolStates = ["ready", "catalog", "pointers_only", "unchanged_pointer", "unverified_headroom", "over_budget", "unknown_packet",
	"unknown_view", "publication_unavailable", "unavailable", "unauthorized_role", "branch_advanced_retry_if_needed",
	"unverified_or_insufficient_headroom", "branch_or_capacity_changed", "checkpoint_evidence_changed", "offload_staged", "offload_disabled", "pending_context_work",
	"updated", "deleted", "invalidated", "not_found", "not_editable", "checkpoint_task_revised"];
const waitStates = ["ready", "waiting", "timeout", "watch_unavailable", "already_waiting", "session_changed"];
const toolKinds: Readonly<Record<string, EventKind>> = {
	task: "agent", todo: "task", advise: "advisor", clm_packet: "context", research_view: "context",
	research_project: "task", research_lookup: "task", retain: "memory", recall: "memory", memory_edit: "memory", reflect: "memory", write: "communication",
};
const projectOperations: Readonly<Record<string, EventKind>> = {
	board: "task", join: "task", define: "task", revise: "task", reopen: "task", assign: "task", claim: "task", finish: "task", release: "task", cancel: "task", transfer: "task", deliverable: "task",
	checkpoint: "context", park: "task", restore: "context", packet: "context", offload: "context", run: "job", advance: "harness",
	inbox: "communication", wait: "communication", send: "communication", ack: "communication", subscribe: "communication", unsubscribe: "communication",
	knowledge: "knowledge", knowledge_search: "knowledge", knowledge_open: "knowledge", knowledge_link: "knowledge",
	discovery: "science", science_question: "science", science_experiment: "science",
	harness_enroll: "harness", harness_stage: "harness", harness_transfer: "harness", harness_inspect: "harness",
};
const deliveries = ["completed", "failed", "cancelled"];
const mailWakes = ["durable_only", "ineligible", "coalesced", "injected", "woken", "failed"] as const;
const stopReasons = ["stop", "length", "toolUse", "error", "aborted", "content_filter", "pause", "cancelled"];
const purposes = ["job-caption", "job-widget", "task-completion-probe", "task-label", "title", "title-fork", "discarded-turn", "recap",
	"compaction", "cache-warm", "commit", "judgment", "mnemopi", "memory-extraction", "memory-consolidation", "prewalk"];
const todoOperations = ["init", "start", "done", "rm", "drop", "append", "view"];
const taskStates = ["queued", "claimed", "succeeded", "interrupted"];
const waveStates = ["registered", "already_running", "unavailable", "refused"];
const editOperations = ["update", "forget", "invalidate"];
const viewActions = ["inspect", "focus", "recall"];
const RESULT_LIMIT = 128 * 1024;
const REF_LIMIT = 24;
const TASK_ID = /^[a-z0-9][a-z0-9_-]{0,71}$/;
const ACTOR_ID = /^[a-f0-9]{24}$/;
const COMMAND = /^(?:python(?:3|\.exe)?(?:[ \t]+-B)?[ \t]+(?:\$ru|[^\s;]+[/\\]research_ultra\.py|research_ultra\.py)[ \t]+tasks|(?:ru|research-ultra)[ \t]+tasks)[ \t]+(submit|approve|unapprove|run|attest|revoke|adopt|finish-external|harness-enroll|harness-stage|harness-transfer|science-question|science-experiment|knowledge-link)(?=\s|$)/i;
const fallbackTriggers = ["request-error", "agent-loop", "usage-preflight", "missing-credential"];

const carryReasons = ["branch or pending work changed", "unsupported active model or effort", "live history changed",
	"not an isolated direct input", "direct input not found", "all exact bindings already visible", "complete evidence exceeds packet bound",
	"current authorization changed", "capacity unverified", "insufficient native headroom", "exact evidence or authorization unverified"];

type Fields = Record<string, unknown>;
type Evidence = Pick<Observation, "state" | "level" | "task" | "details" | "related" | "route" | "recipients" | "wake">;

interface InboxItem {
	id: number;
	sender: string;
	task?: string;
	commit?: number;
	bodyDigest?: string;
}

type ResearchReceipt =
	| { operation: "inbox"; mode: "exact" | "full" | "summary"; items: InboxItem[] }
	| { operation: "packet"; records: string[]; task?: string }
	| { operation: "send"; message: number; replyTo: number; task?: string; recipients: string[]; bodyDigest: string }
	| { operation: "define"; children: { task: string; parent: string }[] };

/** Bounded receipt metadata for Communication. It carries no tool payload or body text. */
export type ResearchJournalEvent = Observation & {
	research?: ResearchReceipt & { invocation: string; previous?: string };
};

export function mailBodyDigest(text: string) {
	return createHash("sha256").update(text).digest("hex");
}

interface ToolAction {
	kind: EventKind;
	label: string;
	operation?: string;
	data?: Fields;
}

interface Call {
	name: string;
	entry: string;
	model: Observation["model"];
	action: ToolAction;
	trace?: { invocation: string; previous?: string; segment: number };
}

function member<T extends string>(value: unknown, choices: readonly T[]): T | undefined {
	return choices.find(choice => choice === value);
}

function taskId(value: unknown): string | undefined {
	return typeof value === "string" && TASK_ID.test(value) ? value : undefined;
}

function opaqueRef(prefix: string, value: unknown): string | undefined {
	return typeof value === "string" && value.length > 0 && value.length <= 512 ? alias(prefix, value) : undefined;
}

function actorId(value: unknown): string | undefined {
	return typeof value === "string" && ACTOR_ID.test(value) ? value : undefined;
}

function counter(value: unknown, min = 0): number | undefined {
	return typeof value === "number" && Number.isSafeInteger(value) && value >= min ? value : undefined;
}

function resultText(value: unknown): string | undefined {
	if (!Array.isArray(value) || value.length !== 1) return undefined;
	const block = object(value[0]);
	return block?.type === "text" && typeof block.text === "string" ? block.text : undefined;
}

function jsonResult(text: string | undefined): Fields | undefined {
	if (!text || text.length > RESULT_LIMIT || text[0] !== "{") return undefined;
	try { return object(JSON.parse(text)); } catch { return undefined; }
}

function revisionRef(value: unknown): string | undefined {
	let id: string | undefined, version: number | undefined;
	if (typeof value === "string") {
		const match = /^([a-z0-9][a-z0-9_-]{0,71})@([1-9][0-9]{0,9})$/.exec(value);
		if (match && Number(match[2]) <= 2 ** 31 - 1) return value;
	} else if (Array.isArray(value)) {
		id = taskId(value[0]);
		version = counter(value[1], 1);
	} else {
		const record = object(value);
		id = taskId(record?.id);
		version = counter(record?.version, 1);
	}
	return id && version !== undefined && version <= 2 ** 31 - 1 ? `${id}@${version}` : undefined;
}

function references(values: unknown, read: (item: unknown) => string | undefined, limit = REF_LIMIT): string[] {
	const list: string[] = [];
	if (Array.isArray(values)) {
		for (let i = 0; i < Math.min(values.length, limit); i++) {
			const ref = read(values[i]);
			if (ref !== undefined) list.push(ref);
		}
	}
	return list;
}

function messageId(value: unknown): string | undefined {
	const id = counter(value, 1);
	return id === undefined ? undefined : `#${id}`;
}

function researchReceipt(action: ToolAction, body: Fields | undefined, callId: string): ResearchReceipt | undefined {
	if (!body || Object.hasOwn(body, "error")) return;
	const data = action.data;
	const task = taskId(data?.task);
	if (data?.task != null && !task) return;
	switch (action.operation) {
		case "inbox": {
			if (data?.notice !== undefined || (data?.mode !== undefined && data.mode !== "full" && data.mode !== "summary")) return;
			const exact = counter(data?.message, 1);
			if (data?.message !== undefined && (exact === undefined || data.mode === "summary")) return;
			const mode = exact !== undefined ? "exact" : data?.mode === "summary" ? "summary" : "full";
			const rows = mode === "exact" ? body.messages === undefined && [body.message] : body.message === undefined && body.messages;
			if (!Array.isArray(rows) || !rows.length || rows.length > 12) return;
			const items: InboxItem[] = [];
			for (const raw of rows) {
				const row = object(raw), id = counter(row?.id, 1), sender = actorId(row?.sender);
				const thread = taskId(row?.task), commit = counter(row?.event, 1);
				if (!row || id === undefined || !sender || (exact !== undefined && id !== exact) || (mode !== "full" && commit === undefined) ||
					(task !== undefined && task !== thread) || (row.task !== null && !thread) ||
					(row.event !== undefined && commit === undefined) || items.some(item => item.id === id)) return;
				if (mode === "summary") {
					if (typeof row.preview !== "string" || row.body !== undefined) return;
					items.push({ id, sender, task: thread, commit });
				} else {
					if (typeof row.body !== "string" || !row.body.length || row.body.length > 4000) return;
					items.push({ id, sender, task: thread, commit, bodyDigest: mailBodyDigest(row.body) });
				}
			}
			return { operation: "inbox", mode, items };
		}
		case "packet": {
			if (body.status !== "ready" || body.call !== callId || !Array.isArray(body.records) || !body.records.length || body.records.length > 64) return;
			const records: string[] = [];
			for (const raw of body.records) {
				const row = object(raw), ref = row && revisionRef(row);
				if (!ref || typeof row?.text !== "string" || records.includes(ref)) return;
				records.push(ref);
			}
			const requested = data?.evidence ?? [];
			if (!Array.isArray(requested) || requested.length > 12 || (!task && !requested.length) ||
				requested.some(raw => { const ref = revisionRef(raw); return !ref || !records.includes(ref); })) return;
			return { operation: "packet", records, task };
		}
		case "send": {
			const message = counter(body.message, 1), replyTo = counter(data?.replyTo, 1);
			if (message === undefined || replyTo === undefined || message <= replyTo || body.duplicate !== false ||
				!Array.isArray(body.recipients) || !body.recipients.length || body.recipients.length > 64 ||
				typeof data?.text !== "string" || !data.text.length || data.text.length > 4000) return;
			const recipients: string[] = [];
			for (const value of body.recipients) {
				const actor = actorId(value);
				if (!actor || recipients.includes(actor)) return;
				recipients.push(actor);
			}
			const direct = actorId(data?.to);
			if (direct ? recipients.length !== 1 || recipients[0] !== direct : !member(data?.to, ["team", "project", "subscribers"])) return;
			return { operation: "send", message, replyTo, task, recipients, bodyDigest: mailBodyDigest(data.text) };
		}
		case "define": {
			if (!Array.isArray(body.registered) || !body.registered.length || !Array.isArray(data?.tasks) ||
				data.tasks.length > 12 || body.registered.length > data.tasks.length) return;
			const declared = new Map<string, string | undefined>();
			for (const raw of data.tasks) {
				const row = object(raw), id = taskId(row?.id);
				if (!id || declared.has(id)) return;
				declared.set(id, taskId(row?.parent));
			}
			const registered = new Set<string>(), children: { task: string; parent: string }[] = [];
			for (const raw of body.registered) {
				const task = taskId(raw);
				if (!task || !declared.has(task) || registered.has(task)) return;
				registered.add(task);
				const parent = declared.get(task);
				if (parent && parent !== task) children.push({ task, parent });
			}
			if (children.length) return { operation: "define", children };
		}
	}
}

function reusedToolIds(branch: readonly SessionEntry[], start: number) {
	const invocations = new Set<string>(), results = new Set<string>(), reused = new Set<string>();
	const note = (ids: Set<string>, id: unknown) => {
		if (typeof id !== "string" || !id || id.length > 512) return;
		if (ids.has(id)) reused.add(id); else ids.add(id);
	};
	for (let i = start; i < branch.length; i++) {
		const entry = branch[i]!;
		if (entry.type !== "message") continue;
		const message = object(entry.message);
		if (message?.role === "toolResult") note(results, message.toolCallId);
		else if (message?.role === "assistant" && Array.isArray(message.content)) {
			for (let j = 0; j < Math.min(message.content.length, 128); j++) {
				const row = object(message.content[j]);
				if (row?.type === "toolCall") note(invocations, row.id);
			}
		}
	}
	return reused;
}

function toolAction(name: string, args?: Fields): ToolAction | undefined {
	if (!Object.hasOwn(toolKinds, name)) return undefined;
	const kind = toolKinds[name]!;
	if (name === "write") {
		const path = args?.path;
		if (typeof path !== "string" || !/^agent:\/\/(?:all|[\w.-]{1,80})(?:\?progress)?$/i.test(path)) return undefined;
		return { kind, label: "Native Agent message" };
	}
	if (name === "research_project" || name === "research_lookup") {
		const operation = args?.operation;
		if (typeof operation !== "string" || !Object.hasOwn(projectOperations, operation)) return { kind, label: name };
		if (((operation === "inbox" || operation === "packet") && name !== "research_lookup") ||
			((operation === "send" || operation === "define") && name !== "research_project")) return { kind, label: name };
		const data = object(args?.data);
		const domain = operation === "advance" && data?.kind === "science" ? "science" : projectOperations[operation]!;
		const label = domain === "knowledge" && operation !== "knowledge" ? "RU-SKB" : "RU project";
		return { kind: domain, label: `${label} · ${operation}`, operation, data };
	}
	if (name === "task") return { kind, label: "Native task dispatch" };
	if (name === "todo") return { kind, label: "Native todo", operation: member(args?.op, todoOperations) };
	if (name === "memory_edit") return { kind, label: name, operation: member(args?.op, editOperations), data: args };
	if (name === "research_view") return { kind, label: name, operation: member(args?.action, viewActions) };
	return { kind, label: name };
}

function todoDetails(phases: unknown): string[] {
	if (!Array.isArray(phases)) return [];
	const counts = { pending: 0, in_progress: 0, completed: 0, abandoned: 0 };
	let inspected = 0;
	for (let i = 0; i < Math.min(phases.length, 64) && inspected < 256; i++) {
		const tasks = object(phases[i])?.tasks;
		if (!Array.isArray(tasks)) continue;
		for (let j = 0; j < tasks.length && inspected < 256; j++, inspected++) {
			const status = object(tasks[j])?.status;
			if (status === "pending" || status === "in_progress" || status === "completed" || status === "abandoned") counts[status]++;
		}
	}
	return [`${counts.pending} pending · ${counts.in_progress} in progress · ${counts.completed} completed · ${counts.abandoned} abandoned`,
		...(inspected === 256 || phases.length > 64 ? ["Todo counts are bounded."] : [])];
}

function projectReceipt(action: ToolAction, body: Fields | undefined, details: Fields | undefined, bytes: number | undefined): Evidence {
	const operation = action.operation;
	const status = member(details?.status, toolStates) ?? member(body?.status, toolStates);
	const task = taskId(body?.task) ?? taskId(details?.task) ?? (body?.effect === "checkpoint_saved" || status === "offload_staged" ? taskId(action.data?.task) : undefined);
	let state = status ?? "result recorded";
	let level: Evidence["level"] = "executed";
	let related: string[] = [];
	let wake: Observation["wake"];
	const facts: string[] = [];
	const admission = object(details?.admission);
	if (admission) {
		const reserve = counter(admission.reserve, 1), offered = counter(admission.offered), rechecked = counter(admission.rechecked);
		facts.push(`Output and review reserve: ${reserve ?? "—"} tokens`, `Transport allowance: ${offered ?? "—"} → ${rechecked ?? "—"} bytes`);
	}
	switch (operation) {
		case "define": {
			related = references(body?.registered, taskId);
			if (Array.isArray(body?.registered)) state = related.length ? "defined" : "already defined";
			// A parent in the committed declaration identifies a split. Requested IDs alone do not.
			const declarations = action.data?.tasks;
			if (Array.isArray(declarations)) for (let i = 0; i < Math.min(declarations.length, 12); i++) {
				const item = object(declarations[i]);
				const id = taskId(item?.id), parent = taskId(item?.parent);
				if (id && parent && related.includes(id)) facts.push(`Split: ${parent} → ${id}`);
			}
			if (facts.length) state = "split";
			break;
		}
		case "revise":
		case "reopen":
		case "assign": {
			const revision = counter(body?.revision, 1), fence = counter(body?.fence);
			if (task && revision !== undefined && fence !== undefined) {
				state = operation === "revise" ? "research_task_revised" : operation === "reopen" ? "research_task_reopened" : "research_task_assigned";
				facts.push(`Revision: ${revision}`, `Fence: ${fence}`);
			}
			break;
		}
		case "claim":
		case "restore":
		case "checkpoint":
		case "park":
		case "finish":
		case "release":
		case "cancel":
		case "transfer": {
			const fence = counter(body?.fence, 1);
			const revision = counter(body?.revision ?? object(body?.checkpoint)?.revision, 1);
			if (fence !== undefined) facts.push(`Fence: ${fence}`);
			if (revision !== undefined) facts.push(`Checkpoint revision: ${revision}`);
			if (operation === "claim" && task && fence !== undefined) state = "claimed";
			else if (operation === "restore" && task && revision !== undefined) state = status ?? "restored";
			else if (operation === "checkpoint" && body?.effect === "checkpoint_saved" && revision !== undefined) state = "checkpoint_saved";
			else if (task && fence !== undefined) state = member(body?.state, taskStates) ?? state;
			related = references(body?.evidence, revisionRef);
			if (operation === "transfer" && state === "claimed") {
				const recipient = opaqueRef("actor", action.data?.to);
				if (recipient) facts.push(`Recipient: ${recipient}`);
				state = "transferred";
			}
			break;
		}
		case "wait": {
			state = member(body?.status, waitStates) ?? state;
			const event = counter(body?.event, 1);
			if (state === "ready" && event !== undefined) {
				related = references(body?.messages, messageId, 12);
				facts.push(`Ledger event: ${event}`);
			}
			break;
		}
		case "inbox": {
			const exact = object(body?.message);
			const id = messageId(exact?.id);
			if (id && id === messageId(action.data?.message) && action.data?.mode !== "summary" && body?.messages === undefined) {
				related = [id];
				state = "read";
				facts.push("Exact mailbox message returned.");
				break;
			}
			if (Array.isArray(body?.messages) && body.message === undefined && action.data?.message === undefined && action.data?.notice === undefined) {
				related = references(body.messages, item => messageId(object(item)?.id), 12);
				state = body.messages.length ? "read" : "empty";
				if (typeof body.more === "boolean") facts.push(body.more ? "More messages available." : "End of returned inbox page.");
			}
			break;
		}
		case "send": {
			const id = messageId(body?.message);
			if (id) {
				related = [id];
				state = body?.duplicate === true ? "duplicate" : "sent";
				if (Array.isArray(body?.recipients)) facts.push(`Recipients: ${body.recipients.length}`);
				if (body?.duplicate === false) {
					const mode = member(body?.wake, mailWakes);
					if (mode && body?.live === (mode === "injected" || mode === "woken")) wake = mode;
					else if (body?.wake === undefined && body?.live === true) wake = "accepted";
					if (wake === "accepted") facts.push("Native mailbox pointer accepted.");
					else if (wake === "injected" || wake === "woken") facts.push(`Native mailbox pointer accepted · ${wake}`);
					else if (wake) facts.push(`Native mailbox pointer outcome · ${wake}`);
				}
			}
			break;
		}
		case "ack":
			if (Array.isArray(body?.acked)) {
				related = references(body.acked, messageId);
				const notices = Array.isArray(body?.notices_acked) ? body.notices_acked.length : 0;
				state = related.length || notices ? "acknowledged" : "no new acknowledgments";
				if (notices) facts.push(`Notices: ${notices}`);
			}
			break;
		case "packet":
			if (status === "ready") {
				related = references(details?.records ?? body?.records, revisionRef);
				if (bytes !== undefined) facts.push(`Returned bytes: ${bytes}`);
				level = "integrity";
			}
			break;
		case "offload":
			if (status === "offload_staged" && Array.isArray(body?.selected)) {
				level = "decision";
				for (const item of body.selected.slice(0, 8)) {
					const selected = object(item);
					const ref = opaqueRef("call", selected?.id), size = counter(selected?.bytes);
					if (!ref || size === undefined) continue;
					related.push(ref);
					facts.push(`${ref} · ${size} bytes`);
				}
			}
			break;
		case "knowledge_search":
			if (status === "catalog") related = references(body?.matches, revisionRef, 8);
			break;
		case "knowledge_open":
		case "knowledge_link":
			if (status === "ready") {
				const selected = revisionRef(body);
				const source = revisionRef(body?.source);
				if (selected) related.push(selected);
				if (source) related.push(source);
				if (operation === "knowledge_open") related.push(...references(body?.dependencies, revisionRef));
				level = "integrity";
			}
			break;
		case "run":
		case "advance": {
			state = member(body?.state, waveStates) ?? state;
			const job = opaqueRef("job", body?.job);
			if (job) related.push(job);
			if (state === "registered" || state === "already_running") facts.push("Native job registration. Scheduler admission and independent review are separate records.");
			break;
		}
		case "harness_enroll":
		case "harness_stage":
		case "harness_transfer":
		case "science_question":
		case "science_experiment": {
			const id = taskId(body?.episode ?? body?.question ?? body?.experiment);
			if (id && !object(action.data?.custodian)) { related.push(id); state = "registered"; }
			break;
		}
		case "deliverable":
			if (typeof body?.independently_accepted === "boolean") {
				state = body.independently_accepted ? "accepted" : "review pending";
				if (body.independently_accepted) level = "verified";
			}
			break;
	}
	if (task) facts.unshift(`Task: ${task}`);
	if (related.length) facts.push(`${action.kind === "communication" ? "Message IDs" : "References"}: ${related.join(", ")}`);
	return { state, level, task, related, details: facts, ...(wake ? { wake } : {}) };
}

function toolReceipt(name: string, action: ToolAction, result: Fields, body: Fields | undefined): Evidence {
	const details = object(result.details);
	const text = resultText(result.content);
	const status = member(details?.status, toolStates) ?? member(body?.status, toolStates);
	if (name === "write" && details?.op === "send" && Array.isArray(details.receipts)) {
		const recipients: string[] = [], rows: string[] = [];
		let delivered = 0;
		for (const raw of details.receipts.slice(0, 64)) {
			const row = object(raw);
			const recipient = opaqueRef("agent", row?.to), state = member(row?.outcome, ["injected", "woken", "revived", "failed"]);
			if (!recipient || !state) continue;
			recipients.push(recipient);
			rows.push(`Native delivery: ${recipient} · ${state}`);
			if (state !== "failed") delivered++;
		}
		return { state: delivered ? "delivery journaled" : "unavailable", level: delivered ? "executed" : "invoked",
			route: details.to === "all" ? "team" : "direct", recipients, details: rows };
	}
	if (result.isError !== false) return { state: status ?? member(body?.state, waveStates) ?? "error", level: "invoked", details: [] };
	if (name === "research_project" || name === "research_lookup") {
		return projectReceipt(action, body, details, action.operation === "packet" && text ? Buffer.byteLength(text) : undefined);
	}
	let state = status ?? "result recorded";
	let level: Evidence["level"] = "executed";
	const facts: string[] = [];
	const refs: string[] = [];
	if (name === "todo" && Array.isArray(details?.phases)) {
		const op = member(details.op, todoOperations);
		if (op && (action.operation === undefined || op === action.operation)) {
			state = op === "view" ? "read" : "updated";
			facts.push(`Operation: ${op}`, ...todoDetails(details.phases));
		}
	} else if (name === "task") {
		const async = object(details?.async);
		const dispatched = member(async?.state, ["running", "completed", "failed"]);
		const job = dispatched && opaqueRef("job", async?.jobId);
		if (job) refs.push(job);
		const results = details?.results, progress = details?.progress;
		for (const list of [results, progress]) if (Array.isArray(list)) {
			for (const item of list.slice(0, 32)) {
				const agent = object(item);
				if (!agent || (agent.agent !== "research-collaborator" && agent.agent !== "research-challenger")) continue;
				if (!member(agent.status, ["running", "completed", "failed", "aborted"]) && typeof agent.exitCode !== "number") continue;
				const ref = opaqueRef("agent", agent.id);
				if (ref && !refs.includes(ref)) refs.push(ref);
			}
		}
		if (job || refs.length || (Array.isArray(results) && results.length)) state = "dispatch recorded";
	} else if (name === "clm_packet" || name === "research_view") {
		if (status === "ready") {
			const id = taskId(body?.id);
			if (id) refs.push(id);
			refs.push(...references(body?.records, item => taskId(object(item)?.evidenceId)));
			if (text) facts.push(`Returned bytes: ${Buffer.byteLength(text)}`);
			level = "integrity";
		} else if (status === "catalog") {
			refs.push(...references(body?.packets, taskId));
		}
	} else if (name === "memory_edit") {
		const target = opaqueRef("mem", details?.id ?? action.data?.id);
		if (target && status) refs.push(target);
		if (action.operation) facts.push(`Operation: ${action.operation}`);
	} else if (name === "retain") {
		const count = counter(details?.count);
		if (count !== undefined) facts.push(`Memory items: ${count}`);
		const outcome = text && /^(\d{1,8}) memor(?:y|ies) (stored|queued)\.$/.exec(text.slice(0, 64));
		if (outcome && Number(outcome[1]) === count) state = outcome[2]!;
	} else if (name === "recall") {
		const found = text && /^Found (\d{1,8}) relevant memor(?:y|ies) \(as of /.exec(text.slice(0, 64));
		if (found) { state = "returned"; facts.push(`Memory items: ${Number(found[1])}`); }
		else if (text === "No relevant memories found.") state = "empty";
	} else if (name === "reflect") {
		if (text?.startsWith("Based on recalled memories:\n\n")) state = "returned";
		else if (text === "No relevant information found to reflect on.") state = "empty";
	}
	if (refs.length) facts.push(`References: ${refs.join(", ")}`);
	return { state, level, related: refs, details: facts };
}

function taskCarry(body: Fields | undefined, text: string | undefined): Evidence | undefined {
	const carry = object(body?.carry);
	const status = member(carry?.status, toolStates);
	if (!carry || !status) return undefined;
	const related = status === "ready" ? references(carry.records, revisionRef) : [];
	const details: string[] = [];
	if (status === "ready" && Array.isArray(carry.records)) {
		// The collaboration bridge writes this field last in compact JSON.
		const marker = ',"carry":';
		const start = text?.lastIndexOf(marker) ?? -1;
		if (text && start >= 0 && text.endsWith("}}")) details.push(`Carry receipt bytes: ${Buffer.byteLength(text.slice(start + marker.length, -1))}`);
		if (related.length) details.push(`References: ${related.join(", ")}`);
	}
	return { state: status, level: status === "ready" ? "integrity" : "decision", details, related };
}

function schedulerStep(job: Fields, content: unknown): { kind: "science" | "harness"; decision: Evidence; admission?: Evidence } | undefined {
	const jobId = job.jobId;
	if (job.type !== "bash" || job.label !== "Research Ultra authorized workflow" || job.status !== "completed" ||
		typeof jobId !== "string" || !/^ru-wave-[a-f0-9]{12}(?:-\d{1,6})?$/.test(jobId)) return undefined;
	const first = Array.isArray(content) ? object(content[0]) : undefined;
	const text = typeof content === "string" ? content : first?.type === "text" && typeof first.text === "string" ? first.text : undefined;
	if (!text || text.length > RESULT_LIMIT) return undefined;
	const marker = `Research Ultra workflow ${jobId} (scheduler exit 0)\n`;
	const start = text.indexOf(marker);
	if (start < 0 || text.indexOf(marker, start + marker.length) >= 0) return undefined;
	const end = text.indexOf("\n", start + marker.length);
	const output = jsonResult(text.slice(start + marker.length, end < 0 ? undefined : end));
	const step = object(output?.research_step);
	const episode = taskId(step?.episode), question = taskId(step?.question), task = taskId(step?.task);
	const state = member(step?.state, ["selected", "no_executable_step", "awaiting_independent_review"]);
	if ((!episode && !question) || (episode && question) || !state || (state === "selected" && !task)) return undefined;
	const kind = episode ? "harness" : "science";
	const details = [episode ? `Episode: ${episode}` : `Question: ${question}`];
	const lane = member(step?.lane, ["reference", "invariant", "domain", "composition"]);
	if (lane) details.push(`Lane: ${lane}`);
	if (task) details.push(`Task: ${task}`);
	const experiments = references(step?.experiments, taskId);
	if (experiments.length) details.push(`References: ${experiments.join(", ")}`);
	const decision: Evidence = { state, level: "decision", task, details, related: [episode ?? question!, ...experiments] };
	const targets = object(output?.targets);
	if (state !== "selected" || output?.admitted !== 1 || !task || !targets || !Object.hasOwn(targets, task)) return { kind, decision };
	const outcome = member(targets[task], ["queued", "running", "succeeded", "failed", "interrupted", "invalid_evidence", "uncertain"]);
	const admission: Evidence = { state: "admitted", level: "executed", task, details: outcome ? [`Execution state: ${outcome}`] : [] };
	return { kind, decision, admission };
}

function usageRow(data: Fields, row: Pick<IndexedRequest, "at" | "entry" | "session" | "current" | "lane">, purpose?: string): IndexedRequest | undefined {
	const usage = object(data.usage);
	if (!usage) return undefined;
	const provider = typeof data.provider === "string" ? data.provider : undefined;
	const model = typeof data.model === "string" ? data.model : undefined;
	return { ...row, model: modelName(provider, model), purpose, stop: member(data.stopReason, stopReasons) ?? "unknown",
		input: nonnegative(usage.input), output: nonnegative(usage.output), read: nonnegative(usage.cacheRead), write: nonnegative(usage.cacheWrite),
		total: nonnegative(usage.totalTokens), ttft: nonnegative(data.ttft), duration: nonnegative(data.duration),
		estimate: nonnegative(object(usage.cost)?.total) || undefined };
}

export interface JournalProjection {
	events: Observation[];
	notes: { nit: number; concern: number; blocker: number };
	compactions: number;
	recallChanges: number;
	capped: boolean;
}

export function journalProjection(branch: readonly SessionEntry[], session: string, options: { agent?: Lane; current?: boolean; actor?: string; actorSession?: string } = {}): JournalProjection {
	const events: ResearchJournalEvent[] = [];
	let priorPrompt: { model: string; epoch: number; total: number } | undefined;
	const notes = { nit: 0, concern: 0, blocker: 0 };
	let compactions = 0, recallChanges = 0, capped = branch.length > LIMIT;
	const agent = options.agent ?? "main";
	const current = options.current ?? true;
	const actor = options.actor && /^[a-z0-9_.:-]{1,96}$/i.test(options.actor) ? options.actor : undefined;
	const calls = new Map<string, Call>();
	const start = Math.max(0, branch.length - LIMIT);
	const reused = reusedToolIds(branch, start);
	let previousEntry: string | undefined, previousAssistant: string | undefined, segment = 0;
	for (let i = start; i < branch.length; i++) {
		if (events.length > EVENT_LIMIT + 256) { events.splice(0, 256); capped = true; }
		const entry = branch[i]!;
		const at = dateMs(entry.timestamp);
		if (!at) continue;
		if (typeof entry.id !== "string" || !entry.id || entry.id.length > 128) continue;
		// Late side-call usage may be interleaved but never supplies the input to an assistant decision.
		if (!(entry.type === "model_usage" && entry.activeLeafId !== undefined && entry.activeLeafId !== entry.id)) {
			if (previousEntry !== undefined && entry.parentId !== previousEntry) {
				previousAssistant = undefined;
				segment++;
			}
			previousEntry = entry.id;
		}
		const entryRef = alias("e", entry.id);
		const id = `${session}:${entryRef}`;
		const base = { id, at, current, session, source: "journal", agent, actor, actorSession: options.actorSession, origin: "native", level: "executed" } as const;
		if (entry.type === "compaction") {
			compactions++;
			calls.clear();
			previousAssistant = undefined;
			segment++;
			priorPrompt = undefined;
			events.push({ ...base, kind: "context", label: "Compaction", state: methods.includes(entry.method ?? "") ? entry.method! : "method unknown",
				origin: entry.fromExtension ? "unknown" : "native",
				link: id, details: [`Before ${nonnegative(entry.tokensBefore) ?? "—"} · after ${nonnegative(entry.tokensAfter) ?? "—"} tokens`,
					`Retained from ${opaqueRef("e", entry.firstKeptEntryId) ?? "—"}`, entry.warning ? "Native progress guard recorded a warning." : "No warning recorded.",
					"Reason is not carried by this journal entry. Token estimates do not prove evidence or cache recovery."] });
		} else if (entry.type === "model_change") {
			if (typeof entry.model !== "string") continue;
			const [provider, model] = entry.model.split("/", 2);
			const trigger = member(entry.fallback?.trigger, fallbackTriggers);
			events.push({ ...base, kind: "model", level: undefined, label: "Model selection", model: modelName(provider, model),
				state: trigger ?? "recorded", details: [entry.resolvedModelIsFallback ? "Fallback model selected" : "Session model changed"] });
		} else if (entry.type === "model_usage") {
			const rawPurpose = typeof entry.purpose === "string" ? entry.purpose : "";
			const purpose = rawPurpose === "compaction:handoff" || rawPurpose === "handoff" ? "compaction:handoff"
				: member(rawPurpose.split(":", 1)[0], purposes) ?? "other side call";
			const row = usageRow(entry as unknown as Fields, { at, entry: entryRef, session, current, lane: agent }, purpose);
			if (row) events.push({ ...requestObservation(row, "journal"), actor, origin: "native", level: "executed" });
			if (entry.cacheRefresh && typeof entry.cacheRefresh.hit === "boolean") {
				events.push({ ...base, id: `${id}:warm`, kind: "context", label: "Cache refresh", state: entry.cacheRefresh.hit ? "cache read" : "no cache read",
					model: modelName(entry.provider, entry.model), link: id, details: ["Native cache refresh receipt; separate from ordinary prompt reuse."] });
			}
		} else if (entry.type === "reset_boundary" || entry.type === "branch_summary") {
			priorPrompt = undefined;
			calls.clear();
			previousAssistant = undefined;
			segment++;
			const reset = entry.type === "reset_boundary";
			events.push({ ...base, kind: "context", label: reset ? "Context reset" : "Branch summary", state: "recorded",
				origin: reset && agent === "main" ? "user" : "native", actor: reset && agent === "main" ? "User" : actor, details: [] });
		} else if (entry.type === "custom" && entry.customType === "research-ultra:offload-applied:v1") {
			previousAssistant = undefined;
			segment++;
			const audit = object(entry.data);
			const packets = counter(audit?.packets);
			const intent = opaqueRef("e", audit?.intent);
			if (packets !== undefined) events.push({ ...base, kind: "context", label: "Evidence offload", state: "projected",
				link: intent && `${session}:${intent}`, details: [`${packets} prior packet results replaced with references for this request preparation`] });
		} else if (entry.type === "custom" && entry.customType === "research-ultra:view:v1") {
			const focus = object(entry.data);
			const link = opaqueRef("call", focus?.callId);
			const phase = taskId(focus?.phase);
			events.push({ ...base, kind: "context", label: "Phase focus pointer", state: "recorded", link,
				details: [`Scope ${focus?.scope === "expanded" ? "expanded" : focus?.scope === "required" ? "required" : "unknown"}`,
					...(phase ? [`Phase: ${phase}`] : []), "A focus pointer is not a current revalidation of evidence."] });
		} else if (entry.type === "custom" && entry.customType === "research-ultra:carry:v1") {
			const receipt = object(entry.data);
			const state = receipt?.state;
			if (state !== "declined" && state !== "admitted" && state !== "not reached") continue;
			const bytes = counter(receipt?.bytes);
			events.push({ ...base, kind: "context", label: "Evidence Carry", state, origin: "user", actor: "User", level: "decision", details: [
				...(typeof receipt?.reason === "string" && carryReasons.includes(receipt.reason) ? [`Reason: ${receipt.reason}`] : []),
				...(bytes !== undefined ? [`${bytes} admitted bytes · not billed tokens`] : []),
				"Plugin decision receipt, not proof of delivery or scientific use.",
			] });
		} else if (entry.type === "custom" && entry.customType === "user_todo_edit") {
			const phases = object(entry.data)?.phases;
			if (Array.isArray(phases)) events.push({ ...base, kind: "task", label: "Native todo", state: "updated",
				origin: "user", actor: "User", details: todoDetails(phases) });
		} else if ((entry.type === "custom" && entry.customType === "memory_recall") ||
			(entry.type === "custom_message" && entry.customType === "memory-recall-changes")) {
			const changes = entry.type === "custom_message";
			const data = object(changes ? entry.details : entry.data);
			if (changes) recallChanges++;
			const memories = Array.isArray(data?.memories) ? data.memories : [];
			const links = references(memories, item => opaqueRef("mem", object(item)?.id), 12);
			events.push({ ...base, kind: "memory", label: changes ? "Recall change delivered" : "Initial recall journal",
				state: memories.length ? "recorded" : "no items listed", link: links.length === 1 ? links[0] : undefined,
				details: [`${memories.length} item references in the snapshot. Relevance and causal effect are unmeasured.`, ...links] });
		} else if (entry.type === "custom_message" && entry.customType === "async-result") {
			const list = object(entry.details)?.jobs;
			for (const [i, value] of (Array.isArray(list) ? list.slice(0, 32) : []).entries()) {
				const job = object(value);
				const link = opaqueRef("job", job?.jobId);
				if (!job || !link) continue;
				events.push({ ...base, id: `${id}:job:${i}`, kind: "job", label: "Native async result", state: "delivery journaled", link,
					details: [`Job ${link} · ${deliveries.find(value => value === job.status) ?? "unknown status"} · ${nonnegative(job.durationMs) ?? "—"} ms`,
						"Result entered the owning transcript; this alone does not identify a billed attempt."] });
				const step = schedulerStep(job, entry.content);
				if (step) {
					const label = step.kind === "harness" ? "Harness² advance" : "Science advance";
					events.push({ ...base, ...step.decision, id: `${id}:job:${i}:selection`, kind: step.kind, label, link });
					if (step.admission) events.push({ ...base, ...step.admission, id: `${id}:job:${i}:admission`, kind: step.kind, label, link });
				}
			}
		} else if (entry.type === "custom_message" && entry.customType === "advisor" && entry.display === true) {
			const observed = object(entry.details)?.notes;
			const counts = { nit: 0, concern: 0, blocker: 0 };
			const raw: string[] = [];
			const details: string[] = [];
			const showText = current && agent === "main";
			let total = 0;
			if (Array.isArray(observed)) {
				if (observed.length > 128) capped = true;
				for (let i = 0; i < Math.min(observed.length, 128); i++) {
					const note = object(observed[i]);
					if (typeof note?.note !== "string" || !note.note.length) continue;
					total++;
					const severity = note.severity;
					if (severity === "nit" || severity === "concern" || severity === "blocker") {
						counts[severity]++;
						notes[severity]++;
					}
					if (!showText || raw.length >= 4 || note.note.length > 4096) continue;
					const advisor = typeof note.advisor === "string" && note.advisor.length <= 96 && !/[\p{Cc}\p{Cf}\p{Zl}\p{Zp}]/u.test(note.advisor) ? note.advisor : undefined;
					const turn = counter(note.turn), before = counter(note.turnsAgo);
					details.push(`Advisor note ${raw.length + 1} · reviewer ${advisor || "—"} · severity ${member(severity, ["nit", "concern", "blocker"]) ?? "—"} · emitted at turn ${turn ?? "—"} · turns before delivery ${before ?? "—"}`);
					raw.push(note.note);
				}
			}
			if (total > raw.length || Array.isArray(observed) && observed.length > 128) details.push("Additional note text is outside the current view.");
			details.unshift(`${counts.nit} nit · ${counts.concern} concern · ${counts.blocker} blocker`);
			events.push({ ...base, agent: "advisor", actor: "Advisor", kind: "advisor", label: "Advisor delivery", state: counts.blocker ? "blocker" : counts.concern ? "concern" : "recorded",
				level: total ? "executed" : undefined, link: id, details, raw: raw.length ? raw : undefined });
		} else if (entry.type === "message") {
			const message = object(entry.message);
			if (message?.role === "user" || message?.role === "developer" || message?.role === "bashExecution" || message?.role === "pythonExecution") {
				calls.clear();
				previousAssistant = undefined;
				segment++;
			}
			if (message?.role === "assistant") {
				calls.clear();
				const previous = previousAssistant;
				previousAssistant = id;
				const row = usageRow(message, { at, entry: entryRef, session, current, lane: agent });
				const model = row?.model ?? modelName(typeof message.provider === "string" ? message.provider : undefined,
					typeof message.model === "string" ? message.model : undefined);
				if (row) events.push({ ...requestObservation(row, "journal"), actor, actorSession: options.actorSession,
					origin: agent === "advisor" ? "native" : "agent", level: "executed" });
				const anchor = object(message.contextSnapshot);
				const total = nonnegative(anchor?.promptTokens);
				const epoch = counter(anchor?.compactionEpoch);
				if (anchor && total !== undefined && epoch !== undefined && typeof message.provider === "string" && typeof message.model === "string") {
					const route = `${message.provider}/${message.model}`;
					const delta = priorPrompt?.epoch === epoch && priorPrompt.model === route ? total - priorPrompt.total : undefined;
					priorPrompt = { model: route, epoch, total };
					const removed = nonnegative(anchor.historyRewriteTokensRemoved);
					events.push({ ...base, id: `${id}:anchor`, kind: "context", level: undefined, label: "Provider prompt anchor", state: "recorded", model, link: id,
						details: [`Prompt ${total} tokens · delta ${delta ?? "—"} against preceding recorded same route/epoch`,
							`Non-message ${nonnegative(anchor.nonMessageTokens) ?? "—"} · tool schema ${nonnegative(anchor.toolSchemaTokens) ?? "—"} · local rewrite ${removed ?? "—"}`] });
				}
				if (!Array.isArray(message.content)) continue;
				if (message.content.length > 128) capped = true;
				for (let j = 0; j < Math.min(message.content.length, 128); j++) {
					const block = object(message.content[j]);
					if (block?.type !== "toolCall" || typeof block.name !== "string" || typeof block.id !== "string") continue;
					const callId = block.id;
					if (!callId || callId.length > 512) continue;
					const action = toolAction(block.name, object(block.arguments));
					if (!action) continue;
					const link = alias("call", callId);
					const invocation = `${id}:${link}:${j}`;
					if (!reused.has(callId)) {
						const trace = options.actorSession && message.content.length <= 128 ? { invocation, previous, segment } : undefined;
						calls.set(callId, { name: block.name, entry: id, model, action, trace });
					}
					events.push({ ...base, id: invocation, kind: action.kind, label: action.label, state: "invoked",
						origin: "agent", level: "invoked", model, link, related: [id], details: action.operation && !action.label.includes(" · ") ? [`Operation: ${action.operation}`] : [] });
				}
			} else if (message?.role === "toolResult" && typeof message.toolName === "string" && typeof message.toolCallId === "string") {
				const name = message.toolName, callId = message.toolCallId;
				if (!Object.hasOwn(toolKinds, name)) continue;
				const link = opaqueRef("call", callId);
				if (!link || reused.has(callId)) continue;
				const candidate = calls.get(callId);
				const call = candidate?.name === name ? candidate : undefined;
				const details = object(message.details);
				const direct = !calls.has(callId) && message.attribution === "user";
				const action = call?.action ?? toolAction(name, direct ? details : undefined);
				if (!action) continue;
				// An orphan result proves a journal row. Its operation, success and authorship remain unpaired.
				if (!call && !direct) {
					if (name === "research_view" || name === "clm_packet" || action.kind === "memory") {
						events.push({ ...base, kind: action.kind, label: action.label, origin: "unknown", level: undefined, link,
							state: member(details?.status, toolStates) ?? (message.isError ? "error" : "result recorded"),
							details: ["Tool result metadata only; arguments and contents are omitted."] });
					}
					continue;
				}
				calls.delete(callId);
				const project = name === "research_project" || name === "research_lookup";
				const payload = project || name === "research_view" || name === "clm_packet" ? resultText(message.content) : undefined;
				const body = jsonResult(payload);
				const receipt = toolReceipt(name, action, message, body);
				const origin = direct ? "user" : "agent";
				const attribution = { origin, actor: direct ? "User" : actor, model: call?.model } as const;
				const trace = call?.trace;
				const research = trace?.segment === segment && message.isError === false && message.attribution !== "user"
					? researchReceipt(action, body, callId) : undefined;
				events.push({ ...base, ...attribution, ...receipt, kind: action.kind, label: action.label, link: call?.entry ?? link,
					related: [link, ...(receipt.related ?? [])],
					...(research && trace ? { research: { ...research, invocation: trace.invocation, previous: trace.previous } } : {}) });
				if (call && message.isError === false && (action.operation === "claim" || action.operation === "restore")) {
					const carry = taskCarry(body, payload);
					if (carry) events.push({ ...base, ...attribution, ...carry, id: `${id}:carry`, kind: "context", label: "Task evidence Carry",
						link: call.entry, task: receipt.task, related: [link, ...(carry.related ?? [])] });
				}
			} else if (agent === "main" && message?.role === "bashExecution" && typeof message.command === "string") {
				const command = message.command;
				const operation = command.length <= 2048 && !/[\r\n|;&<>]/.test(command) ? COMMAND.exec(command.trimStart())?.[1]?.toLowerCase() : undefined;
				if (operation) {
					const code = counter(message.exitCode);
					events.push({ ...base, kind: "task", label: `RU CLI · ${operation}`, origin: "user", actor: "User",
						state: message.cancelled === true ? "cancelled" : code === 0 ? "completed" : code === undefined ? "recorded" : "failed",
						level: code !== undefined ? "executed" : "invoked", details: code === undefined ? [] : [`Exit code: ${code}`] });
				}
			}
		}
	}
	if (events.length > EVENT_LIMIT) { events.splice(0, events.length - EVENT_LIMIT); capped = true; }
	return { events, notes, compactions, recallChanges, capped };
}
