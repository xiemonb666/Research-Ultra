import { eventText, language, term } from "./control_center_i18n";
import { mailBodyDigest, type ResearchJournalEvent } from "./control_center_journal";
import type { Observation } from "./control_center_observation";
import type { PanelBrowser, PanelItem } from "./control_center_panels";
import type { ResearchEvidence, ResearchMessage } from "./control_center_research";
import type { Row, Section } from "./control_center_view";

const EXCERPT_LIMIT = 96;
const INDEX_LIMIT = 96;
const GRAPHEMES = new Intl.Segmenter(undefined, { granularity: "grapheme" });
const LOCAL_TIME = {
	en: new Intl.DateTimeFormat("en-GB", { dateStyle: "short", timeStyle: "medium" }),
	"zh-CN": new Intl.DateTimeFormat("zh-CN", { dateStyle: "short", timeStyle: "medium" }),
};
const MESSAGE_ID = /^#([1-9][0-9]{0,15})$/;
const ACTOR_ID = /^[a-f0-9]{24}$/;
const exactTime = (at: number) => new Date(at).toISOString();
const ordered = (a: Observation, b: Observation) => b.at - a.at || a.id.localeCompare(b.id);

function excerpt(body: string) {
	let clusters = 0;
	for (const { index } of GRAPHEMES.segment(body)) {
		if (clusters++ === EXCERPT_LIMIT) return body.slice(0, index) + "…";
	}
	return body;
}

interface InboxReturn { recipient: string; event: ResearchJournalEvent }
interface Diagnostic { event: Observation; inbox: boolean; unresolved: number }

type Receipt = NonNullable<ResearchJournalEvent["research"]>;
type JournalReceipt<T extends Receipt["operation"]> = ResearchJournalEvent & { research: Extract<Receipt, { operation: T }>; link: string };
type InboxItem = JournalReceipt<"inbox">["research"]["items"][number];

function inboxMatches(item: InboxItem, message: ResearchMessage) {
	return item.id === message.id && item.sender === message.sender && item.task === message.task &&
		(item.commit === undefined || item.commit === message.committed?.seq) &&
		(item.bodyDigest === undefined || message.body === undefined || item.bodyDigest === mailBodyDigest(message.body));
}

interface ResearchTrace {
	read: InboxReturn;
	packet?: { event: Observation; records: string[] };
	invocation: Observation;
	request: Observation;
	result: Observation;
	effect: { id: string; at: number; task?: string; reply?: number };
	message: number;
}

function lifecycle(research: ResearchEvidence | undefined, byId: ReadonlyMap<number, ResearchMessage>, events: readonly ResearchJournalEvent[]) {
	const sessionActors = new Map<string, string | undefined>();
	for (const { id, nativeSession } of research?.members ?? []) {
		if (nativeSession) sessionActors.set(nativeSession, sessionActors.has(nativeSession) ? undefined : id);
	}
	const actorFor = (event: Observation) => {
		const actor = event.actorSession ? sessionActors.get(event.actorSession) : undefined;
		return actor && !(event.actor && ACTOR_ID.test(event.actor) && event.actor !== actor) ? actor : undefined;
	};
	const ledger = new Set<string>();
	for (const message of byId.values()) {
		if (message.committed) {
			ledger.add(`t:${message.committed.seq}`);
			ledger.add(`mail:${message.id}:delivery`);
		}
		for (const delivery of message.deliveries) if (delivery.ackSequence !== undefined) ledger.add(`t:${delivery.ackSequence}`);
	}
	const returns = new Map<number, InboxReturn[]>();
	const wakes = new Map<number, Observation[]>();
	const diagnostics: Diagnostic[] = [];
	const seen = new Set<string>();
	for (const event of events) {
		if (event.kind !== "communication" || !Number.isFinite(event.at) || Math.abs(event.at) > 8.64e15 || seen.has(event.id)) continue;
		seen.add(event.id);
		if (event.source === "ledger" && ledger.has(event.id)) continue;
		const journal = event.source === "journal" && event.tree !== false && event.level === "executed" && (event.origin === "agent" || event.origin === "user");
		const inbox = journal && event.label === "RU project · inbox" && event.state === "read";
		const wake = journal && event.label === "RU project · send" && event.state === "sent" ? event.wake : undefined;
		if (!inbox && !wake) { diagnostics.push({ event, inbox, unresolved: 0 }); continue; }
		const actor = actorFor(event);
		const receipt = event.research;
		const ids = new Set<number>();
		for (const ref of event.related ?? []) {
			const match = MESSAGE_ID.exec(ref);
			const id = match && match[0] === ref ? Number(match[1]) : 0;
			if (id && Number.isSafeInteger(id)) ids.add(id);
		}
		let unresolved = ids.size;
		if (actor) for (const id of ids) {
			const message = byId.get(id);
			if (!message || message.committed && event.at < message.committed.at) continue;
			if (inbox) {
				if (!message.deliveries.some(delivery => delivery.recipient === actor) || receipt?.operation !== "inbox" ||
					!receipt.items.some(item => inboxMatches(item, message))) continue;
				const list = returns.get(id), returned = { recipient: actor, event };
				if (list) list.push(returned); else returns.set(id, [returned]);
			} else {
				if (ids.size !== 1 || message.sender !== actor) continue;
				if (wake !== "durable_only" && (message.route !== "direct" || message.priority !== 2 || message.recipientCount !== 1 || message.deliveries.length !== 1)) continue;
				const list = wakes.get(id);
				if (list) list.push(event); else wakes.set(id, [event]);
			}
			unresolved--;
		}
		if (!ids.size || unresolved) diagnostics.push({ event, inbox, unresolved });
	}
	for (const list of returns.values()) list.sort((a, b) => ordered(a.event, b.event));
	for (const list of wakes.values()) list.sort(ordered);
	diagnostics.sort((a, b) => ordered(a.event, b.event));
	return { returns, wakes, diagnostics, actorFor };
}

function researchTraces(research: ResearchEvidence | undefined, byId: ReadonlyMap<number, ResearchMessage>, events: readonly ResearchJournalEvent[],
	returns: ReadonlyMap<number, InboxReturn[]>, actorFor: (event: Observation) => string | undefined) {
	const traces = new Map<number, ResearchTrace[]>();
	if (research?.scope !== "project" || !returns.size) return traces;
	const effects = new Map<string, ResearchTrace | undefined>();
	const byEvent = new Map<string, ResearchJournalEvent | undefined>();
	const inputs = new Map<string, JournalReceipt<"inbox" | "packet">[]>();
	const actions: JournalReceipt<"send" | "define">[] = [];
	for (const event of events) {
		if (event.source !== "journal" || event.origin !== "agent" || event.tree === false || !event.session || !actorFor(event)) continue;
		byEvent.set(event.id, byEvent.has(event.id) ? undefined : event);
		if (!event.research || !event.link) continue;
		if (event.research.operation === "send" || event.research.operation === "define") {
			actions.push(event as JournalReceipt<"send" | "define">);
		} else {
			const list = inputs.get(event.link), input = event as JournalReceipt<"inbox" | "packet">;
			if (list) list.push(input); else inputs.set(event.link, [input]);
		}
	}
	if (!actions.length) return traces;
	const tasks = new Map(research.tasks.map(task => [task.id, task]));
	for (const result of actions) {
		const action = result.research, recipient = actorFor(result);
		if (!recipient || !action.previous || byEvent.get(result.id) !== result || result.level !== "executed") continue;
		const sameSession = (event: Observation) => event.session === result.session && event.actorSession === result.actorSession &&
			event.current === result.current && actorFor(event) === recipient;
		const call = (receipt: JournalReceipt<Receipt["operation"]>) => {
			const invocation = byEvent.get(receipt.research.invocation), request = byEvent.get(receipt.link);
			if (!invocation || !request || invocation.level !== "invoked" || invocation.related?.[0] !== request.id ||
				invocation.link !== receipt.related?.[0] || invocation.label !== receipt.label || invocation.kind !== receipt.kind ||
				request.kind !== "model" || request.state !== "toolUse" || request.at !== invocation.at || receipt.at < invocation.at ||
				!sameSession(invocation) || !sameSession(request)) return;
			return { invocation, request };
		};
		const decision = call(result);
		if (!decision) continue;
		const { invocation, request } = decision;
		const reads: { read: JournalReceipt<"inbox">; packet?: JournalReceipt<"packet"> }[] = [];
		const prior = (requestId: string | undefined, before: number) => (requestId ? inputs.get(requestId) ?? [] : [])
			.filter(event => byEvent.get(event.id) === event && sameSession(event) && event.at <= before);
		for (const input of prior(action.previous, invocation.at)) {
			if (input.research.operation === "inbox" && input.research.mode !== "summary" && call(input)) {
				reads.push({ read: input as JournalReceipt<"inbox"> });
			}
			if (input.research.operation !== "packet" || input.level !== "integrity") continue;
			const packetCall = call(input);
			if (!packetCall) continue;
			for (const read of prior(input.research.previous, packetCall.invocation.at)) {
				if (read.research.operation === "inbox" && call(read)) {
					reads.push({ read: read as JournalReceipt<"inbox">, packet: input as JournalReceipt<"packet"> });
				}
			}
		}
		if (!reads.length) continue;

		const show = (matches: (item: InboxItem) => boolean, effect: ResearchTrace["effect"]) => {
			// The ledger clock has finer resolution than journal timestamps, so compare at journal precision.
			if (Math.floor(effect.at) < invocation.at || Math.floor(effect.at) > result.at) return;
			const candidates = reads.flatMap(input => input.read.research.items.filter(matches).map(item => ({ ...input, item })));
			if (candidates.length !== 1) return;
			const { item, read, packet } = candidates[0]!;
			const message = byId.get(item.id);
			if (!message || message.body === undefined || !message.committed || message.committed.at > effect.at ||
				!returns.get(item.id)?.some(row => row.recipient === recipient && row.event === read)) return;
			const citations = message.refs?.evidence?.map(ref => `${ref.id}@${ref.version}`);
			if (packet && (!citations?.length || !citations.every(ref => packet.research.records.includes(ref)) ||
				(packet.research.task !== undefined && packet.research.task !== message.task))) return;
			const trace: ResearchTrace = { message: message.id, read: { recipient, event: read }, invocation, request, result, effect,
				packet: packet && citations ? { event: packet, records: citations } : undefined };
			effects.set(effect.id, effects.has(effect.id) ? undefined : trace);
		};
		if (action.operation === "send") {
			const reply = byId.get(action.message), original = byId.get(action.replyTo);
			if (!reply?.committed || !original?.committed || reply.body === undefined || reply.sender !== recipient ||
				reply.task !== action.task || original.task !== action.task || reply.replyTo !== original.id || reply.committed.seq <= original.committed.seq ||
				mailBodyDigest(reply.body) !== action.bodyDigest ||
				reply.recipientCount !== action.recipients.length || reply.deliveries.length !== action.recipients.length ||
				!reply.deliveries.every(delivery => action.recipients.includes(delivery.recipient) &&
					(delivery.recipient === original.sender || original.deliveries.some(prior => prior.recipient === delivery.recipient)))) continue;
			show(item => item.id === original.id, { id: `t:${reply.committed.seq}`, at: reply.committed.at, reply: reply.id });
		} else {
			for (const { task, parent } of action.children) {
				const child = tasks.get(task);
				if (child?.parent !== parent || child.kind !== "research-agent" || child.state === "unknown" || !tasks.has(parent)) continue;
				const definitions = child.history.filter(event => event.source === "ledger" && event.kind === "task" && event.state === "research_task_defined");
				const defined = definitions.length === 1 ? definitions[0] : undefined;
				if (defined?.actor !== recipient || defined.task !== task) continue;
				show(item => item.task === parent, { id: defined.id, at: defined.at, task });
			}
		}
	}
	for (const trace of effects.values()) {
		if (!trace) continue;
		const list = traces.get(trace.message);
		if (list) list.push(trace); else traces.set(trace.message, [trace]);
	}
	for (const list of traces.values()) list.sort((a, b) => ordered(a.result, b.result));
	return traces;
}

interface Group { key: string; route: ResearchMessage["route"]; participants: string[]; task?: string; partial?: boolean; rows: PanelItem[] }
function participantGroup(message: ResearchMessage): Omit<Group, "rows"> | undefined {
	const { sender, deliveries, route, task, recipientCount } = message;
	if (route === "unknown") return;
	const participants = deliveries.map(delivery => delivery.recipient);
	if (sender) participants.push(sender);
	participants.sort();
	const partial = !sender || deliveries.length !== recipientCount;
	if (route === "direct") {
		if (partial || participants.length !== 2 || participants[0] === participants[1]) return;
		return { key: `pair:${participants.join(":")}`, route, participants };
	}
	if (!task || !recipientCount || sender && deliveries.some(delivery => delivery.recipient === sender)) return;
	// An incomplete disclosure does not establish that two broadcasts reached the same audience.
	return { key: partial ? `partial:${message.id}` : `audience:${route}:${task}:${participants.join(":")}`, route, task, participants, partial };
}

interface GraphMessage { id: number; item: PanelItem; replyTo?: number; ack?: boolean; inbox?: boolean }
interface Edge { sender: string; recipient: string; messages: GraphMessage[]; task?: string }

function compactNodeName(value: string) {
	const name = value.replace(/[\p{Cc}\p{Zl}\p{Zp}]/gu, " ").trim();
	if (Bun.stringWidth(name) <= 16) return name;
	let cells = 0;
	for (const { segment, index } of GRAPHEMES.segment(name)) {
		cells += Bun.stringWidth(segment);
		if (cells > 15) return name.slice(0, index) + "…";
	}
	return name;
}

/** Only disclosed delivery endpoints enter the graph. Each leaf opens the original message detail. */
export class MailboxGraph {
	private readonly edges = new Map<string, Edge>();
	private deliveries = 0;

	add(sender: string | undefined, recipient: string, message: GraphMessage) {
		if (!sender || sender === recipient) return;
		const key = `${sender}:${recipient}`, edge = this.edges.get(key);
		if (edge) {
			edge.messages.push(message);
			if (edge.task !== message.item.task) edge.task = undefined;
		} else this.edges.set(key, { sender, recipient, messages: [message], task: message.item.task });
		this.deliveries++;
	}

	append(rows: PanelItem[], scope: "project" | "network", names: (id: string, exact?: boolean) => string,
		canOpenAgent?: (id: string) => boolean): Row[] {
		if (!this.edges.size) return [];
		const zh = language() === "zh-CN", say = (en: string, cn: string) => zh ? cn : en;
		const project = scope === "project", root = project ? "communication:edges" : "network:edges";
		const unit = project ? say("recorded deliveries", "次已记录投递") : say("addressed messages", "条定向消息");
		const ordered = [...this.edges].sort(([a, x], [b, y]) => y.messages.length - x.messages.length || a.localeCompare(b));
		const listed = Math.min(ordered.length, INDEX_LIMIT), preview = Math.min(listed, 3);
		const coverage = `${ordered.length} ${say("directed edges", "条有向关系")}${listed < ordered.length ? ` · ${say("showing", "显示")} ${listed}` : ""}`;
		const total = project ? `${this.deliveries} ${say("identified mailbox deliveries", "次身份明确的邮箱投递")}`
			: `${say("Message–recipient pairs", "消息与收件人对")} ${this.deliveries}`;
		rows.push({ id: root, label: say("Communication relationships", "通信关系"), subtitle: `${coverage} · ${total}` });
		const title = project ? say("Project mailbox graph", "项目邮箱图") : say("Addressed Network mail", "获准可见的网络邮件");
		const graph: Row[] = [{ text: `${title} · ${preview}/${ordered.length} ${say("ties", "条关系")} · ${unit}`, tone: "dim" }];
		const nodes = new Map<string, string>();
		const node = (actor: string) => {
			let label = nodes.get(actor);
			if (label === undefined) {
				label = `[${nodes.size + 1} ${compactNodeName(names(actor))}]`;
				nodes.set(actor, label);
			}
			return label;
		};
		for (let i = 0; i < listed; i++) {
			const [key, edge] = ordered[i]!, parent = `edge:${key}`, count = edge.messages.length;
			const from = node(edge.sender), to = node(edge.recipient);
			if (i < preview) graph.push({ text: `${from} ─${count}→ ${to}`, raw: true });
			const subtitle = !project && count === 1 ? say("1 addressed message", "1 条定向消息") : `${count} ${unit}`;
			const evidence: Row[] = [{ text: `${names(edge.sender, true)} → ${names(edge.recipient, true)}` }, { text: subtitle }];
			rows.push({ id: parent, parent: root, label: `${from} → ${to}`, subtitle, task: edge.task,
				search: `${key} ${names(edge.sender)} ${names(edge.recipient)}`, wrapLabel: true,
				agent: canOpenAgent?.(edge.recipient) ? edge.recipient : undefined,
				detail: [{ title: say("Directional mailbox deliveries", "有向邮箱投递"), rows: evidence }] });
			let acked = 0, returned = 0, replies = 0;
			for (const message of edge.messages) {
				const { item, id, replyTo } = message, facts: string[] = [];
				if (message.ack) { acked++; facts.push(say("Mailbox ack", "邮箱确认")); }
				if (message.inbox) { returned++; facts.push(say("Inbox result", "收件箱返回")); }
				if (replyTo !== undefined) { replies++; facts.push(`${say("Reply to", "回复")} #${replyTo}`); }
				rows.push({ id: `${parent}:message:${id}`, parent, label: `#${id}`, subtitle: facts.join(" · ") || undefined,
					detail: item.detail, task: item.task, timeline: item.timeline, replyTo: item.replyTo, agent: item.agent });
			}
			if (project) evidence.push({ text: `${say("Deliveries with mailbox ack", "有邮箱确认的投递")} ${acked}/${count}` },
				{ text: `${say("Deliveries with matched inbox result", "有匹配收件箱返回的投递")} ${returned}/${count}` });
			evidence.push({ text: `${say("Messages carrying an explicit reply ID", "带明确回复编号的消息")} ${replies}/${count}` },
				{ text: edge.messages.map(message => `#${message.id}`).join(", ") },
				{ text: say("Human reading and causal influence are unknown.", "是否有人阅读以及因果影响均未知。"), tone: "dim" });
		}
		return graph;
	}
}

export function conversationBrowser(research: ResearchEvidence | undefined, events: readonly Observation[]): PanelBrowser {
	const locale = language();
	const say = (english: string, chinese: string) => locale === "zh-CN" ? chinese : english;
	const messages = research?.messages ?? [];
	const members = new Map(research?.members.map(member => [member.id, member]));
	const names = (id?: string, exact = false) => {
		const native = id ? members.get(id)?.name : undefined;
		const name = native && native !== id ? native : say("Unknown actor", "未知参与者");
		return exact && id ? `${name} (${id})` : name;
	};
	const localTime = (at: number | undefined) => at === undefined ? say("Time unknown", "时间未知") : LOCAL_TIME[locale].format(at);
	const byId = new Map(messages.map(message => [message.id, message]));
	const { returns, wakes, diagnostics, actorFor } = lifecycle(research, byId, events);
	const traces = researchTraces(research, byId, events, returns, actorFor);
	const replied = new Set(messages.flatMap(message => message.replyTo === undefined ? [] : [message.replyTo]));
	const groups = new Map<string, Group>();
	const unknownMessages: PanelItem[] = [];
	const pending: PanelItem[] = [];
	const openReplies: PanelItem[] = [];
	const graph = new MailboxGraph();
	let pendingCount = 0;
	const recipientTitle = say("Recipient", "收件人");
	const commitment = say("Ledger commitment", "账本提交");
	const delivered = say("Mailbox delivery recorded", "已记录邮箱投递");
	const acknowledged = say("Mailbox acknowledgment recorded", "已记录邮箱确认");
	const inboxReturned = say("Inbox page returned", "收件箱工具已返回");
	const readLabel = (event: ResearchJournalEvent) => event.research?.operation === "inbox" && event.research.mode === "exact"
		? say("Exact inbox message returned", "收件箱已按编号返回原文") : event.research?.operation === "inbox" && event.research.mode === "summary"
			? say("Inbox summary returned", "收件箱已返回摘要") : inboxReturned;
	const bodyUnavailable = say("Body unavailable in this view", "正文在当前视图不可见");
	const taskTitle = say("Task", "任务");
	const topicTitle = say("Topic", "主题");
	const replyTo = say("Reply to", "回复");
	const diagnosticsKey = "communication:diagnostics";
	const pendingKey = "communication:unacknowledged";
	const replyKey = "communication:no-observed-reply";

	for (const message of messages) {
		const { id, sender, deliveries, recipientCount, task, topic, priority, committed, body } = message;
		const topicLabel = topic ? term(topic).replaceAll("_", " ") : "—";
		const key = `message:${id}`;
		const recordedReturns = returns.get(id) ?? [];
		const returnRecipients = new Set(recordedReturns.map(row => row.recipient));
		const undisclosed = Math.max(0, recipientCount - deliveries.length);
		const recipients = deliveries.slice(0, 3).map(delivery => names(delivery.recipient));
		if (deliveries.length > 3) recipients.push(`+${deliveries.length - 3}`);
		if (undisclosed) recipients.push(`${undisclosed} × ${names()}`);
		const senderName = names(sender);
		const direction = `${senderName} → ${recipients.length ? recipients.join(", ") : names()}`;
		const ackCount = deliveries.reduce((n, delivery) => n + Number(delivery.ackAt !== undefined), 0);
		const status = [
			committed ? say("Committed", "已提交") : say("Commitment unavailable", "提交记录不可用"),
			`${recipientCount} ${say("deliveries", "次投递")}`,
			...(returnRecipients.size ? [`${say("Inbox recipients", "收件箱已返回的收件人")} ${returnRecipients.size}/${deliveries.length}`] : []),
			`${say("Ack", "确认")} ${ackCount}/${deliveries.length}`,
		].join(" · ");
		const context: Row[] = [
			{ text: `${say("Route", "路径")} · ${term(message.route)} · #${id}` },
			{ text: `${say("Sender", "发件人")} · ${names(sender, true)}` },
			{ text: `${taskTitle} · ${task ?? "—"}   ${topicTitle} · ${topicLabel}   ${say("Priority", "优先级")} · ${priority ?? "—"}` },
		];
		if (message.replyTo !== undefined) context.push({ text: `${replyTo} #${message.replyTo}${message.replyArchived ? say(" · outside retained messages", " · 不在已保留消息中") : ""}` });
		else if (message.replyArchived) context.push({ text: say("Explicit reply target unavailable in this view", "明确回复的目标在当前视图不可见"), tone: "dim" });
		const rows: Row[] = [{ text: committed ? `${commitment} · ${exactTime(committed.at)} · t:${committed.seq}` : `${commitment} · ${say("unavailable", "不可用")}` }];
		let anchor = committed ? `t:${committed.seq}` : undefined;
		for (const { recipient, ackAt, ackSequence } of deliveries) {
			const name = names(recipient, true);
			rows.push({ text: `${delivered} · ${name}${committed ? ` · t:${committed.seq}` : ""}` });
			if (ackAt === undefined) continue;
			rows.push({ text: `${acknowledged} · ${name} · ${exactTime(ackAt)}${ackSequence === undefined ? "" : ` · t:${ackSequence}`}` });
			if (!anchor && ackSequence !== undefined) anchor = `t:${ackSequence}`;
		}
		if (undisclosed) rows.push({ text: `${delivered} · ${undisclosed} × ${names()}`, tone: "dim" });
		for (const event of wakes.get(id) ?? []) {
			const accepted = event.wake === "accepted" || event.wake === "injected" || event.wake === "woken";
			const label = accepted ? say("Native mailbox pointer accepted", "原生邮箱指针已接收") : say("Native mailbox pointer outcome", "原生邮箱指针结果");
			rows.push({ text: `${label}${event.wake === "accepted" ? "" : ` · ${event.wake}`} · ${exactTime(event.at)} · ${event.id}` });
			anchor ??= event.id;
		}
		for (const { recipient, event } of recordedReturns) {
			rows.push({ text: `${readLabel(event)} · ${names(recipient, true)} · ${exactTime(event.at)} · ${event.id}` });
			anchor ??= event.id;
		}
		rows.push({ text: say("Human reading is unknown.", "是否有人阅读尚不明确。"), tone: "dim" });
		const detail: Section[] = [
			{ title: `${say("Project message", "项目消息")} #${id}`, rows: context },
			{ title: say("Original body", "原始正文"), rows: body === undefined ? [{ text: bodyUnavailable, tone: "dim" }] : [{ text: body, raw: true }] },
			{ title: say("Message lifecycle", "消息记录"), rows },
		];
		if (message.refs) {
			const citations: Row[] = [];
			for (const { id, version } of message.refs.evidence ?? []) citations.push({ text: `${say("Evidence", "证据")} · ${id}@${version}` });
			const science = message.refs.science;
			if (science?.question) citations.push({ text: `${say("Question", "科学问题")} · ${science.question}` });
			if (science?.hypothesis) citations.push({ text: `${say("Hypothesis", "假设")} · ${science.hypothesis}` });
			if (science?.experiment) citations.push({ text: `${say("Experiment", "实验")} · ${science.experiment}` });
			if (science?.protocol) citations.push({ text: `${say("Protocol digest", "协议摘要")} · ${science.protocol}` });
			detail.push({ title: say("Exact citations", "确切引用"), rows: citations });
		}
		const recordedTraces = traces.get(id);
		if (recordedTraces?.length) {
			const traceRows: Row[] = [{ text: say("Recorded sequence · causal contribution unverified", "已记录顺序 · 因果贡献未经验证"), tone: "dim" }];
			for (const { read, packet, invocation, request, result, effect } of recordedTraces) {
				traceRows.push({ text: `${names(read.recipient)} · ${readLabel(read.event)} · ${read.event.id}` });
				traceRows.push({ text: packet
					? `${say("Evidence packet", "证据包")} · ${packet.records.join(", ")} · ${packet.event.id}`
					: `${say("Inline original", "消息原文")} · #${id}` });
				traceRows.push({ text: `${say("Decision call", "决策调用")} · ${eventText(invocation.label)} · ${invocation.id}` });
				traceRows.push({ text: `${say("Request usage", "请求用量")} · ${eventText(request.label)} · ${request.id}` });
				for (const text of request.details) traceRows.push({ text: eventText(text) });
				traceRows.push({ text: `${effect.reply === undefined ? `${say("Child task", "子任务")} ${effect.task}` : `${replyTo} #${id} · #${effect.reply}`} · ${effect.id} · ${result.id}` });
			}
			detail.push({ title: say("Research trace", "科研记录"), rows: traceRows });
			anchor = recordedTraces[0]!.request.id;
		}
		const item: PanelItem = { id: key, label: `${direction} · ${localTime(committed?.at)} · #${id}`,
			subtitle: `${taskTitle} ${task ?? "—"} · ${topicTitle} ${topicLabel} · ${status}\n${body === undefined ? bodyUnavailable : excerpt(body)}`,
			search: [sender, ...deliveries.map(delivery => delivery.recipient), topic, message.route, message.replyTo !== undefined ? `#${message.replyTo}` : undefined].join(" "),
			wrapLabel: true, detail, task, agent: sender && members.has(sender) ? sender : undefined, timeline: anchor ? `id:${anchor}` : undefined };
		const group = participantGroup(message);
		if (group) {
			item.parent = group.key;
			const existing = groups.get(group.key);
			if (existing) existing.rows.push(item); else groups.set(group.key, { ...group, rows: [item] });
		} else {
			unknownMessages.push({ ...item, parent: diagnosticsKey });
		}
		if (!replied.has(id) && openReplies.length < INDEX_LIMIT) openReplies.push({ ...item, id: `reply:${id}`, parent: replyKey });
		for (const delivery of deliveries) {
			const { recipient, ackAt } = delivery;
			if (ackAt === undefined) {
				pendingCount++;
				if (pending.length < INDEX_LIMIT) pending.push({ ...item, id: `pending:${item.id}:${recipient}`, parent: pendingKey,
					label: `${recipientTitle} · ${names(recipient)} · ${item.label}`, agent: members.has(recipient) ? recipient : undefined });
			}
			graph.add(sender, recipient, { id, item, ack: ackAt !== undefined, inbox: returnRecipients.has(recipient), replyTo: message.replyTo });
		}
	}

	const rows: PanelItem[] = [];
	for (const group of groups.values()) {
		const { key, route, participants, task, partial } = group;
		const count = `${group.rows.length} ${say("messages", "条消息")}`;
		const displayed = participants.slice(0, 4).map(actor => names(actor));
		if (participants.length > 4) displayed.push(`+${participants.length - 4}`);
		const label = route === "direct" ? displayed.join(" ↔ ") : `${term(route)} · ${task}`;
		const subtitle = route === "direct" ? count : `${count} · ${displayed.join(", ")}${partial ? say(" · partial audience", " · 部分受众可见") : ""}`;
		rows.push({ id: key, label, subtitle, task, initialOpen: rows.length === 0, search: participants.join(" "), wrapLabel: true,
			detail: [{ title: say("Conversation participants", "会话参与者"), rows: participants.map(actor => ({ text: names(actor, true) })) }] }, ...group.rows);
	}

	const indexCount = (total: number, shown: number, unit: string) => `${total} ${unit}${shown < total ? ` · ${say("showing", "显示")} ${shown}` : ""}`;
	const diagram = graph.append(rows, "project", names, actor => members.has(actor));
	if (pendingCount) rows.push({ id: pendingKey, label: say("No recorded acknowledgment", "未记录确认"),
		subtitle: indexCount(pendingCount, pending.length, say("identified mailbox deliveries", "次身份明确的邮箱投递")) }, ...pending);
	if (openReplies.length) rows.push({ id: replyKey, label: say("No observed reply", "未观察到明确回复"),
		subtitle: `${openReplies.length} ${say("messages · explicit reply IDs within this view", "条消息 · 当前视图内的明确回复编号")}` }, ...openReplies);
	if (unknownMessages.length || diagnostics.length) {
		const shown = diagnostics.slice(0, INDEX_LIMIT);
		rows.push({ id: diagnosticsKey, label: say("Communication diagnostics", "通信诊断"),
			subtitle: `${indexCount(diagnostics.length, shown.length, say("unmatched observations", "条未匹配记录"))} · ${unknownMessages.length} ${say("unresolved routes", "条路径未确定的消息")}` }, ...unknownMessages);
		for (const { event, inbox, unresolved } of shown) rows.push({ id: `observation:${event.id}`, parent: diagnosticsKey,
			label: inbox ? `${inboxReturned} · ${say("unmatched", "未匹配")}` : event.state === "mail_commitment_unmatched"
				? say("Unmatched mailbox commitment", "未匹配的邮箱提交") : event.state === "read" || event.state === "message_read"
					? say("Unmatched communication", "未匹配通信") : eventText(event.state),
			subtitle: `${term(event.source)} · ${localTime(event.at)}`, timeline: `id:${event.id}`, tone: "dim",
			detail: [{ title: say("Unmatched observation", "未匹配记录"), rows: [
				{ text: `${event.id} · ${term(event.source)} · ${exactTime(event.at)}` },
				...(inbox ? [{ text: unresolved ? `${unresolved} ${say("message IDs without a matched delivery recipient", "个消息编号未匹配到投递收件人")}`
					: say("Exact message IDs unavailable", "明确消息编号不可用") }] : []),
			] }],
		});
	}
	return {
		sections: [{ title: say("Project conversations", "项目会话"), rows: [
			{ text: `${messages.length} ${say("scoped messages", "条范围内消息")} · ${groups.size} ${say("conversation groups", "组会话")} · ${say("Local time", "本地时间")}` },
			...(research?.messagesCapped || research?.team.capped ? [{ text: say("Mailbox coverage is bounded.", "邮箱记录范围受限。"), tone: "dim" as const }] : []),
			...diagram,
		] }],
		rows, stacked: true,
		empty: say("No project conversations in this mailbox scope.", "当前邮箱范围内无项目会话。"),
		hint: say("Enter expands groups and edges or opens a message · d details · l Timeline · t task", "Enter 展开会话或关系、查看消息 · d 详情 · l 时间线 · t 任务"),
	};
}
