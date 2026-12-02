import type { ExtensionContext } from "@oh-my-pi/pi-coding-agent";
import { dirname, isAbsolute, join, relative } from "node:path";
import { inProject, projectDriver } from "./research_project_client";
import { MailboxGraph } from "./control_center_conversations";
import { language, term, tr, type Language } from "./control_center_i18n";
import type { PanelBrowser, PanelItem } from "./control_center_panels";
import type { Row, Section } from "./control_center_view";

export type ObservatoryView =
	| { page: "Network" }
	| { page: "Work"; task: string }
	| { page: "Impact"; query: string; events: boolean; chain?: string };

export type ReadyNetworkSession = { receipt: number; project: string; session: string; branch: string | null };
export type NetworkSessionRow = PanelItem & { readySession?: ReadyNetworkSession };

type Json = Record<string, unknown>;
type Page = "Network" | "Impact";
type ImpactView = Extract<ObservatoryView, { page: "Impact" }>;
const REFRESH_MS = 15_000;
const ROW_LIMIT = 128;
const OUTPUT_LIMIT = 4 * 1024 * 1024;
const IMPACT_FLAGS = {
	project: "--project-id", session: "--session", agent: "--agent", module: "--module", task: "--task",
	level: "--level", date: "--date", version: "--version",
	phase: "--phase",
} as const;
type Facet = keyof typeof IMPACT_FLAGS;
export const IMPACT_FIELDS = Object.keys(IMPACT_FLAGS) as Facet[];
const SAFE_ID = /^[a-zA-Z0-9_.:@/+\-]{1,384}$/u;
const NATIVE_SESSION_ID = /^[A-Za-z0-9_-]{1,80}$/u;
const POLARITIES = ["positive", "negative", "none", "unverified", "unknown"] as const;
const IMPACT_FILTER_TOKEN = /(?:^|\s+)([a-z]+):(?:"([^"\r\n]+)"|([^\s"]+))/giu;
const FAILURE_PHASES = ["failed", "http_failed", "degraded"] as const;
const LAST_DAY = Date.UTC(9999, 11, 31) / 1000;

type Read = {
	view: ObservatoryView;
	at: number;
	argv?: string[];
	blocked?: "off" | "unavailable" | "invalid";
	pending?: AbortController;
	data?: Json;
	failed?: boolean;
	projection?: { locale: Language; browser: PanelBrowser };
};

function record(value: unknown): Json | undefined {
	if (value !== null && typeof value === "object" && !Array.isArray(value)) return value as Json;
}

function entries(value: unknown): Json[] {
	if (!Array.isArray(value)) return [];
	const result: Json[] = [];
	for (let index = 0; index < Math.min(value.length, ROW_LIMIT); index++) {
		const item = record(value[index]);
		if (item) result.push(item);
	}
	return result;
}

function text(value: unknown, max = 240): string | undefined {
	if (typeof value === "string" && value.length) return value.length <= max ? value : `${value.slice(0, max)}…`;
	if (typeof value === "number" && Number.isFinite(value) || typeof value === "boolean") return String(value);
}

function id(value: unknown): string | undefined {
	if (typeof value === "string" && SAFE_ID.test(value)) return value;
	if (typeof value === "number" && Number.isSafeInteger(value) && value >= 0) return String(value);
}

function ids(value: unknown): string | undefined {
	if (!Array.isArray(value)) return text(value);
	const names: string[] = [];
	for (const item of value.slice(0, 32)) {
		const member = record(item);
		const name = text(member ? member.actor ?? member.id : item);
		if (name !== undefined) names.push(name);
	}
	return names.length ? names.join(" · ") : undefined;
}

function raw(value: unknown, limit = 32_768): Row[] {
	const body = text(value, limit);
	return body === undefined ? [] : [{ text: body, raw: true }];
}

function fields(item: Json, labels: readonly (readonly [string, string])[]): Row[] {
	const rows: Row[] = [];
	for (const [name, label] of labels) {
		const value = text(item[name]);
		if (value !== undefined) rows.push({ text: `${tr(label)}: ${value}` });
	}
	return rows;
}

function metrics(value: unknown, nested = true): string | undefined {
	const object = record(value);
	if (!object) return Array.isArray(value) ? ids(value) : text(value);
	const parts: string[] = [];
	for (const name of Object.keys(object).slice(0, 20)) {
		const entry = object[name];
		const item = text(entry, 128) ?? (nested ? metrics(entry, false) : undefined);
		if (item !== undefined) parts.push(`${term(name)}: ${item}`);
	}
	return parts.length ? parts.join(" · ") : undefined;
}

function heading(title: string, data: Json, rows: Row[] = []): Section {
	rows.push({ text: tr`Coverage · ${metrics(data.coverage) ?? tr("not recorded")}`, tone: "dim" });
	return { title: tr(title), rows };
}

function statusPanel(page: Page, status: string, tone: Row["tone"]): PanelBrowser {
	return { sections: [{ title: tr(page), rows: [{ text: tr(status), tone }] }], rows: [], hint: "", empty: "", stacked: true };
}

function timestamp(value: unknown): string | undefined {
	const millis = typeof value === "number" ? value * 1000 : typeof value === "string" ? Date.parse(value) : NaN;
	if (Number.isFinite(millis) && Math.abs(millis) <= 8.64e15) return new Date(millis).toISOString();
}

function dependencies(item: Json): Row[] {
	const rows: Row[] = [];
	for (const dependency of entries(item.dependencies)) {
		const request = id(dependency.request);
		if (!request) continue;
		const revision = text(dependency.revision);
		const need = text(dependency.require);
		rows.push({ text: `← #${request}${revision ? `@${revision}` : ""}${need ? ` · ${term(need)}` : ""}` });
	}
	return rows;
}

function requestInfo(item: Json): Row[] {
	const binding = record(item.binding);
	const subtree = record(item.subtree);
	const delivery = record(item.delivery);
	const review = record(item.review);
	const rows = fields(item, [["id", "Request"], ["state", "State"], ["revision", "Request revision"],
		["sender", "From"], ["source_project", "Source project"], ["recipient", "To"], ["target_project", "Target project"],
		["localTask", "Sender task reference"], ["team", "Team"], ["blocked", "Dependency status"]]);
	if (binding) rows.push(...fields(binding, [["project", "Bound project"], ["task", "Task"], ["revision", "Task revision"]]));
	if (subtree) {
		rows.push(...fields(subtree, [["task", "Source Todo"], ["revision", "Source Todo revision"]]));
		const limits = metrics(subtree.resources);
		if (limits) rows.push({ text: tr`Delegated resource envelope: ${limits}` });
	}
	if (delivery) {
		rows.push(...fields(delivery, [["finisher", "Delivered by"], ["completion", "Completion"]]));
		rows.push({ text: tr`Independent review revision: ${text(review?.review) ?? tr("not recorded")}` });
	}
	const evidence = evidencePins(item.evidence);
	if (evidence) rows.push({ text: `${tr("Evidence")}: ${evidence}` });
	rows.push(...dependencies(item));
	return rows;
}

function evidencePins(value: unknown): string | undefined {
	const pins: string[] = [];
	for (const item of entries(value)) {
		const identity = id(item.id);
		if (identity && Number.isSafeInteger(item.version)) pins.push(`${identity}@${item.version}`);
	}
	return pins.length ? pins.join(" · ") : undefined;
}

function readySession(item: Json): ReadyNetworkSession | undefined {
	const { receipt, project, session, branch } = item;
	if (item.openable !== true || item.state !== "ready" || typeof receipt !== "number" || !Number.isSafeInteger(receipt) || receipt <= 0 ||
		typeof project !== "string" || !NATIVE_SESSION_ID.test(project) || typeof session !== "string" || !NATIVE_SESSION_ID.test(session) ||
		!(branch === null || typeof branch === "string" && NATIVE_SESSION_ID.test(branch))) return;
	return { receipt, project, session, branch };
}

function nativeOrigin(ctx: ExtensionContext) {
	const session = ctx.sessionManager.getSessionId();
	return { session, root: session, native: ctx.agent.id, depth: 0, role: "main" };
}

export async function openReadyNetworkSession(ctx: ExtensionContext, target: ReadyNetworkSession, signal: AbortSignal): Promise<void> {
	const project = projectDriver(), db = process.env.OMP_RU_NETWORK_DB;
	const origin = nativeOrigin(ctx);
	try {
		if (!ctx.hasUI || ctx.mode !== "tui" || ctx.agent.kind !== "main" || !project || !db || !isAbsolute(db) ||
			!await inProject(project, ctx) || ctx.sessionManager.getSessionId() !== origin.session) {
			throw new Error(tr("Ready session opening is unavailable in this terminal."));
		}
		if (signal.aborted) return;
		const child = Bun.spawn([project.python, "-B", join(dirname(project.driver), "research_network.py"), "--db", db,
			"--project", project.root, ...(project.knowledge ? ["--knowledge", project.knowledge] : []), "session-ui"], {
			cwd: project.root, env: { ...process.env, PYTHONIOENCODING: "utf-8", PYTHONPATH: undefined, PYTHONNOUSERSITE: "1" },
			stdin: new Blob([JSON.stringify({ origin, action: "open", data: target })]), stdout: "pipe", stderr: "pipe",
			signal: AbortSignal.any([signal, AbortSignal.timeout(25_000)]),
		});
		const [code, output, error] = await Promise.all([child.exited, new Response(child.stdout).text(), new Response(child.stderr).text()]);
		if (signal.aborted || ctx.sessionManager.getSessionId() !== origin.session) return;
		if (code !== 0) throw new Error(error.trim().slice(0, 240) || tr("The exact target terminal could not be opened."));
		const receipt = record(JSON.parse(output));
		if (receipt?.state !== "opened" || receipt.receipt !== target.receipt || receipt.session !== target.session) {
			throw new Error(tr("The target terminal opening could not be verified."));
		}
		ctx.ui.notify(tr`Opened native session ${target.session}.`, "info");
	} catch (error) {
		if (!signal.aborted && ctx.sessionManager.getSessionId() === origin.session) {
			ctx.ui.notify(error instanceof Error ? error.message : tr("The exact target terminal could not be opened."), "warning");
		}
	}
}

export function networkBrowser(data: Json): PanelBrowser {
	const messages = entries(data.messages);
	const requests = entries(data.requests);
	const teams = entries(data.teams);
	const opportunities = entries(data.opportunities);
	const actors = entries(data.actors);
	const projects = Array.isArray(data.projects) ? data.projects.slice(0, ROW_LIMIT).flatMap(value => {
		const project = id(value);
		return project ? [{ id: project }] : [];
	}) : [];
	const projectByActor = new Map<string, string>();
	for (const actor of actors) {
		const actorId = id(actor.id);
		const project = text(actor.project);
		if (actorId && project) projectByActor.set(actorId, project);
	}
	const rows: PanelItem[] = [];
	const graph = new MailboxGraph();
	const networkActor = (value: unknown): value is string => typeof value === "string" && /^[a-f0-9]{32}$/u.test(value);

	function collectEnvelope(item: Json, row: PanelItem) {
		const { id: message, sender, recipients } = item;
		if (typeof message !== "number" || !Number.isSafeInteger(message) || message <= 0 || !networkActor(sender) || !Array.isArray(recipients)) return;
		const author = text(item.sender_name);
		if (author && !actorNames.has(sender)) actorNames.set(sender, author);
		const labels = Array.isArray(item.recipient_names) && item.recipient_names.length === recipients.length ? item.recipient_names : [];
		const reply = item.reply_to, replyTo = typeof reply === "number" && Number.isSafeInteger(reply) && reply > 0 && reply < message ? reply : undefined;
		const seen = new Set<string>();
		for (let index = 0; index < Math.min(recipients.length, ROW_LIMIT); index++) {
			const recipient: unknown = recipients[index];
			if (!networkActor(recipient) || seen.has(recipient)) continue;
			seen.add(recipient);
			const name = text(labels[index]);
			if (name && !actorNames.has(recipient)) actorNames.set(recipient, name);
			graph.add(sender, recipient, { id: message, item: row, replyTo });
		}
	}

	function add(title: string, group: string, items: readonly Json[], details: (item: Json) => Section[], initialOpen = false) {
		if (!items.length) return;
		rows.push({ id: group, label: `${tr(title)} · ${items.length}`, initialOpen });
		for (const item of items) {
			const identity = id(item.id);
			if (!identity) continue;
			const label = text(item.title ?? item.topic ?? item.question ?? item.native) ?? identity;
			const state = text(item.state ?? item.status);
			const reply = group === "messages" ? id(item.reply_to) : undefined;
			const launch = group === "sessions" ? readySession(item) : undefined;
			const source = group === "sessions" ? record(item.source_subtree) : undefined;
			const row: NetworkSessionRow = {
				id: `${group}:${identity}`, parent: group, label,
				subtitle: [label === identity ? undefined : identity, state && term(state), text(item.sender)].filter(Boolean).join(" · ") || undefined,
				search: [text(item.project), text(item.source_project), text(item.target_project), text(record(item.binding)?.task),
					ids(item.recipients ?? item.recipient), ids(item.recipient_projects), text(item.sender_project)].filter(Boolean).join(" "),
				replyTo: reply ? `messages:${reply}` : undefined,
				...(launch ? { readySession: launch } : {}),
				...(source ? { task: id(source.task) } : {}),
				detail: details(item),
			};
			rows.push(row);
			if (group === "messages") collectEnvelope(item, row);
		}
	}

	const actorNames = new Map(actors.flatMap(item => {
		const key = id(item.id), name = text(item.native);
		return key && name ? [[key, name] as const] : [];
	}));
	add("Conversations", "messages", messages, item => {
		const body = raw(item.body);
		const author = text(item.sender_name) ?? actorNames.get(id(item.sender) ?? "");
		const targets: string[] = [];
		if (Array.isArray(item.recipients)) for (const recipient of item.recipients.slice(0, 32)) {
			const name = id(recipient);
			if (!name) continue;
			const project = projectByActor.get(name);
			const label = actorNames.get(name);
			targets.push([label ? `${label} · ${name}` : name, project].filter(Boolean).join(" · "));
		}
		const projects = ids(item.recipient_projects);
		const evidence = evidencePins(item.evidence);
		return [
			{ title: text(item.topic) ?? tr("Conversation"), rows: [
				...fields(item, [["id", "Message"], ["sender", "From"], ["sender_project", "Source project"], ["reply_to", "Reply to"],
					["team", "Team"], ["request", "Request"], ["state", "State"]]),
				...(author ? [{ text: `${tr("Native identity")}: ${author}` }] : []),
				...(targets.length ? [{ text: tr`Recipients: ${targets.join(" · ")}` }] : []),
				...(evidence ? [{ text: `${tr("Evidence")}: ${evidence}` }] : []),
				...(projects ? [{ text: `${tr("Recipient projects")}: ${projects}` }] : []),
			] },
			{ title: tr("Recorded text"), rows: body.length ? body : [{ text: tr("not recorded"), tone: "dim" }] },
		];
	}, true);
	add("Delegation requests", "requests", requests, item => {
		const rows = requestInfo(item);
		for (const [field, label] of [["question", "Question"], ["context", "Context"], ["acceptance", "Acceptance"],
			["deliverable", "Deliverable"], ["scope", "Scope"]] as const) {
			const value = text(item[field], 4096) ?? metrics(item[field]);
			if (value) rows.push({ text: tr(label), tone: "dim" }, ...raw(value, 4096));
		}
		return [{ title: text(item.question ?? item.id) ?? tr("Request"), rows }];
	}, true);
	const launches = entries(data.session_launches).flatMap(item => {
		const receipt = id(item.receipt), project = text(item.target_project ?? item.project);
		return receipt && project ? [{ ...item, id: receipt, title: project }] : [];
	});
	add("Cross-project sessions", "sessions", launches, item => [{ title: text(item.title) ?? tr("Project"), rows: [
		...fields(item, [["receipt", "Receipt"], ["operation", "Operation"], ["source_project", "Source project"],
			["target_project", "Target project"], ["state", "State"], ["session", "Session"], ["branch", "Branch"],
			["reason", "Reason"], ["delegation", "Request"], ["delegation_state", "Delegation status"]]),
		...fields(record(item.source_subtree) ?? {}, [["task", "Source Todo"], ["revision", "Source Todo revision"]]),
		...(readySession(item) ? [{ text: language() === "zh-CN" ? "z 打开确切会话" : "z opens the exact session", tone: "accent" as const }] : []),
		...(item.state === "unconfirmed" ? [{ text: language() === "zh-CN" ? `在目标目录核验 · network session-recover ${item.id}` :
			`Verify from the target checkout · network session-recover ${item.id}`, tone: "warning" as const }] : []),
	] }]);
	add("Teams", "teams", teams, item => {
		const members = ids(item.members);
		return [{ title: text(item.title ?? item.id) ?? tr("Team"), rows: [
			...fields(item, [["id", "Team"], ["owner", "Owner"]]),
			...(members ? [{ text: `${tr("Members")}: ${members}` }] : []),
		] }];
	});
	add("Research opportunities", "opportunities", opportunities, item => [{ title: text(item.question) ?? tr("Question"), rows: [
		...fields(item, [["id", "Event"], ["native", "Native identity"], ["actor", "Actor"], ["project", "Project"]]),
		{ text: `${tr("Tags")}: ${ids(item.matched) ?? term("unknown")}` },
	] }]);
	add("Actors", "actors", actors, item => {
		const profile = record(item.profile) ?? {};
		const rows = fields(item, [["id", "Actor"], ["native", "Native identity"], ["project", "Project"], ["session", "Session"],
			["root", "Root session"], ["parent", "Parent"], ["depth", "Depth"], ["role", "Role"], ["model", "Model"],
			["effort", "Effort"], ["status", "Status"], ["online", "Connection"]]);
		const seen = timestamp(item.seen);
		if (seen) rows.push({ text: tr`Last seen: ${seen}`, tone: "dim" });
		rows.push(...fields(profile, [["availability", "Availability"], ["question", "Question"]]));
		for (const [key, label] of [["tags", "Tags"], ["capabilities", "Capabilities"]] as const) {
			const list = ids(profile[key]);
			if (list) rows.push({ text: `${tr(label)}: ${list}` });
		}
		return [{ title: text(item.native ?? item.id) ?? tr("Actor"), rows }];
	});
	add("Authorized projects", "projects", projects, item => [{ title: tr("Project"), rows: fields(item, [["id", "Project"]]) }]);
	const project = text(data.project);
	const continuation = record(data.continuation);
	const last = record(continuation?.last);
	const continuationRows = continuation ? fields(continuation, [["enabled", "Receiver wake"], ["online", "Connection"],
		["detached_source", "Saved receiver source"]]) : [];
	const diagram = graph.append(rows, "network", (actor, exact) => {
		const name = actorNames.get(actor) ?? (language() === "zh-CN" ? "参与者" : "Actor");
		return exact ? [name, actor, projectByActor.get(actor)].filter(Boolean).join(" · ") : name;
	});
	return {
		sections: [heading("Network", data, [
			...(project ? [{ text: tr`Project: ${project}` }] : []),
			...continuationRows,
			...(last ? fields(last, [["request", "Request"], ["revision", "Request revision"], ["mode", "Mode"],
				["state", "State"], ["reason", "Reason"], ["reply", "Reply"]]) : []),
			{ text: language() === "zh-CN" ? "接收端唤醒 · /network-wake status|on|off|resume" : "Receiver wake · /network-wake status|on|off|resume", tone: "dim" },
			{ text: tr`${messages.length} conversations · ${requests.length} requests · ${teams.length} teams · ${actors.length} actors` },
			...diagram,
			...(data.capped === true ? [{ text: tr("The source limited the returned records."), tone: "warning" as const }] : []),
		])],
		rows, stacked: true,
		hint: language() === "zh-CN" ? "↑↓ 选择 · Enter 展开 · d 详情 · l 回复 · / 搜索 · z 打开就绪会话" :
			"↑↓ select · Enter expand · d detail · l reply · / search · z open ready session",
		empty: tr("No network records visible to this session."),
	};
}

function level(value: unknown): string | undefined {
	if (typeof value === "number" && Number.isInteger(value) && value >= 1 && value <= 4) return `E${value}`;
	if (typeof value === "string" && /^e[1-4]$/iu.test(value)) return value.toUpperCase();
}

function utcDay(value: string): number | undefined {
	if (!/^\d{4}-\d{2}-\d{2}$/u.test(value) || value.startsWith("0000-")) return;
	const seconds = Date.parse(`${value}T00:00:00Z`) / 1000;
	if (timestamp(seconds)?.slice(0, 10) === value) return seconds;
}

export function impactModuleQuery(query: string, module: string): string {
	const remaining = query.trim().replace(IMPACT_FILTER_TOKEN, (token, field: string) => field.toLowerCase() === "module" ? "" : token).trim();
	return remaining ? `${remaining} module:${module}` : `module:${module}`;
}

function filterArgs(query: string): string[] | undefined {
	const source = query.trim();
	const args: string[] = [];
	const seen = new Set<Facet>();
	let end = 0;
	for (const match of source.matchAll(IMPACT_FILTER_TOKEN)) {
		const name = match[1]!.toLowerCase() as Facet;
		let value = match[2] ?? match[3]!;
		if (match.index !== end || !Object.hasOwn(IMPACT_FLAGS, name) || seen.has(name)) return;
		end += match[0].length;
		seen.add(name);
		if (value === "*") continue;
		if (name === "level") {
			if (!level(value)) return;
			value = value.toUpperCase();
		} else if (name === "date") {
			const dates = value.split("..");
			const first = utcDay(dates[0]!);
			if (first === undefined || dates.length > 2) return;
			if (dates.length === 2) {
				const last = utcDay(dates[1]!);
				if (last === undefined || last < first) return;
				args.push(`--since=${Math.max(0, first)}`);
				if (last < LAST_DAY) args.push(`--until=${Math.max(0, last + 86_400)}`);
				continue;
			}
		}
		args.push(`${IMPACT_FLAGS[name]}=${value}`);
	}
	if (end === source.length) return args;
}

function facetValue(item: Json, field: Facet, data: Json): string | undefined {
	switch (field) {
		case "agent": return text(item.actor);
		case "project": return text(item.project ?? data.project);
		case "version": return text(item.release ?? data.release);
		case "level": return level(item.level);
		case "date": return timestamp(item.at);
		default: return text(item[field]);
	}
}

function contribution(item: Json): Row {
	const polarity = item.effect === "unknown" && POLARITIES.some(name => name !== "unknown" && name === item.declared_effect)
		? "unverified" : POLARITIES.find(name => name === item.effect);
	const counts = record(item.outcomes);
	const values: string[] = [];
	if (counts) for (const name of POLARITIES) {
		const count = counts[name];
		if (typeof count === "number" && Number.isFinite(count) && count > 0) values.push(`${term(name)} ${count}`);
	}
	const value = polarity ? term(polarity) : values.length ? values.join(" · ") : term("unknown");
	return { text: tr`Contribution: ${value}`,
		tone: polarity === "negative" || typeof counts?.negative === "number" && counts.negative > 0 ? "warning" : !polarity && !values.length ? "dim" : undefined };
}

function eventInfo(item: Json, data: Json): Row[] {
	const time = timestamp(item.at);
	const usage = metrics(item.usage);
	const project = facetValue(item, "project", data);
	const version = facetValue(item, "version", data);
	return [
		...fields(item, [["id", "Event"], ["module", "Module"], ["operation", "Operation"], ["phase", "Phase"],
			["session", "Session"], ["actor", "Agent"], ["role", "Role"], ["model", "Model"], ["effort", "Effort"],
			["depth", "Depth"], ["task", "Task"], ["question", "Question"], ["experiment", "Experiment"],
			["hypothesis", "Hypothesis"], ["source", "Source"], ["locator", "Locator"], ["coverage", "Coverage"]]),
		...(time ? [{ text: time }] : []),
		{ text: tr`Level: ${level(item.level) ?? term("unknown")}` },
		...(project ? [{ text: tr`Project: ${project}` }] : []),
		...(version ? [{ text: tr`Version: ${version}` }] : []),
		...(usage ? [{ text: tr`Usage · ${usage}`, tone: "dim" as const }] : []),
	];
}

function eventTitle(item: Json) {
	const phase = text(item.phase);
	return [text(item.module), phase && term(phase), level(item.level)].filter(Boolean).join(" · ") || tr("Recorded event");
}

function impactBrowser(data: Json, view: ImpactView): PanelBrowser {
	const summary = heading("Impact", data, fields(data, [["project", "Project"], ["release", "Version"]]));
	if (view.chain) {
		const chain = record(data.chain) ?? {};
		const outcomes = entries(chain.outcomes);
		const events = entries(chain.events);
		summary.rows.push({ text: tr("b back to event records"), tone: "dim" });
		if (chain.truncated === true) summary.rows.push({ text: tr("The source limited the returned records."), tone: "warning" });
		const provenance: Section = { title: tr`Provenance · ${view.chain}`, rows: outcomes.length ? outcomes.flatMap(item => [
			...fields(item, [["id", "Outcome"], ["event", "Contributing event"], ["module", "Module"], ["role", "Role"],
				["source", "Source"], ["locator", "Locator"], ["downstream", "Downstream event"], ["review", "Review event"],
				["category", "Category"], ["status", "Status"]]),
			{ text: tr`Level: ${level(item.level) ?? term("unknown")}` }, contribution(item),
			...fields(record(item.contrast) ?? {}, [["contrast", "Contrast"], ["plan", "Protocol"], ["metric", "Metric"],
				["unit", "Unit"], ["pairs", "Pairs"], ["mean_favorable_difference", "Mean difference"]]),
			...(item.effect === "unknown" && typeof item.declared_effect === "string" && item.declared_effect !== "unknown"
				? [{ text: tr`Declared effect: ${term(item.declared_effect)}`, tone: "dim" as const }] : []), { text: "" },
		]) : [{ text: tr("No contribution links recorded."), tone: "dim" }] };
		const lifecycle: Section = { title: tr("Event lifecycle"), rows: events.length ? events.flatMap(item => [
			{ text: eventTitle(item), tone: "accent" }, ...eventInfo(item, data), { text: "" },
		]) : [{ text: tr("No linked events recorded."), tone: "dim" }] };
		return { sections: [summary, provenance, lifecycle], rows: [], hint: "", empty: "", stacked: true };
	}
	if (view.events) {
		const events = entries(data.events);
		const rows: PanelItem[] = [];
		for (const item of events) {
			const event = id(item.id);
			if (!event) continue;
			const title = eventTitle(item);
			rows.push({ id: `impact-event:${event}`, label: title,
				subtitle: [timestamp(item.at), text(item.operation)].filter(Boolean).join(" · "),
				tone: FAILURE_PHASES.some(phase => phase === item.phase) ? "warning" : undefined,
				detail: [{ title, rows: eventInfo(item, data) }] });
		}
		summary.rows.push({ text: tr`${rows.length} event records in the returned window`, tone: "dim" });
		if (data.truncated === true) summary.rows.push({ text: tr("The source limited the returned records."), tone: "warning" });
		return { sections: [summary], rows, stacked: true,
			hint: tr("d detail · l provenance · / filter · b modules"), empty: tr("No matching events in this window.") };
	}

	const coverage = record(data.coverage);
	const first = timestamp(coverage?.first_at), last = timestamp(coverage?.last_at);
	if (first && last) summary.rows.push({ text: tr`Observed UTC dates: ${first.slice(0, 10)}–${last.slice(0, 10)}`, tone: "dim" });
	summary.rows.push(contribution(data));
	const rows: PanelItem[] = [{ id: "impact-query", label: tr("Recent event records · l open") }];
	for (const item of entries(data.modules)) {
		const module = id(item.module);
		if (!module) continue;
		const phases = record(item.phases);
		const stages = metrics(phases);
		const usage = metrics(item.usage);
		const usageCoverage = metrics(item.usage_coverage);
		let failures = 0;
		for (const phase of FAILURE_PHASES) {
			const count = phases?.[phase];
			if (typeof count === "number") failures += count;
		}
		const effect = contribution(item);
		const detail: Row[] = fields(item, [["logical_operations", "Logical operations"], ["events", "Events"], ["sessions", "Sessions"]]);
		if (stages) detail.push({ text: tr`Stages · ${stages}` });
		if (usage) detail.push({ text: tr`Usage · ${usage}`, tone: "dim" });
		if (usageCoverage) detail.push({ text: tr`Usage coverage · ${usageCoverage}`, tone: "dim" });
		detail.push(effect);
		const subtitle = failures ? `${effect.text} · ${tr`Failure or degradation records: ${failures}`}` : effect.text;
		rows.push({ id: `impact-module:${module}`, label: module, subtitle, tone: failures ? "warning" : effect.tone, detail: [{ title: module, rows: detail }] });
	}
	if (rows.length === 1) summary.rows.push({ text: tr("No module activity recorded."), tone: "dim" });
	return { sections: [summary], rows, hint: tr("d module detail · l event records · / filter"), empty: "", stacked: true };
}

function sameView(current: ObservatoryView, next: ObservatoryView) {
	switch (next.page) {
		case "Network": return current.page === "Network";
		case "Work": return current.page === "Work" && current.task === next.task;
		case "Impact": return current.page === "Impact" && current.events === next.events && current.query === next.query && current.chain === next.chain;
	}
}

async function readOutput(stream: ReadableStream<Uint8Array>, stop: () => void) {
	const reader = stream.getReader();
	const decoder = new TextDecoder();
	let result = "", bytes = 0;
	try {
		while (true) {
			const part = await reader.read();
			if (part.done) return result + decoder.decode();
			bytes += part.value.byteLength;
			if (bytes > OUTPUT_LIMIT) {
				stop();
				throw new Error("oversized observatory response");
			}
			result += decoder.decode(part.value, { stream: true });
		}
	} finally {
		reader.releaseLock();
	}
}

export function createObservatory(ctx: ExtensionContext, release: string, lifetime: AbortSignal) {
	const project = projectDriver(true);
	const env = process.env;
	const absolute = (path: string | undefined) => path && isAbsolute(path) ? path : undefined;
	const network = absolute(env.OMP_RU_NETWORK_DB);
	const impact = absolute(env.OMP_RU_IMPACT_DB);
	const knowledge = absolute(project?.knowledge);
	const childEnv = { PATH: env.PATH, SYSTEMROOT: env.SYSTEMROOT, HOME: env.HOME, USERPROFILE: env.USERPROFILE,
		TEMP: env.TEMP, TMP: env.TMP, PYTHONIOENCODING: "utf-8", OMP_RU_NETWORK_DB: network, OMP_RU_KNOWLEDGE_DB: knowledge };
	const origin = nativeOrigin(ctx);
	let current: Read | undefined;

	function prepare(view: ObservatoryView): Read {
		const read: Read = { view, at: -Infinity };
		const networkRead = view.page !== "Impact";
		const db = networkRead ? network : impact;
		if (!db) {
			read.blocked = networkRead && env.OMP_RU_NETWORK_STATUS === "unavailable" ? "unavailable" : "off";
			return read;
		}
		if (!project) { read.blocked = "unavailable"; return read; }
		const script = join(dirname(project.driver), networkRead ? "research_network.py" : "research_impact.py");
		const argv = [project.python, "-B", script, "--db", db, "--project", project.root];
		if (view.page !== "Impact") {
			if (knowledge) argv.push("--knowledge", knowledge);
			argv.push("actor");
		} else {
			argv.push("--release", release);
			const args = filterArgs(view.query);
			if (!args) { read.blocked = "invalid"; return read; }
			if (view.chain) argv.push("chain", "--limit", String(ROW_LIMIT), ...args.filter(value => value.startsWith("--project-id=")), "--", view.chain);
			else if (view.events) argv.push("query", "--limit", String(ROW_LIMIT), ...args);
			else argv.push("report", ...args);
		}
		read.argv = argv;
		return read;
	}

	async function load(read: Read, argv: string[], controller: AbortController) {
		try {
			if (!project || !await inProject(project, ctx)) throw new Error("observatory outside launch project");
			if (controller.signal.aborted || lifetime.aborted || ctx.sessionManager.getSessionId() !== origin.session) return;
			const work = read.view.page === "Work" ? { task: read.view.task } : undefined;
			const stdin = read.view.page === "Impact" ? "ignore" : new Blob([JSON.stringify({ origin,
				action: work ? "work_delegations" : "panel", data: work ?? {},
			})]);
			const child = Bun.spawn(argv, {
				cwd: project.root, stdin,
				stdout: "pipe", stderr: "ignore", env: childEnv,
				signal: AbortSignal.any([controller.signal, lifetime, AbortSignal.timeout(5000)]),
			});
			const [code, output] = await Promise.all([child.exited, readOutput(child.stdout, () => child.kill())]);
			if (read !== current || lifetime.aborted) return;
			const result = code === 0 ? record(JSON.parse(output)) : undefined;
			if (!result || result.error) throw new Error("observatory source unavailable");
			read.data = result;
			read.projection = undefined;
			read.failed = false;
		} catch {
			if (read !== current || lifetime.aborted) return;
			read.data = undefined;
			read.projection = undefined;
			read.failed = true;
		} finally {
			read.pending = undefined;
		}
	}

	function refresh(next: ObservatoryView | undefined, force: boolean, now: number) {
		if (current && (!next || !sameView(current.view, next))) {
			current.pending?.abort();
			current = undefined;
		}
		if (!next || lifetime.aborted) return;
		const read = current ??= prepare(next);
		if (!read.argv || read.pending || (!force && now - read.at < REFRESH_MS)) return;
		read.at = now;
		read.pending = new AbortController();
		void load(read, read.argv, read.pending);
	}

	function browser(page: Page): PanelBrowser {
		const read = current;
		if (read?.view.page !== page) return statusPanel(page, "Loading local data", "dim");
		if (read.blocked === "off") return statusPanel(page, "Disabled for this launch.", "dim");
		if (read.blocked === "invalid") return statusPanel(page, "Use field:value, for example module:knowledge level:E2 date:2026-01-01..2026-01-31.", "warning");
		if (read.blocked === "unavailable" || read.failed) return statusPanel(page, "Authorized source unavailable.", "warning");
		if (!read.data) return statusPanel(page, "Loading local data", "dim");
		const locale = language();
		if (read.projection?.locale === locale) return read.projection.browser;
		const browser = read.view.page === "Impact" ? impactBrowser(read.data, read.view) : networkBrowser(read.data);
		read.projection = { locale, browser };
		return browser;
	}

	function delegates(task: string | undefined, revision: number | undefined, root: string | undefined): Section[] {
		const read = current;
		if (!task || !project || !root || !isAbsolute(root) || relative(project.root, root) || read?.view.page !== "Work" ||
			read.view.task !== task || read.data?.task !== task || !Number.isSafeInteger(revision)) return [];
		const rows: Row[] = [];
		for (const edge of entries(read.data.edges)) {
			const item = record(edge.request);
			if (!item || edge.revision !== revision) continue;
			const review = edge.acceptance === "no_longer_current" ? tr("No longer current") : text(edge.acceptance);
			if (edge.side === "source") rows.push({ text: tr("Source Todo delegation"), tone: "accent" });
			if (review) rows.push({ text: tr`Independent acceptance: ${term(review)}`, tone: edge.acceptance === "accepted" ? "success" : "warning" });
			rows.push(...requestInfo(item));
		}
		return rows.length ? [{ title: tr("Related delegate edges"), rows }] : [];
	}

	return { refresh, browser, delegates };
}
