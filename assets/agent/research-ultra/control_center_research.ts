import type { Database } from "bun:sqlite";
import { isAbsolute, join } from "node:path";
import { type Source, withReadOnlyDb } from "./control_center_data";
import { alias, ledgerScope, object, type Observation } from "./control_center_observation";

const TASK_LIMIT = 512;
const EVENT_LIMIT = 384;
const MEMBER_LIMIT = 128;
const MESSAGE_LIMIT = 96;
const RECIPIENT_LIMIT = 64;
const DESIGN_LIMIT = 32;
const EVIDENCE_LIMIT = 32;
const TASK_ID = /^[a-z0-9][a-z0-9_-]{0,71}$/;
const ACTOR_ID = /^[a-f0-9]{24}$/;
const DIGEST = /^[a-f0-9]{64}$/;
const NATIVE_NAME = /^[\p{L}\p{N}_.@-]{1,80}$/u;
const TASK_KIND = /^[a-z][a-z0-9_.-]{0,39}$/i;
const TASK_STATES = ["queued", "claimed", "running", "external", "succeeded", "failed", "timeout", "timed_out", "interrupted",
	"uncertain", "invalid_evidence", "launch_failed", "cancelled", "group"] as const;
const REVIEW_KINDS = ["acceptance", "decision", "evidence", "authorization"] as const;
const DEP_KINDS = ["execution", "artifact", "receipt", ...REVIEW_KINDS] as const;
const ROLES = ["main", "research-collaborator", "research-challenger"] as const;
const ROUTES = ["team", "project", "subscribers"] as const;
const MAIL_TOPICS = ["coordination", "evidence_request", "evidence", "experiment_result", "disagreement", "falsification",
	"correction", "dependency", "handoff", "review"] as const;
const HARNESS_LANES = ["reference", "invariant", "domain", "composition"] as const;
const BASE_TABLES = ["settings", "tasks", "gates", "events"];
const PROJECT_TABLES = ["ru_participants", "ru_assignments", "ru_messages", "ru_delivery", "ru_task_evidence", "ru_evidence"];

export interface ResearchReview {
	kind: (typeof REVIEW_KINDS)[number];
	revision?: number;
	at?: number;
	protocol: boolean;
}

interface VersionRef { id: string; version: number }
export interface ResearchPin extends VersionRef { current?: boolean; shared?: VersionRef }
export interface ResearchTask {
	id: string;
	title: string;
	work: string | null;
	workTruncated?: boolean;
	revision?: number;
	assignee?: string;
	spec?: Partial<Record<"context" | "goal" | "constraints" | "deliverables" | "acceptance", string>>;
	kind: string;
	state: string;
	parent: string | null;
	deps: { task: string; require: (typeof DEP_KINDS)[number] }[];
	owner: string | null;
	fence: number | null;
	finisher?: string;
	reviews: ResearchReview[];
	evidence: ResearchPin[];
	history: Observation[];
	historyCapped: boolean;
}

export interface ResearchMember {
	id: string;
	name: string;
	nativeSession?: string;
	role: (typeof ROLES)[number];
	parent: string | null;
	depth: number;
	task?: string;
	outcomes: { task: string; state: string }[];
}

export interface ResearchDelivery { recipient: string; ackAt?: number; ackSequence?: number }
export interface ResearchMessageRefs {
	evidence?: VersionRef[];
	science?: { question?: string; hypothesis?: string; experiment?: string; protocol?: string };
}
export interface ResearchMessage {
	id: number;
	sender?: string;
	task?: string;
	topic?: string;
	route: (typeof ROUTES)[number] | "direct" | "unknown";
	priority?: number;
	replyTo?: number;
	replyArchived?: boolean;
	body?: string;
	refs?: ResearchMessageRefs;
	committed?: { seq: number; at: number };
	deliveries: ResearchDelivery[];
	recipientCount: number;
}

export interface ResearchHarnessArm { lane: (typeof HARNESS_LANES)[number]; task: string; component: string; state: string; reviews: ResearchReview[] }
export interface ResearchHarnessEpisode {
	id: string;
	family: string;
	cue: string;
	context?: string;
	parent: string | null;
	source: string | null;
	acquisitions: VersionRef[];
	arms: ResearchHarnessArm[];
	selectedProbes: ("invariant" | "domain")[];
	state: string;
	transfer?: { source: string; event: string; knowledge?: VersionRef };
}

export interface ResearchQuestion {
	id: string;
	parent: string | null;
	family?: string;
	prompt?: string;
	scope?: string;
	alphaPpm?: number;
	hypotheses: { id: string; mechanism?: string; conditions?: string; falsifier?: string; risk?: "ordinary" | "high" }[];
}

export interface ResearchExperiment {
	id: string;
	question: string;
	task: string;
	parent: string | null;
	mode?: "exploration" | "investigation" | "confirmation";
	state: string;
	alphaPpm: number;
	reviews: ResearchReview[];
	assessment: "unknown" | "awaiting_scientific_review" | "conflicting_reviews" | "acceptance_recorded" | "rejection_recorded";
	design?: VersionRef;
}

export interface ResearchKnowledge extends VersionRef {
	item: string;
	sourceVersion: number;
	current?: boolean;
	tasks: { id: string; state: string }[];
}

export interface ResearchEvidence {
	scope: "scheduler" | "project";
	events: Observation[];
	tasks: ResearchTask[];
	members: ResearchMember[];
	team: { maxDepth?: number; branches: string[][]; capped: boolean };
	messages: ResearchMessage[];
	messagesCapped: boolean;
	harness: ResearchHarnessEpisode[];
	questions: ResearchQuestion[];
	experiments: ResearchExperiment[];
	knowledge: ResearchKnowledge[];
	capped: boolean;
}

const SCHEDULER_EVENTS = {
	registered: true, approved: true, approval_withdrawn: true, admitted: true, spawned: true, blocked: true, external_adopted: true,
	gate_attested: true, gate_revoked: true, succeeded: true, failed: true, timed_out: true, timeout: true, interrupted: true,
	uncertain: true, launch_failed: true, recovered_without_replay: true, supervisor_started: true, supervisor_stopped: true,
	queued: true, fenced: true, cancelled: true, invalid_evidence: true, gpu_deferred: true,
};
const PROJECT_EVENTS = {
	collaboration_opened: true, collaborator_joined: true, research_task_defined: true, research_task_claimed: true, research_task_finish: true,
	research_task_release: true, research_task_parked: true, research_task_transfer: true, research_task_cancel: true, message_committed: true,
	research_task_revised: true, research_task_reopened: true, research_task_assigned: true,
	messages_acknowledged: true, evidence_published: true, evidence_retired: true, research_result_invalidated: true, context_checkpoint: true,
	harness_enrolled: true, harness_arm_staged: true, harness_transfer_staged: true, harness_step_selected: true, science_step_selected: true,
	research_step_deferred: true, knowledge_linked: true, knowledge_bound: true, mail_subscribe: true, mail_unsubscribe: true,
	blind_enrolled: true, blind_started: true, blind_invalidated: true, blind_dispatch_reserved: true, blind_report_recorded: true,
	blind_released: true, science_question_registered: true, science_experiment_registered: true,
};
const SCHEDULER_NAMES = JSON.stringify(Object.keys(SCHEDULER_EVENTS));
const PROJECT_NAMES = JSON.stringify([...Object.keys(SCHEDULER_EVENTS), ...Object.keys(PROJECT_EVENTS)]);

function match(value: unknown, pattern: RegExp) {
	return typeof value === "string" && pattern.test(value) ? value : undefined;
}

function choice<T extends string>(value: unknown, values: readonly T[]) {
	return typeof value === "string" && (values as readonly string[]).includes(value) ? value as T : undefined;
}

function integer(value: unknown, low = 1, high = Number.MAX_SAFE_INTEGER) {
	return typeof value === "number" && Number.isSafeInteger(value) && value >= low && value <= high ? value : undefined;
}

function timestamp(value: unknown) {
	return typeof value === "number" && Number.isFinite(value) && value > 0 && value <= 8.64e12 ? value * 1000 : undefined;
}

function json(value: unknown): unknown {
	if (typeof value === "string") {
		try { return JSON.parse(value); } catch { /* The projection leaves malformed values unknown. */ }
	}
}

function text(value: unknown, limit: number) {
	if (typeof value !== "string" || value.length > limit * 2 || value.includes("\0")) return;
	if (value.length > limit) {
		let length = 0;
		for (const _ of value) if (++length > limit) return;
	}
	return value;
}

function visibleText(value: unknown, limit: number) {
	return text(value, limit)?.replace(/\r\n|(?![\n\t])[\p{Cc}\p{Cf}\p{Cs}\p{Zl}\p{Zp}]/gu, c => c === "\r\n" ? "\n" : "");
}

function take<T>(rows: T[], limit: number, mark: () => void) {
	if (rows.length > limit) {
		mark();
		rows.length = limit;
	}
	return rows;
}

function teamMembers(db: Database, session: string) {
	type Row = { id: string; native: string; session: string; role: string; parent: string | null; depth: number };
	const roots = session ? db.query<Row, [string]>(`SELECT id,native,session,role,parent,depth FROM ru_participants
		WHERE root COLLATE BINARY=?1 AND session COLLATE BINARY=?1 AND role='main' AND depth=0 AND parent IS NULL LIMIT 2`).all(session) : [];
	const members = new Map<string, ResearchMember>();
	const branches: string[][] = [];
	const main = roots.length === 1 && match(roots[0]!.id, ACTOR_ID);
	if (!main) return { members, main: undefined, team: { branches, capped: false } };
	members.set(main, { id: main, name: match(roots[0]!.native, NATIVE_NAME) ?? main, nativeSession: alias("native", session), role: "main", parent: null, depth: 0, outcomes: [] });
	const rows = db.query<Row, [string, string, number]>(`SELECT id,native,session,role,parent,depth FROM ru_participants
		WHERE root COLLATE BINARY=? AND session COLLATE BINARY<>? AND role IN ('research-collaborator','research-challenger')
		ORDER BY native LIMIT ?`).all(session, session, MEMBER_LIMIT + 1);
	let capped = false;
	take(rows, MEMBER_LIMIT, () => { capped = true; });
	rows.sort((a, b) => a.depth - b.depth || (a.id < b.id ? -1 : a.id > b.id ? 1 : 0));
	let maxDepth = 0;
	const parents = new Set<string>();
	for (const row of rows) {
		const id = match(row.id, ACTOR_ID), role = choice(row.role, ROLES), depth = integer(row.depth), parent = row.parent;
		if (!id || !role || depth === undefined || !parent || members.get(parent)?.depth !== depth - 1) continue;
		const peerSession = text(row.session, 80);
		members.set(id, { id, name: match(row.native, NATIVE_NAME) ?? id, nativeSession: peerSession ? alias("native", peerSession) : undefined, role, parent, depth, outcomes: [] });
		parents.add(parent);
		maxDepth = Math.max(maxDepth, depth);
	}
	for (const member of members.values()) {
		if (!member.parent || parents.has(member.id)) continue;
		const branch: string[] = [];
		for (let node: ResearchMember | undefined = member; node; node = node.parent ? members.get(node.parent) : undefined) branch.push(node.id);
		branches.push(branch.reverse());
	}
	return { members, main, team: { maxDepth, branches, capped } };
}

function dependency(value: unknown) {
	if (!Array.isArray(value)) return;
	const task = match(value[0], TASK_ID), require = choice(value[1], DEP_KINDS);
	if (task && require) return { task, require };
}

interface PinRow { id: string; version: number; current: number | null; item: string | null; source_version: number | null }
function evidencePin(row: PinRow): ResearchPin | undefined {
	const id = match(row.id, TASK_ID), version = integer(row.version, 1, 2 ** 31 - 1);
	if (!id || version === undefined) return;
	const item = match(row.item, TASK_ID), sourceVersion = integer(row.source_version, 1, 2 ** 31 - 1);
	return { id, version, current: row.current === 1 ? true : row.current === 0 ? false : undefined,
		shared: item && sourceVersion !== undefined ? { id: item, version: sourceVersion } : undefined };
}

// These are the only two fields selected out of a shared evidence pin.
const SHARED_COLUMNS = "json_extract(e.body,'$.shared[1]') AS item,json_extract(e.body,'$.shared[2]') AS source_version";

function taskBoard(db: Database, science: boolean, capped: () => void, focus: string | undefined) {
	const hasWork = db.query("SELECT 1 FROM pragma_table_info('ru_assignments') WHERE name='work_json'").get() !== null;
	const plan = db.query("SELECT 1 FROM pragma_table_list WHERE schema='main' AND type='table' AND name='ru_todo_revisions'").get();
	const rows = db.query<Record<string, unknown>, [string, number]>(`SELECT t.id,t.state,
		json_extract(t.spec,'$.title') AS title,json_extract(t.spec,'$.kind') AS kind,json_extract(t.spec,'$.parent') AS parent,
		(SELECT json_group_array(json_array(json_extract(d.value,'$.task'),json_extract(d.value,'$.require')))
		 FROM (SELECT value FROM json_each(t.spec,'$.deps') LIMIT 64) d) AS deps,
		${hasWork ? "CASE WHEN length(CAST(a.work_json AS BLOB))<=4096 OR (t.id=?1 AND length(CAST(a.work_json AS BLOB))<=196610) THEN a.work_json END" : "NULL"} AS work,
		${hasWork ? "length(CAST(a.work_json AS BLOB))>4096 AND t.id<>?1" : "0"} AS preview,
		${plan ? "r.revision,offer.assignee,CASE WHEN t.id=?1 AND length(CAST(r.body AS BLOB))<=425984 THEN json_extract(r.body,'$.spec') END" : "NULL AS revision,NULL AS assignee,NULL"} AS document,
		p.id AS owner,a.fence,f.id AS finisher
		FROM tasks t LEFT JOIN ru_assignments a ON a.task=t.id LEFT JOIN ru_participants p ON p.id=a.owner
		LEFT JOIN ru_participants f ON t.state='succeeded' AND a.result IS NOT NULL
		 AND a.fence=json_extract(t.result,'$.fence')+1 AND f.id=json_extract(t.result,'$.actor')
		${plan ? "LEFT JOIN ru_todo_revisions r ON r.task=t.id AND r.revision=(SELECT max(revision) FROM ru_todo_revisions WHERE task=t.id) LEFT JOIN ru_todo_assignees offer ON offer.task=t.id" : ""}
		ORDER BY t.rowid DESC LIMIT ?2`).all(focus ?? "", TASK_LIMIT + 1);
	const pins = db.query<PinRow, [string, number]>(`SELECT p.record AS id,p.version,e.current,${SHARED_COLUMNS}
		FROM ru_task_evidence p LEFT JOIN ru_evidence e ON e.record=p.record AND e.version=p.version
		WHERE p.task=? ORDER BY p.record LIMIT ?`);
	const reviews = db.query<{ kind: string; revision: number; at: number; protocol: number }, [string]>(`SELECT g.kind,
		json_extract(g.data,'$.revision') AS revision,json_extract(g.data,'$.at') AS at,
		${science ? "e.digest=json_extract(g.data,'$.science_protocol')" : "0"} AS protocol
		FROM gates g ${science ? "LEFT JOIN ru_experiments e ON e.task=g.task" : ""}
		WHERE g.task=? AND g.kind IN ('acceptance','decision','evidence','authorization') ORDER BY g.kind`);
	const tasks = new Map<string, ResearchTask>();
	for (const row of take(rows, TASK_LIMIT, capped)) {
		const id = match(row.id, TASK_ID);
		if (!id) continue;
		const deps = json(row.deps);
		const sections = object(json(row.document));
		const spec: ResearchTask["spec"] = {};
		for (const key of ["context", "goal", "constraints", "deliverables", "acceptance"] as const) {
			const value = text(sections?.[key], 4096);
			if (value !== undefined) spec[key] = value;
		}
		const task: ResearchTask = {
			id, title: visibleText(row.title, 80) ?? id, work: text(json(row.work), 16384) ?? null,
			workTruncated: row.preview === 1, revision: integer(row.revision) ?? (row.fence === null ? undefined : 1),
			assignee: match(row.assignee, ACTOR_ID), spec,
			kind: match(row.kind, TASK_KIND) ?? "unknown", state: choice(row.state, TASK_STATES) ?? "unknown",
			parent: match(row.parent, TASK_ID) ?? null, deps: Array.isArray(deps) ? deps.flatMap(dep => dependency(dep) ?? []) : [],
			owner: match(row.owner, ACTOR_ID) ?? null, fence: integer(row.fence, 0) ?? null,
			finisher: match(row.finisher, ACTOR_ID), reviews: [], evidence: [], history: [], historyCapped: false,
		};
		for (const review of reviews.all(id)) {
			const kind = choice(review.kind, REVIEW_KINDS);
			if (kind) task.reviews.push({ kind, revision: integer(review.revision), at: timestamp(review.at), protocol: review.protocol === 1 });
		}
		for (const row of take(pins.all(id, EVIDENCE_LIMIT + 1), EVIDENCE_LIMIT, capped)) {
			const pin = evidencePin(row);
			if (pin) task.evidence.push(pin);
		}
		tasks.set(id, task);
	}
	return tasks;
}

function mailboxReferences(db: Database, science: boolean) {
	const evidence = db.query<{ present: number }, [string, number]>("SELECT 1 AS present FROM ru_evidence WHERE record=? AND version=?");
	const experiment = science ? db.query<{ question: string; digest: string }, [string]>("SELECT question,digest FROM ru_experiments WHERE id=?") : undefined;
	const question = science ? db.query<{ present: number }, [string, string | null]>(`SELECT 1 AS present FROM ru_questions q WHERE id=?1
		AND (?2 IS NULL OR EXISTS(SELECT 1 FROM json_each(CASE WHEN json_valid(q.body) THEN q.body END,'$.hypotheses') h WHERE h.key=?2))`) : undefined;
	return (raw: unknown): ResearchMessageRefs | undefined => {
		const source = object(json(raw));
		if (!source || Object.keys(source).some(key => key !== "evidence" && key !== "science")) return;
		const result: ResearchMessageRefs = {};
		if (Object.hasOwn(source, "evidence")) {
			const input = source.evidence;
			if (!Array.isArray(input) || !input.length || input.length > 12) return;
			const refs: VersionRef[] = [];
			for (const value of input) {
				const ref = Array.isArray(value) && value.length === 2 ? refFromTuple(value) : undefined;
				if (!ref || refs.some(prior => prior.id === ref.id && prior.version === ref.version) || !evidence.get(ref.id, ref.version)) return;
				refs.push(ref);
			}
			result.evidence = refs;
		}
		if (Object.hasOwn(source, "science")) {
			const input = object(source.science);
			if (!input || !experiment || !question || Object.keys(input).some(key => !["question", "hypothesis", "experiment", "protocol"].includes(key))) return;
			const questionId = match(input.question, TASK_ID), hypothesis = match(input.hypothesis, TASK_ID);
			const experimentId = match(input.experiment, TASK_ID), protocol = match(input.protocol, DIGEST);
			if ((!questionId && !experimentId) || Boolean(experimentId) !== Boolean(protocol) ||
				(Object.hasOwn(input, "question") && !questionId) || (Object.hasOwn(input, "hypothesis") && !hypothesis) ||
				(Object.hasOwn(input, "experiment") && !experimentId) || (Object.hasOwn(input, "protocol") && !protocol)) return;
			let scope = questionId;
			if (experimentId) {
				const record = experiment.get(experimentId);
				if (!record || record.digest !== protocol || (questionId && record.question !== questionId)) return;
				scope = match(record.question, TASK_ID);
			}
			if (!scope || !question.get(scope, hypothesis ?? null)) return;
			result.science = { question: questionId, hypothesis, experiment: experimentId, protocol };
		}
		return result.evidence || result.science ? result : undefined;
	};
}

type Mailbox = Map<number, { sender: string; committedAt?: number; message: ResearchMessage }>;

function mailbox(db: Database, main: string, members: ReadonlyMap<string, ResearchMember>, teamIds: string, tables: ReadonlySet<string>, capped: () => void) {
	const result: Mailbox = new Map();
	const meta = tables.has("ru_message_meta"), refs = tables.has("ru_message_refs"), science = tables.has("ru_experiments");
	const sealed = science && Boolean(db.query("SELECT 1 FROM ru_experiments WHERE CASE WHEN json_valid(body) THEN json_type(body,'$.custodian')='object' ELSE 1 END LIMIT 1").get());
	const readRefs = refs && !sealed ? mailboxReferences(db, science) : undefined;
	const audience = `(m.sender=?2 OR EXISTS(SELECT 1 FROM ru_delivery d WHERE d.message=m.id AND d.recipient=?2)
		${meta ? "OR (o.visibility='operator' AND m.scope IN (SELECT id FROM team) AND m.sender IN (SELECT id FROM team) AND EXISTS(SELECT 1 FROM ru_delivery d WHERE d.message=m.id AND d.recipient=m.scope))" : ""})`;
	// For a sealed inventory the UI can prove uncited, taskless mail safe using envelope data alone.
	// Missing, malformed or longer ancestry leaves that proof unavailable.
	const disclosure = audience + (sealed ? ` AND m.task IS NULL AND NOT EXISTS (
		WITH RECURSIVE chain(id,reply_to,depth) AS (
			SELECT m.id,m.reply_to,0
			UNION ALL SELECT p.id,p.reply_to,c.depth+1 FROM chain c JOIN ru_messages p ON p.id=c.reply_to
			WHERE p.task IS NULL AND p.id BETWEEN 1 AND c.id-1 AND c.depth<${MESSAGE_LIMIT}
		)
		SELECT 1 FROM chain c WHERE
		${refs ? "EXISTS(SELECT 1 FROM ru_message_refs x WHERE x.message=c.id) OR" : ""}
		(c.reply_to IS NOT NULL AND (c.depth=${MESSAGE_LIMIT} OR NOT EXISTS (
			SELECT 1 FROM ru_messages p WHERE p.id=c.reply_to AND p.task IS NULL AND p.id BETWEEN 1 AND c.id-1
		)))
	)` : "");
	const referenceBody = refs && !sealed ? `CASE WHEN ${audience} AND length(CAST(r.refs AS BLOB))<=4096 THEN r.refs END` : "NULL";
	const rows = db.query<Record<string, unknown>, [string, string, number]>(`WITH team(id) AS (SELECT value FROM json_each(?1))
		SELECT m.id,m.sender,m.task,m.scope,m.priority,(m.reply_to IS NOT NULL) AS has_reply,
		 CASE WHEN EXISTS(SELECT 1 FROM ru_messages prior JOIN ru_participants s ON s.id=prior.sender
		  WHERE prior.id=m.reply_to AND prior.task IS m.task AND (prior.sender IN (SELECT id FROM team)
		  OR EXISTS(SELECT 1 FROM ru_delivery d JOIN team ON team.id=d.recipient WHERE d.message=prior.id))) THEN m.reply_to END AS visible_reply,
		 (m.sender=?2 OR EXISTS(SELECT 1 FROM ru_delivery d WHERE d.message=m.id AND d.recipient=?2)) AS main_route,
		 ${meta ? "o.topic" : "NULL"} AS topic,
		 ${meta ? "o.at" : "NULL"} AS committed_at,
		 CASE WHEN ${disclosure} AND length(CAST(m.body AS BLOB))<=8000 THEN m.body END AS body,
		 ${refs ? "r.message IS NOT NULL" : "0"} AS has_refs, ${referenceBody} AS refs
		FROM ru_messages m JOIN ru_participants p ON p.id=m.sender
		${meta ? "LEFT JOIN ru_message_meta o ON o.message=m.id" : ""} ${refs ? "LEFT JOIN ru_message_refs r ON r.message=m.id" : ""}
		WHERE m.id BETWEEN 1 AND 9007199254740991 AND length(m.sender)=24 AND m.sender NOT GLOB '*[^0-9a-f]*'
		AND (p.id IN (SELECT id FROM team) OR EXISTS(SELECT 1 FROM ru_delivery d JOIN team ON team.id=d.recipient WHERE d.message=m.id))
		ORDER BY m.id DESC LIMIT ?3`).all(teamIds, main, MESSAGE_LIMIT + 1);
	const recipients = db.query<{ id: string; ack: number | null; count: number }, [number, number]>(`SELECT p.id,d.ack,count(*) OVER () AS count
		FROM ru_delivery d JOIN ru_participants p ON p.id=d.recipient WHERE d.message=? ORDER BY d.recipient LIMIT ?`);
	for (const row of take(rows, MESSAGE_LIMIT, capped)) {
		const id = integer(row.id), actualSender = match(row.sender, ACTOR_ID);
		if (id === undefined || !actualSender) continue;
		const deliveryRows = take(recipients.all(id, RECIPIENT_LIMIT + 1), RECIPIENT_LIMIT, capped);
		const mainRoute = row.main_route === 1;
		const deliveries: ResearchDelivery[] = [];
		for (const recipient of deliveryRows) {
			const id = match(recipient.id, ACTOR_ID);
			if (id && (actualSender === main || members.has(id))) deliveries.push({ recipient: id, ackAt: timestamp(recipient.ack) });
		}
		const recipientCount = deliveryRows[0]?.count ?? 0;
		const route = choice(row.scope, ROUTES) ?? (recipientCount === 1 && deliveryRows[0]?.id === row.scope ? "direct" : "unknown");
		const replyTo = integer(row.visible_reply, 1, id - 1);
		const disclosedBody = text(row.body, 2000);
		const references = disclosedBody !== undefined && row.has_refs === 1 ? readRefs?.(row.refs) : undefined;
		const message: ResearchMessage = { id, sender: mainRoute || members.has(actualSender) ? actualSender : undefined,
			task: match(row.task, TASK_ID), route, topic: choice(row.topic, MAIL_TOPICS),
			priority: integer(row.priority, 0, 2), replyTo, replyArchived: row.has_reply === 1 && replyTo === undefined ? true : undefined,
			body: row.has_refs === 1 && !references ? undefined : disclosedBody, refs: references, deliveries, recipientCount };
		result.set(id, { sender: actualSender, committedAt: timestamp(row.committed_at), message });
	}
	for (const { message } of result.values()) {
		if (message.replyTo !== undefined && !result.has(message.replyTo)) message.replyArchived = true;
	}
	return result;
}

function harnessEpisodes(db: Database, tasks: ReadonlyMap<string, ResearchTask>, hasAcquisitions: boolean, capped: () => void) {
	const rows = db.query<Record<string, unknown>, [number]>(`SELECT id,family,cue,context,source,parent
		FROM ru_harness_episodes ORDER BY rowid DESC LIMIT ?`).all(DESIGN_LIMIT + 1);
	const arms = db.query<{ lane: string; task: string; component: string; matches: number }, [string]>(`SELECT a.lane,a.task,a.component,a.spec=t.digest AS matches
		FROM ru_harness_arms a JOIN tasks t ON t.id=a.task WHERE a.episode=? AND a.lane IN ('reference','invariant','domain','composition')`);
	const acquisitions = hasAcquisitions ? db.query<{ refs: string | null }, [string]>(`SELECT CASE WHEN length(CAST(refs AS BLOB))<=8192 THEN refs END AS refs
		FROM ru_harness_acquisitions WHERE episode=?`) : undefined;
	const result = new Map<string, ResearchHarnessEpisode>();
	for (const row of take(rows, DESIGN_LIMIT, capped)) {
		const id = match(row.id, TASK_ID), family = match(row.family, TASK_ID), cue = match(row.cue, TASK_ID);
		if (!id || !family || !cue) continue;
		const lanes = new Map<string, ResearchHarnessArm>();
		for (const a of arms.all(id)) {
			const lane = choice(a.lane, HARNESS_LANES), task = match(a.task, TASK_ID), component = match(a.component, TASK_ID);
			if (!lane || !task || !component) continue;
			const board = tasks.get(task);
			lanes.set(lane, { lane, task, component, state: a.matches === 1 ? board?.state ?? "unknown" : "invalid_evidence", reviews: board?.reviews ?? [] });
		}
		const registered = HARNESS_LANES.flatMap(lane => lanes.get(lane) ?? []);
		const reference = lanes.get("reference"), composition = lanes.get("composition");
		const frozen = json(acquisitions?.get(id)?.refs);
		const pins: VersionRef[] = [];
		if (Array.isArray(frozen)) for (const value of take(frozen, EVIDENCE_LIMIT, capped)) {
			const ref = refFromTuple(value);
			if (ref) pins.push(ref);
		}
		const selectedProbes: ResearchHarnessEpisode["selectedProbes"] = [];
		const deps = composition ? tasks.get(composition.task)?.deps : undefined;
		for (const lane of ["invariant", "domain"] as const) {
			const probe = lanes.get(lane);
			if (probe && deps?.some(dep => dep.task === probe.task && dep.require === "acceptance")) selectedProbes.push(lane);
		}
		const state = registered.some(a => ["failed", "launch_failed", "invalid_evidence", "timeout", "timed_out", "interrupted", "uncertain"].includes(a.state))
			? "execution_failed_or_invalidated"
			: registered.length < HARNESS_LANES.length || registered.some(a => a.state !== "succeeded") ? "awaiting_execution"
				: reference?.reviews.some(r => r.kind === "acceptance") && composition?.reviews.some(r => r.kind === "acceptance")
					&& selectedProbes.every(lane => lanes.get(lane)?.reviews.some(review => review.kind === "acceptance"))
					? "review_marks_recorded" : "awaiting_independent_acceptance";
		result.set(id, { id, family, cue, context: visibleText(row.context, 300), parent: match(row.parent, TASK_ID) ?? null,
			source: match(row.source, TASK_ID) ?? null, acquisitions: pins, arms: registered, selectedProbes, state });
	}
	return result;
}

function discovery(db: Database, tasks: ReadonlyMap<string, ResearchTask>, capped: () => void) {
	const rows = db.query<Record<string, unknown>, [number]>(`SELECT id,parent,json_extract(body,'$.question') AS prompt,
		json_extract(body,'$.scope') AS scope,json_extract(body,'$.family') AS family,json_extract(body,'$.alphaPpm') AS alpha
		FROM ru_questions ORDER BY rowid DESC LIMIT ?`).all(DESIGN_LIMIT + 1);
	const hypotheses = db.query<Record<string, unknown>, [string]>(`SELECT h.key AS id,json_extract(h.value,'$.mechanism') AS mechanism,
		json_extract(h.value,'$.conditions') AS conditions,json_extract(h.value,'$.falsifier') AS falsifier,json_extract(h.value,'$.risk') AS risk
		FROM ru_questions q,json_each(q.body,'$.hypotheses') h WHERE q.id=? LIMIT 13`);
	const questions: ResearchQuestion[] = [];
	for (const row of take(rows, DESIGN_LIMIT, capped)) {
		const id = match(row.id, TASK_ID);
		if (!id) continue;
		const entries: ResearchQuestion["hypotheses"] = [];
		for (const h of take(hypotheses.all(id), 12, capped)) {
			const id = match(h.id, TASK_ID);
			if (id) entries.push({ id, mechanism: visibleText(h.mechanism, 560), conditions: visibleText(h.conditions, 560),
				falsifier: visibleText(h.falsifier, 560), risk: choice(h.risk, ["ordinary", "high"] as const) });
		}
		questions.push({ id, parent: match(row.parent, TASK_ID) ?? null, family: match(row.family, TASK_ID),
			prompt: visibleText(row.prompt, 520), scope: visibleText(row.scope, 520), alphaPpm: integer(row.alpha, 0, 250_000), hypotheses: entries });
	}
	const experiments: ResearchExperiment[] = [];
	const tests = db.query<Record<string, unknown>, [number]>(`SELECT id,question,task,parent,alpha,
		CASE WHEN json_type(body,'$.custodian') IS NULL THEN json_extract(body,'$.mode') END AS mode,
		CASE WHEN json_type(body,'$.custodian') IS NULL THEN json_extract(body,'$.design') END AS design
		FROM ru_experiments ORDER BY rowid DESC LIMIT ?`).all(DESIGN_LIMIT + 1);
	for (const row of take(tests, DESIGN_LIMIT, capped)) {
		const id = match(row.id, TASK_ID), question = match(row.question, TASK_ID), task = match(row.task, TASK_ID);
		const alphaPpm = integer(row.alpha, 0, 250_000);
		if (!id || !question || !task || alphaPpm === undefined) continue;
		const board = tasks.get(task), state = board?.state ?? "unknown", reviews = board?.reviews ?? [];
		const passed = reviews.some(r => r.kind === "acceptance" && r.protocol), rejected = reviews.some(r => r.kind === "evidence" && r.protocol);
		const assessment = state !== "succeeded" ? "unknown" : passed && rejected ? "conflicting_reviews"
			: passed ? "acceptance_recorded" : rejected ? "rejection_recorded" : "awaiting_scientific_review";
		const design = refFromTuple(json(row.design));
		const mode = choice(row.mode, ["exploration", "investigation", "confirmation"] as const);
		experiments.push({ id, question, task, parent: match(row.parent, TASK_ID) ?? null, state, alphaPpm, reviews, assessment, design, ...(mode ? { mode } : {}) });
	}
	return { questions, experiments };
}

function waitClass(reason: string) {
	if (/^gpu\b/i.test(reason)) return "GPU";
	if (/^cpu\b/i.test(reason)) return "CPU";
	if (/ram|memory/i.test(reason)) return "RAM";
	if (/dependency|prerequisite|gate/i.test(reason)) return "dependency / gate";
	if (/approval/i.test(reason)) return "approval";
	if (/resource|budget|reservation/i.test(reason)) return "resource / reservation";
	return "other (see ledger)";
}

function eventKind(name: string): Observation["kind"] {
	if (name.startsWith("harness_")) return "harness";
	if (name.startsWith("knowledge_")) return "knowledge";
	if (/^(?:gate_|evidence_|science_|blind_)/.test(name) || name === "research_result_invalidated") return "science";
	if (name.startsWith("context_")) return "context";
	if (/^(?:mail_|message)/.test(name)) return "communication";
	if (name === "collaborator_joined") return "agent";
	return "task";
}

function refFromTuple(value: unknown): VersionRef | undefined {
	if (!Array.isArray(value)) return;
	const id = match(value[0], TASK_ID), version = integer(value[1], 1, 2 ** 31 - 1);
	if (id && version !== undefined) return { id, version };
}

function addRef(details: string[], related: string[], ref: VersionRef) {
	const link = `${ref.id}@${ref.version}`;
	details.push(`Evidence: ${link}`);
	related.push(link);
}

type EventRow = { seq: number; at: number; task: string | null; name: string; data: string | null };

// The general ledger window is independent of the mailbox window. Select exact audit rows for
// the retained messages and their disclosable recipients before bounding this read.
function mailboxEvents(db: Database, messages: Mailbox, teamIds: string, main: string, capped: () => void) {
	if (!messages.size) return [];
	const limit = messages.size * (RECIPIENT_LIMIT + 1);
	return take(db.query<EventRow, [string, string, string, number]>(`WITH team(id) AS (SELECT value FROM json_each(?1)),
		retained(id) AS (SELECT value FROM json_each(?2))
		SELECT seq,at,task,name,data FROM events e
		WHERE CASE WHEN name IN ('message_committed','messages_acknowledged') AND length(CAST(data AS BLOB))<=2048 AND json_valid(data)
		THEN CASE name WHEN 'message_committed' THEN json_extract(data,'$.message') IN (SELECT id FROM retained)
		ELSE task IS NULL AND json_type(data,'$.messages')='array' AND EXISTS (
			SELECT 1 FROM json_each(e.data,'$.messages') a JOIN retained r ON r.id=a.value
			JOIN ru_delivery d ON d.message=r.id AND d.recipient=json_extract(e.data,'$.actor')
			JOIN ru_messages m ON m.id=r.id
			WHERE a.type='integer' AND a.key<24 AND d.ack>0 AND (m.sender=?3 OR d.recipient IN (SELECT id FROM team))
		) END END ORDER BY seq DESC LIMIT ?4`).all(teamIds, JSON.stringify([...messages.keys()]), main, limit + 1), limit, capped);
}

function ledgerEvents(db: Database, project: boolean, capped: () => void) {
	const names = project ? PROJECT_NAMES : SCHEDULER_NAMES;
	return take(db.query<EventRow, [string, number]>(`SELECT seq,at,task,name,
		CASE WHEN name IN (SELECT value FROM json_each(?)) AND name NOT IN ('message_committed','messages_acknowledged')
		AND length(CAST(data AS BLOB))<=16384 THEN data END AS data
		FROM events ORDER BY seq DESC LIMIT ?`).all(names, EVENT_LIMIT + 1), EVENT_LIMIT, capped);
}

function originFor(member: ResearchMember | undefined, actor: string | undefined, scheduler: boolean):
	Pick<Observation, "actor" | "current" | "tree" | "origin" | "agent"> {
	return { actor, current: member?.role === "main" || undefined, tree: member ? true : undefined,
		origin: scheduler ? "native" : "unknown", agent: member ? member.role === "main" ? "main" : "subagent" : undefined };
}

function projectedEvent(row: EventRow, members: ReadonlyMap<string, ResearchMember>, messages: Mailbox, output: ResearchEvidence,
	harness: ReadonlyMap<string, ResearchHarnessEpisode>, linked?: (ref: VersionRef) => ResearchPin | undefined) {
	const at = timestamp(row.at), seq = integer(row.seq);
	const name = row.name;
	const scheduler = Object.hasOwn(SCHEDULER_EVENTS, name);
	if (at === undefined || seq === undefined || !scheduler && (output.scope !== "project" || !Object.hasOwn(PROJECT_EVENTS, name))) return;
	const data = object(json(row.data));
	const task = match(row.task, TASK_ID), actor = scheduler ? undefined : match(data?.actor, ACTOR_ID);
	const member = actor ? members.get(actor) : undefined;
	if (name === "collaborator_joined" && (!member || data?.parent !== member.parent || data?.depth !== member.depth || data?.role !== member.role)) return;
	const details = [`Ledger sequence ${seq}`], related: string[] = [];
	const gate = choice(data?.kind, REVIEW_KINDS);
	const native = scheduler && !/^(?:registered|approved|approval_withdrawn|gate_)/.test(name);
	const level = name === "harness_step_selected" || name === "science_step_selected" || name === "gate_attested" && gate === "decision"
		? "decision" : name === "research_step_deferred" ? "considered" : "executed";
	const event: Observation = { id: `t:${seq}`, at, kind: eventKind(name), source: "ledger", label: task ?? "Project scheduler",
		state: name, task, details, related, level, ...originFor(member, actor, native) };
	if (name === "message_committed") {
		const id = integer(data?.message), record = id === undefined ? undefined : messages.get(id);
		const message = record?.message;
		if (!record || !message) return;
		if (!actor || actor !== record.sender || (row.task ?? undefined) !== message.task || message.priority === undefined ||
			data?.priority !== message.priority || data?.recipient_count !== message.recipientCount ||
			(record.committedAt !== undefined && at !== record.committedAt) || message.committed) {
			output.events.push({ id: event.id, at, kind: "communication", source: "ledger", state: "mail_commitment_unmatched",
				label: "Unmatched mailbox commitment", link: `mail:${message.id}`, tree: true, details });
			return;
		}
		message.committed = { seq, at };
		event.label = "Project message committed";
		event.link = `mail:${message.id}`;
		const recipients = message.deliveries.map(receipt => receipt.recipient);
		Object.assign(event, originFor(message.sender ? member : undefined, message.sender, false), { tree: true, route: message.route, topic: message.topic, recipients });
		details.push(`Message: ${message.id}`, `Recorded recipients: ${message.recipientCount}`);
		if (message.body === undefined) details.push("Message body unavailable in this view.");
		if (message.body !== undefined) event.raw = [message.body];
		if (message.replyTo !== undefined) {
			related.push(`mail:${message.replyTo}`);
			details.push(`Reply to message: ${message.replyTo}`);
			const previous = messages.get(message.replyTo)?.message;
			if (member?.role === "main" && previous?.route === "direct" && previous.sender && previous.sender !== member.id && previous.deliveries.some(row => row.recipient === member.id)) {
				details.push(`Main Agent reply links to peer message ${previous.id}.`);
			}
		} else if (message.replyArchived) {
			details.push("Explicit reply target unavailable in this view.");
		}
		for (const receipt of message.deliveries) related.push(receipt.recipient);
		output.events.push(event, { id: `mail:${message.id}:delivery`, at, kind: "communication", source: "ledger", label: "Mailbox delivery recorded",
			route: message.route, topic: message.topic, recipients,
			state: "message_delivered", task, link: event.link, tree: true, origin: "native", level: "executed",
			related: [event.id, ...message.deliveries.map(receipt => receipt.recipient)],
			details: [`Ledger sequence ${seq}`, `Recorded recipients: ${message.recipientCount}`, "Durable mailbox only. Exposure unknown."] });
		return;
	}
	if (name === "messages_acknowledged") {
		if (row.task !== null || !actor || !Array.isArray(data?.messages)) return;
		for (const value of data.messages.slice(0, 24)) {
			const id = integer(value), message = id === undefined ? undefined : messages.get(id)?.message;
			const receipt = message?.deliveries.find(item => item.recipient === actor);
			if (!message || receipt?.ackAt === undefined || receipt.ackSequence !== undefined) continue;
			receipt.ackSequence = seq;
			related.push(`mail:${message.id}`);
			if (message.task) related.push(message.task);
		}
		if (!related.length) return;
		event.tree = true;
		event.label = "Mailbox acknowledgment recorded";
		event.link = related[0];
		event.recipients = [actor];
		details.push("Acknowledgment recorded. Reading unknown.");
		output.events.push(event);
		return;
	}
	if (name.startsWith("mail_") && !member) return;
	if (gate) details.push(`Gate: ${gate}`);
	const policy = choice(data?.policy, ["critical", "serial", "fifo"]);
	if (policy) details.push(`Policy: ${policy}`);
	if (typeof data?.reason === "string" && scheduler) details.push(`Wait / failure class: ${waitClass(data.reason)}`);
	for (const key of ["wait_s", "elapsed_s", "wall_s", "seconds"] as const) {
		const value = data?.[key];
		if (typeof value === "number" && Number.isFinite(value) && value >= 0) details.push(`${key}: ${value}s`);
	}
	const exit = integer(data?.exit_code, -2147483648, 4294967295);
	if (exit !== undefined) details.push(`Exit: ${exit}`);
	for (const key of ["fence", "revision", "from_revision", "depth", "version", "source_version", "worst_after_policy"] as const) {
		const value = integer(data?.[key], 0);
		if (value !== undefined) details.push(`${key}: ${value}`);
	}
	const action = choice(data?.action, ["retain", "append", "refetch", "offload", "handoff", "compact"]);
	const lane = choice(data?.lane, HARNESS_LANES), role = choice(data?.role, ROLES) ?? choice(data?.role, ["sol", "astra"]);
	const state = choice(data?.state, TASK_STATES) ?? (name === "blind_report_recorded" ? choice(data?.state, ["sealed", "incomplete"]) : undefined);
	if (action) details.push(`Action: ${action}`);
	if (lane) details.push(`Lane: ${lane}`);
	if (role) details.push(`Role: ${role}`);
	if (state) details.push(`Task state: ${state}`);
	for (const key of ["owner", "parent"] as const) {
		const linkedActor = match(data?.[key], ACTOR_ID);
		if (!linkedActor || key === "parent" && name !== "collaborator_joined") continue;
		details.push(`${key}: ${linkedActor}`);
		related.push(linkedActor);
	}
	for (const key of ["episode", "component", "question", "experiment", "test", "pair", "source", "parent"] as const) {
		const value = match(data?.[key], TASK_ID);
		if (!value || key === "parent" && name === "collaborator_joined") continue;
		details.push(`${key}: ${value}`);
		related.push(value);
	}
	const evidence = match(data?.evidence, TASK_ID), version = integer(data?.version, 1, 2 ** 31 - 1);
	if (evidence && version !== undefined) addRef(details, related, { id: evidence, version });
	if (Array.isArray(data?.evidence)) {
		for (const item of data.evidence.slice(0, EVIDENCE_LIMIT)) {
			const ref = refFromTuple(item);
			if (ref) addRef(details, related, ref);
		}
	}
	if (name === "knowledge_linked" && evidence && version !== undefined) {
		const pin = linked?.({ id: evidence, version });
		if (!pin?.shared || pin.shared.id !== data?.item || pin.shared.version !== data?.source_version) return;
		const item = `${pin.shared.id}@${pin.shared.version}`;
		details.push(`Shared knowledge: ${item}`);
		related.push(item);
	}
	if (name === "harness_transfer_staged") {
		const episode = match(data?.episode, TASK_ID), source = match(data?.source, TASK_ID);
		const round = episode ? harness.get(episode) : undefined;
		const knowledge = Array.isArray(data?.knowledge) ? refFromTuple([data.knowledge[1], data.knowledge[2]]) : undefined;
		if (round && source && !round.transfer && round.arms.some(arm => arm.lane === "composition" && arm.task === task)) {
			round.transfer = { source, event: event.id, knowledge };
		}
		if (knowledge) {
			const item = `${knowledge.id}@${knowledge.version}`;
			details.push(`Shared knowledge: ${item}`);
			related.push(item);
		}
	}
	if (name === "harness_step_selected") {
		const prior = object(data?.experience), episode = match(prior?.episode, TASK_ID);
		const rejected = match(prior?.rejected_task, TASK_ID), revision = integer(prior?.review_revision);
		if (episode && rejected && revision !== undefined) {
			details.push(`Prior development episode: ${episode}`, `Earlier rejected task: ${rejected}`, `Review revision: ${revision}`);
			related.push(episode, rejected);
		}
	}
	if (scheduler && typeof data?.native_job === "string" && data.native_job.length <= 160) event.link = alias("job", data.native_job);
	if (!task && name !== "supervisor_started" && name !== "supervisor_stopped" && !scheduler) event.label = "Project ledger";
	output.events.push(event);
}

export function researchEvidence(path: string, root: string, session: string, focus?: string): Source<ResearchEvidence> {
	if (!isAbsolute(root) || path !== join(root, ".ru-tasks", "state.sqlite")) return { state: "unavailable" };
	return withReadOnlyDb(path, db => {
		if (db.query<{ user_version: number }, []>("PRAGMA user_version").get()?.user_version !== 1) throw new Error("task schema");
		const names = [...BASE_TABLES, ...PROJECT_TABLES, "ru_message_meta", "ru_message_refs", "ru_questions", "ru_experiments", "ru_harness_episodes", "ru_harness_arms", "ru_harness_acquisitions"];
		const tables = new Set(db.query<{ name: string }, [string]>(`SELECT name FROM pragma_table_list WHERE schema='main' AND type='table'
			AND name IN (SELECT value FROM json_each(?))`).all(JSON.stringify(names)).map(row => row.name));
		if (BASE_TABLES.some(table => !tables.has(table))) throw new Error("task schema");
		const scope = ledgerScope(db, root);
		const output: ResearchEvidence = { scope, events: [], tasks: [], members: [], team: { branches: [], capped: false },
			messages: [], messagesCapped: false, harness: [], questions: [], experiments: [], knowledge: [], capped: false };
		let historyCapped = false;
		const rows = ledgerEvents(db, scope === "project", () => { output.capped = historyCapped = true; });
		if (scope === "scheduler") {
			const empty = new Map<never, never>();
			for (const row of rows) projectedEvent(row, empty, empty, output, empty);
			return output;
		}
		if (PROJECT_TABLES.some(table => !tables.has(table)) || tables.has("ru_questions") !== tables.has("ru_experiments") ||
			tables.has("ru_harness_episodes") !== tables.has("ru_harness_arms")) throw new Error("project schema");
		const markCapped = () => { output.capped = true; };
		const tasks = taskBoard(db, tables.has("ru_experiments"), markCapped, match(focus, TASK_ID));
		const { members, main, team } = teamMembers(db, text(session, 80) ?? "");
		const mailboxCapped = () => { output.capped = output.messagesCapped = true; };
		const teamIds = JSON.stringify([...members.keys()]);
		const messages: Mailbox = main ? mailbox(db, main, members, teamIds, tables, mailboxCapped) : new Map();
		const mailRows = main ? mailboxEvents(db, messages, teamIds, main, mailboxCapped) : [];
		const harness = tables.has("ru_harness_episodes")
			? harnessEpisodes(db, tasks, tables.has("ru_harness_acquisitions"), markCapped) : new Map<string, ResearchHarnessEpisode>();
		if (tables.has("ru_questions")) Object.assign(output, discovery(db, tasks, markCapped));
		output.team = team;
		if (team.capped) markCapped();
		const knowledge = new Map<string, ResearchKnowledge>();
		function notePin(pin: ResearchPin, task?: ResearchTask) {
			if (!pin.shared) return;
			const key = `${pin.id}@${pin.version}`;
			let entry = knowledge.get(key);
			if (!entry) {
				entry = { id: pin.id, version: pin.version, item: pin.shared.id, sourceVersion: pin.shared.version, current: pin.current, tasks: [] };
				knowledge.set(key, entry);
			}
			if (task) entry.tasks.push({ id: task.id, state: task.state });
		}
		for (const task of tasks.values()) for (const pin of task.evidence) notePin(pin, task);
		const link = db.query<PinRow, [string, number]>(`SELECT e.record AS id,e.version,e.current,${SHARED_COLUMNS}
			FROM ru_evidence e WHERE e.record=? AND e.version=?`);
		const project = (row: EventRow) => projectedEvent(row, members, messages, output, harness, ref => {
			const found = link.get(ref.id, ref.version), pin = found ? evidencePin(found) : undefined;
			if (pin) notePin(pin);
			return pin;
		});
		let nextMail = 0;
		for (const row of rows) {
			while (nextMail < mailRows.length && mailRows[nextMail]!.seq >= row.seq) project(mailRows[nextMail++]!);
			if (row.name !== "message_committed" && row.name !== "messages_acknowledged") project(row);
		}
		while (nextMail < mailRows.length) project(mailRows[nextMail++]!);
		for (const event of output.events) {
			if (!event.task || event.state === "message_committed" || event.state === "message_delivered") continue;
			const task = tasks.get(event.task);
			if (!task) continue;
			task.history.push(event);
			if (event.actor && event.state.startsWith("research_task_")) {
				members.get(event.actor)?.outcomes.push({ task: task.id, state: event.state });
			}
		}
		for (const task of tasks.values()) {
			task.historyCapped = historyCapped && !task.history.some(event => event.state === "registered");
			const owner = task.owner ? members.get(task.owner) : undefined;
			if (owner) owner.task = task.id;
			const finisher = task.finisher ? members.get(task.finisher) : undefined;
			if (finisher && !finisher.outcomes.some(outcome => outcome.task === task.id && outcome.state === "research_task_finish")) {
				finisher.outcomes.push({ task: task.id, state: "research_task_finish" });
			}
		}
		output.tasks = Array.from(tasks.values());
		output.members = Array.from(members.values());
		output.messages = Array.from(messages.values(), entry => entry.message);
		output.harness = Array.from(harness.values());
		output.knowledge = Array.from(knowledge.values());
		return output;
	});
}
