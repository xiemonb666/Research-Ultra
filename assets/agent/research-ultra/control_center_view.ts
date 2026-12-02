import type { ExtensionUiHost } from "@oh-my-pi/pi-coding-agent";
import { type KeyEvent, type PasteEvent, signal, UiNode } from "@oh-my-pi/pi-tui";
import { stripEscapes } from "@oh-my-pi/pi-tui/text/ansi";
import { replaceTabs, truncate, visibleWidth, wrap, wrapChars } from "@oh-my-pi/pi-tui/text/width";
import { eventText, language, term, tr } from "./control_center_i18n";
import { IMPACT_FIELDS, impactModuleQuery, type NetworkSessionRow, type ObservatoryView, type ReadyNetworkSession } from "./control_center_observatory";
import { DAY, EVENT_FACETS, filterEvents, HOUR, type Observation } from "./control_center_observation";
import type { PanelBrowser, PanelItem } from "./control_center_panels";
import type { QueueChange, QueueFocus, QueueTaskTarget } from "./control_center_queue";

import type { AssetPage } from "./control_center_assets";

export const PAGES = ["Overview", "Team", "Usage", "Work", "Project", "Health", "Context", "Memory", "Harness", "Timeline", "Intelligence", "Communication", "Hardware", "Network", "Impact", "Queue", "Goal", "Governance", "Principles", "Knowledge"] as const;
export type Page = (typeof PAGES)[number];
export type Tone = "accent" | "success" | "warning" | "error" | "dim";
export interface Row { text: string; tone?: Tone; raw?: boolean }
export interface Section { title: string; rows: Row[] }
export interface Frame {
	note: string;
	sections: Section[];
	events?: readonly Observation[];
	browser?: PanelBrowser;
	queue?: (focus?: QueueFocus) => PanelBrowser;
	queueTask?: (focus: QueueFocus) => QueueTaskTarget | undefined;
	coverage?: string;
	/** The current project first, followed by explicitly authorized projects. */
	scopes?: readonly { id: string; title: string }[];
}

interface Span { t: string; s?: string }

function terminalText(text: string): string {
	return replaceTabs(stripEscapes(text).replace(/\r\n?/g, "\n").replace(/[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f]/g, ""));
}

export function textNode(line: string, style?: string): UiNode {
	return new UiNode("text", { spans: [{ t: terminalText(line), s: style }], wrap: "none" });
}

function sectionRows(section: Section, width: number): Span[][] {
	const rows: Span[][] = [];
	const append = (text: string, tone?: string, raw = false) => {
		const clean = terminalText(text);
		const lines = raw ? wrapChars(clean, width) : clean.split("\n").flatMap(line => line ? wrap(line, width) : [""]);
		for (const line of lines) rows.push([{ t: width === 1 ? truncate(line, width) : line, s: tone }]);
	};
	append(section.title, "accent strong");
	for (const row of section.rows) append(row.text, row.tone, row.raw);
	rows.push([]);
	return rows;
}

function bodyRows(sections: Section[], width: number, stacked = false): Span[][] {
	if (stacked || width < 96 || sections.length < 2) return sections.flatMap(section => sectionRows(section, width));
	const leftWidth = Math.floor((width - 3) / 2);
	const rightWidth = width - 3 - leftWidth;
	const left = sectionRows(sections[0], leftWidth);
	const right = sectionRows(sections[1], rightWidth);
	for (let i = 2; i < sections.length; i++) {
		if (left.length <= right.length) left.push(...sectionRows(sections[i], leftWidth));
		else right.push(...sectionRows(sections[i], rightWidth));
	}
	return Array.from({ length: Math.max(left.length, right.length) }, (_, index) => {
		const spans = left[index] ?? [];
		const used = spans.reduce((size, span) => size + visibleWidth(span.t), 0);
		return [...spans, { t: " ".repeat(Math.max(0, leftWidth - used)) }, { t: " │ ", s: "dim" }, ...(right[index] ?? [])];
	});
}

const keysByPage = ["1", "2", "3", "4", "5", "6", "c", "m", "h", "e", "i", "a", "g", "n", "f", "u", "b", "w", "9", "0"];
const queueMoves = { "[": "up", "]": "down", "{": "top", "}": "bottom" } as const;
const pageIds = PAGES.map(name => name.toLowerCase()).join(" ");
const facetNames = EVENT_FACETS.join(" ");
const ranges = [
	{ duration: HOUR, label: "1h" },
	{ duration: DAY, label: "24h" },
	{ duration: 7 * DAY, label: "7d" },
];
const filterGraphemes = new Intl.Segmenter(undefined, { granularity: "grapheme" });
type EventScope = "session" | "project" | "authorized";

function panelText(shortcut?: string) {
	const tabs = PAGES.map((name, index) => ` ${keysByPage[index].toUpperCase()} ${tr(name)} `);
	const closeHint = shortcut ? tr("Esc/q or Alt+X close") : tr("Esc/q close");
	const helpSections: Section[] = [{ title: tr("Keyboard"), rows: [
		{ text: tr("← / → or Tab  Change tabs · 1–6  Jump to original tabs") },
		{ text: tr("c Context · m Memory · h Harness · e Timeline · g Hardware · i Intelligence · a Communication") },
		{ text: tr("n Network · f Impact") },
		{ text: language() === "zh-CN" ? "u 本机队列 · Enter 任务 · d 批次 · / 筛选 · b 返回 · [ ] { } 批次排名 · p 任务优先级 · x 撤回任务"
			: "u Workstation queue · Enter task · d batch · / filter · b back · [ ] { } batch rank · p task priority · x withdraw task" },
		{ text: tr("9 Research principles · 0 Research knowledge graph · z Manage assets") },
		{ text: tr("b Research goals · w Research Governance · z Manage") },
		{ text: tr("↑ / ↓  Scroll · PgUp / PgDn  Page · Home / End  First / last line") },
		{ text: tr("7 / 8  Select a project task on Work") },
		{ text: language() === "zh-CN" ? "Work 的 s 切换我的任务、本会话和整个计划 · Network 的 z 打开所选就绪会话"
			: "Work: s switches Mine, This session and Whole plan · Network: z opens the selected ready session" },
		{ text: language() === "zh-CN" ? "浏览树和对话：↑↓ 或 j/k 选择 · Enter 展开 · d 详情 · / 搜索 · t 任务 · l 时间线 · o Agent · p 对话"
			: "Trees and conversations: ↑↓ or j/k select · Enter expand · d detail · / search · t task · l timeline · o agent · p conversation" },
		{ text: tr("Timeline: / filter · s scope · w range · j/k select · Enter detail · l related · b back") },
		{ text: tr("Impact: / filter · l events or provenance · b back") },
		{ text: tr("s  Session tree · current project with history · authorized projects when available") },
		{ text: tr`Filter fields: ${facetNames}` },
		{ text: tr`Use recorded IDs, e.g. ${"kind:model agent:advisor model:astra"}. ${"field:*"} matches any recorded value.` },
		{ text: tr("t: selected task history on Work · matching evidence on other pages") },
		{ text: tr("Team: y opens delivered Advisor findings") },
		{ text: tr("r  Refresh · Space  Pause or resume · ?  Return · Esc or q  Close") },
		{ text: tr("v  中文 / English · Alt+V while editing a filter") },
	] }, { title: tr("From the main view"), rows: [
		{ text: tr`Open a page with ${"/research <english-id>"}, e.g. ${"/research work"}.` },
		{ text: tr`Page IDs: ${pageIds}`, tone: "dim" },
		{ text: tr("/jobs  View job logs and controls · Alt+A  Agent Hub · /advisor status  Reviewers") },
		{ text: language() === "zh-CN" ? "模块手册可用 read 打开 skill://research-ultra" : "Open skill://research-ultra with read for the module guides" },
	] }];
	return {
		tabs,
		tabsWidth: tabs.reduce((sum, tab) => sum + visibleWidth(tab), 0),
		helpSections,
		close: tr("Esc close"),
		cancel: tr("Esc cancel"),
		keys: tr`${closeHint}  ·  ←→ tabs  ·  ↑↓ scroll  ·  ? help  ·  v 中文/EN`,
		compactKeys: tr("Esc close · ←→ · ? · v 中/EN"),
		filterKeys: tr("Enter apply · Esc cancel · Alt+V 中文/EN"),
		compactFilterKeys: tr("Enter/Esc · Alt+V 中/EN"),
	};
}

interface PanelOptions {
	release: string;
	shortcut?: string;
	initial: Page;
	initialTask?: string;
	initialHistory?: boolean;
	help: boolean;
	signal: AbortSignal;
	close: () => void;
	unavailable: () => void;
	changeLanguage: () => void;
	changeQueue: (id: string, change: QueueChange, expected: number | QueueTaskTarget) => Promise<Row>;
	openWorkbench: (page: AssetPage) => void;
	changeTodoFocus?: () => Promise<void>;
	openNetworkSession: (target: ReadyNetworkSession) => void;
	editResearch?: (page: "Goal" | "Governance", selection?: string) => void;
	read: (page: Page, selected?: string) => Frame;
	refresh: (page: Page, force: boolean, selected?: string, view?: ObservatoryView) => void;
	taskIds: () => readonly string[];
}

export function createPanel(host: ExtensionUiHost, options: PanelOptions) {
	const page = signal(PAGES.indexOf(options.initial));
	const offset = signal(0);
	const paused = signal(false);
	const showingHelp = signal(options.help);
	const chrome = signal(panelText(options.shortcut));
	const content = signal<Frame>({ note: tr("Loading local data"), sections: [] });
	const query = signal("");
	const draft = signal<string | undefined>(undefined);
	const scopeMode = signal<EventScope>("project");
	const rangeIndex = signal(2);
	const detail = signal(false);
	const activeScope = (frame: Frame): EventScope => {
		const mode = scopeMode();
		return mode === "authorized" && (frame.scopes?.length ?? 0) < 2 ? "project" : mode;
	};
	const timelinePage = PAGES.indexOf("Timeline");
	const eventPage = () => page() === timelinePage;
	const queuePage = PAGES.indexOf("Queue");
	const browserPage = () => content().browser !== undefined || content().queue !== undefined;
	const browserChoice = signal<string | undefined>(options.initialTask ? `task:${options.initialTask}` : options.initialHistory ? "history" : undefined);
	const browserQuery = signal(options.initialTask ? `task:${options.initialTask}` : "");
	const browserDetail = signal(Boolean(options.initialTask));
	const branchOverrides = signal<ReadonlyMap<string, boolean>>(new Map(options.initialHistory ? [[`${PAGES.indexOf("Work")}:history`, true]] : []));
	let browserRows: { row: PanelItem; depth: number; children: boolean; open: boolean }[] = [];
	let browserPosition = 0;
	const queueFocus = signal<QueueFocus | undefined>(undefined);
	const queueNotice = signal<Row | undefined>(undefined);
	const queueEdit = signal<{ wave: string; target: QueueTaskTarget; action: "priority" | "withdraw"; input: string } | undefined>(undefined);
	let queueUpdating = false;
	let queueSelection: string | undefined;
	let queueReturnQuery = "";
	let queueReturnSelection: string | undefined;
	let queueProjection: { frame: Frame; focus: QueueFocus | undefined; value: PanelBrowser } | undefined;
	let returnPage: number | undefined;
	let filtered: Observation[] = [];
	const selection = signal<string | undefined>(undefined);
	let position = 0;
	let backFromTimeline: number | undefined;
	let eventCache: { frame: Frame; query: string; scope: EventScope; range: number; rows: Observation[] } | undefined;
	const PAGE_EVENTS = 10;
	let selected = options.initialTask;
	let savedWork: { task?: string; choice?: string; query: string; detail: boolean; offset: number } | undefined;
	let impactEvents = false;
	let impactChain: string | undefined;
	let impactModule: string | undefined;
	let impactReportQuery = "";
	let force = true;
	let maxOffset = 0;
	let pageHeight = 1;
	let cachedBody: { sections: Section[]; width: number; rows: Span[][] } | undefined;
	const networkView = { page: "Network" } as const;
	function sourceView(route: Page): ObservatoryView | undefined {
		if (showingHelp()) return;
		if (route === "Network") return networkView;
		if (route === "Impact") return { page: route, query: browserQuery(), events: impactEvents, chain: impactChain };
		if (route === "Work" && browserDetail() && selected) return { page: route, task: selected };
	}

	const sample = () => {
		if (options.signal.aborted || (paused() && !force)) return;
		const route = PAGES[page()];
		try {
			options.refresh(route, force, selected, sourceView(route));
			content.set(options.read(route, selected));
			force = false;
		} catch {
			options.unavailable();
		}
	};
	const refresh = () => {
		force = true;
		queueMicrotask(sample);
	};
	const selectPage = (index: number) => {
		if (index !== page()) {
			if (page() === queuePage) {
				queueFocus.set(undefined);
				queueEdit.set(undefined);
				queueSelection = undefined;
			}
			if (PAGES[page()] === "Work") {
				savedWork = { task: selected, choice: browserChoice(), query: browserQuery(), detail: browserDetail(), offset: offset() };
			}
			const work = PAGES[index] === "Work" ? savedWork : undefined;
			impactEvents = false;
			impactChain = undefined;
			impactModule = undefined;
			impactReportQuery = "";
			browserRows = [];
			browserPosition = 0;
			page.set(index);
			offset.set(work?.offset ?? 0);
			browserChoice.set(work?.choice);
			browserDetail.set(work?.detail ?? false);
			browserQuery.set(work?.query ?? "");
			if (work) selected = work.task;
		}
		showingHelp.set(false);
		refresh();
	};
	const scroll = (line: number) => offset.set(Math.max(0, Math.min(maxOffset, line)));
	const appendDraft = (input: string, text: string) => {
		const limit = PAGES[page()] === "Impact" ? 512 : 100;
		if (text && input.length + text.length <= limit && !/[\p{Cc}\p{Cs}]/u.test(text)) draft.set(input + text);
	};

	function setQuery(value: string) {
		query.set(value);
		selection.set(undefined);
		detail.set(false);
		offset.set(0);
	}

	function eventSections(frame: Frame): Section[] {
		const value = query();
		const scope = activeScope(frame);
		const projects = frame.scopes ?? [];
		const range = rangeIndex();
		if (eventCache?.frame !== frame || eventCache.query !== value || eventCache.scope !== scope || eventCache.range !== range) {
			const allowed = scope === "authorized" ? new Set(projects.map(project => project.id)) : undefined;
			const project = projects[0]?.id;
			const events = frame.events?.filter(event => event.project === undefined || event.project === project || allowed?.has(event.project)) ?? [];
			eventCache = { frame, query: value, scope, range,
				rows: filterEvents(events, { query: value, currentOnly: scope === "session", since: Date.now() - ranges[range].duration }) };
		}
		filtered = eventCache.rows;
		const selectedId = selection();
		position = Math.max(0, selectedId ? filtered.findIndex(row => row.id === selectedId) : 0);
		const first = Math.floor(position / PAGE_EVENTS) * PAGE_EVENTS;
		const selected = filtered[position];
		const scopeLabel = scope === "session" ? tr("Session tree") : scope === "authorized" ? tr("Authorized projects") : tr("Current project + history");
		const header = tr`${scopeLabel} · ${tr(ranges[range].label)} · ${filtered.length} matches`;
		const filter = draft();
		const summary: Section = { title: header, rows: [
			{ text: tr`Filter: ${filter === undefined ? value || tr("all") : `${filter}▏`}`, tone: filter === undefined ? "dim" : "accent", raw: true },
			...(frame.coverage ? [{ text: frame.coverage, tone: "dim" as const }] : []),
		] };
		if (filter !== undefined) summary.rows.push({ text: tr`Filter fields: ${facetNames}`, tone: "dim" });
		const visibleProjects = scope === "authorized" ? projects : projects.slice(0, 1);
		if (visibleProjects.length) {
			const projectFacets = visibleProjects.map(project => `${project.title} (project:${project.id})`).join(" · ");
			summary.rows.push({ text: tr`Projects in scope: ${projectFacets}`, tone: "dim" });
		}
		const rows: Row[] = [];
		const last = Math.min(first + PAGE_EVENTS, filtered.length);
		for (let i = first; i < last; i++) {
			const entry = filtered[i];
			const time = new Date(entry.at).toISOString().slice(5, 16).replace("T", " ");
			const label = entry.task === entry.label ? entry.label : eventText(entry.label);
			rows.push({ text: `${i === position ? "▸" : " "} ${time}Z · ${term(entry.kind)} · ${label} · ${term(entry.state)}`, tone: i === position ? "accent" : undefined });
		}
		const list = { title: filtered.length ? tr`Timeline · ${first + 1}–${last} of ${filtered.length}` : tr("Timeline"),
			rows: rows.length ? rows : [{ text: tr("No matching recorded events in this view.") }] };
		if (!selected || !detail()) return [summary, list];
		const label = selected.task === selected.label ? selected.label : eventText(selected.label);
		const identity = [tr`Row: ${selected.id}`];
		if (selected.session) identity.push(tr`session: ${selected.session}`);
		const linkage: string[] = [];
		if (selected.agent) linkage.push(tr`Agent: ${term(selected.agent)}`);
		if (selected.model) linkage.push(tr`Model: ${selected.model}`);
		if (selected.task) linkage.push(tr`Task: ${selected.task}`);
		if (selected.route) linkage.push(tr`Route: ${term(selected.route)}`);
		if (selected.topic) linkage.push(tr`Topic: ${term(selected.topic)}`);
		if (selected.recipients?.length) linkage.push(tr`Recipients: ${(selected.recipientDisplay ?? selected.recipients).join(" · ")}`);
		linkage.push(tr`Link: ${selected.link ?? tr("not recorded")}`);
		const attribution: string[] = [];
		if (selected.actor) attribution.push(tr`Actor: ${selected.actorDisplay ?? selected.actor}`);
		if (selected.origin) attribution.push(tr`Origin: ${term(selected.origin)}`);
		if (selected.level) attribution.push(tr`Level: ${term(selected.level)}`);
		if (selected.project) attribution.push(tr`Project: ${selected.project}`);
		const detailRows: Row[] = [
			{ text: tr`State: ${term(selected.state)} · source: ${term(selected.source)} · ${new Date(selected.at).toISOString()}` },
			{ text: identity.join(" · ") },
			{ text: linkage.join(" · ") },
		];
		if (attribution.length) detailRows.push({ text: attribution.join(" · ") });
		for (const text of selected.details) detailRows.push({ text: eventText(text) });
		if (selected.related?.length) detailRows.push({ text: tr`Related: ${selected.related.join(" · ")}` });
		if (selected.raw?.length) {
			detailRows.push({ text: tr("Recorded text"), tone: "dim" });
			for (const text of selected.raw) detailRows.push({ text, raw: true });
		}
		const facets = EVENT_FACETS.flatMap(key => {
			if (key === "recipient") return selected.recipients?.map(id => `recipient:${id}`) ?? [];
			const field = selected[key as keyof Observation];
			return typeof field === "string" ? [`${key}:${field}`] : [];
		}).join(" ");
		detailRows.push({ text: tr`Filter facets: ${facets}`, tone: "dim" });
		return [summary, { title: `${term(selected.kind)} · ${label}`, rows: detailRows }, list];
	}

	function browserSections(browser: PanelBrowser): Section[] {
		const byId = new Map(browser.rows.map(row => [row.id, row]));
		const children = new Map<string | undefined, PanelItem[]>();
		const displayedQuery = browserQuery().trim();
		const impact = PAGES[page()] === "Impact";
		const queryText = impact ? "" : displayedQuery.toLowerCase();
		const facet = /^(task|agent):([a-z0-9_-]+)$/u.exec(queryText);
		const matched = new Set<string>();
		if (queryText) for (const row of browser.rows) {
			const matches = facet?.[1] === "task" ? row.task === facet[2] : facet?.[1] === "agent"
				? row.agent === facet[2] || row.search?.split(/[\s:]+/u).includes(facet[2]!)
				: [row.id, row.label, row.subtitle, row.task, row.agent, row.search].some(value => value?.toLowerCase().includes(queryText));
			if (!matches) continue;
			for (let current: PanelItem | undefined = row; current && !matched.has(current.id); current = current.parent ? byId.get(current.parent) : undefined) {
				matched.add(current.id);
			}
		}
		for (const item of browser.rows) {
			if (queryText && !matched.has(item.id)) continue;
			const parent = item.parent && byId.has(item.parent) ? item.parent : undefined;
			let siblings = children.get(parent);
			if (!siblings) children.set(parent, siblings = []);
			siblings.push(item);
		}
		browserRows = [];
		const pending = (children.get(undefined) ?? []).map(row => ({ row, depth: 0 })).reverse();
		const seen = new Set<string>();
		const overrides = branchOverrides();
		while (pending.length) {
			const { row, depth } = pending.pop()!;
			if (seen.has(row.id)) continue;
			seen.add(row.id);
			const nested = children.get(row.id);
			const open = nested !== undefined && (Boolean(queryText) || (overrides.get(`${page()}:${row.id}`) ?? row.initialOpen ?? false));
			browserRows.push({ row, depth, children: nested !== undefined, open });
			if (open && nested) for (let i = nested.length - 1; i >= 0; --i) pending.push({ row: nested[i]!, depth: depth + 1 });
		}
		const queue = page() === queuePage;
		const choice = browserChoice() ?? (queue ? queueSelection : undefined);
		browserPosition = Math.max(0, browserRows.findIndex(entry => entry.row.id === choice));
		const selectedRow = browserRows[browserPosition]?.row;
		const heading: Section[] = [...browser.sections];
		if (queue && selectedRow) queueSelection = selectedRow.id;
		if (queue) {
			const prompt = queueEdit();
			const notice = queueNotice();
			const zh = language() === "zh-CN";
			const rows: Row[] = [];
			if (notice) rows.push(notice);
			if (prompt?.action === "withdraw") rows.push({ text: zh
				? `撤回待派发任务 ${prompt.target.task}？任务定义保留。Enter 确认 · Esc 取消`
				: `Withdraw pending task ${prompt.target.task}? Task definition is kept. Enter confirm · Esc cancel`, tone: "warning" });
			if (prompt?.action === "priority") rows.push({ text: zh
				? `${prompt.target.task} · 当前优先级 ${prompt.target.priority} · 新优先级（-100 至 100）${prompt.input}▏`
				: `${prompt.target.task} · Current priority ${prompt.target.priority} · New priority (-100 to 100) ${prompt.input}▏`, tone: "accent" });
			if (rows.length && heading[0]) heading[0] = { ...heading[0], rows: [...heading[0].rows, ...rows] };
		}
		const input = draft();
		if (input !== undefined || displayedQuery && !impactChain) {
			const rows: Row[] = [{ text: input === undefined ? displayedQuery : `${input}▏`, tone: "accent", raw: true }];
			if (input !== undefined && impact) rows.push({ text: tr`Filter fields: ${IMPACT_FIELDS.join(" ")}`, tone: "dim" });
			heading.push({ title: tr("Filter"), rows });
		}
		if (browserDetail() && selectedRow?.detail?.length) return [...heading, ...selectedRow.detail];
		if (!browserRows.length && !browser.empty) return heading;
		const first = Math.max(0, Math.min(browserPosition - 3, browserRows.length - 9));
		const window = browserRows.slice(first, first + 9);
		const lines: Row[] = [];
		for (let i = 0; i < window.length; i++) {
			const { row, depth, children, open } = window[i]!;
			const marker = first + i === browserPosition ? "› " : "  ";
			const indent = "  ".repeat(Math.min(depth, 4)) + (depth > 4 ? "… " : "");
			lines.push({ text: `${marker}${indent}${children ? open ? "▾ " : "▸ " : depth ? "└ " : "  "}${row.label}`,
				tone: first + i === browserPosition ? "accent" : row.tone, ...(row.wrapLabel ? { raw: true } : {}) });
			if (row.subtitle) lines.push({ text: `    ${indent}${row.subtitle}`, tone: "dim", raw: row.wrapLabel });
		}
		return [...heading, { title: browser.hint, rows: lines.length ? lines : [{ text: browser.empty, tone: "dim" }] },
			...(browserRows.length > window.length ? [{ title: tr`${first + 1}–${first + window.length} of ${browserRows.length}`, rows: [] }] : [])];
	}

	function openBrowserPage(next: Page, filter?: string, item?: string) {
		returnPage = page();
		selectPage(PAGES.indexOf(next));
		if (filter) browserQuery.set(filter);
		if (item) browserChoice.set(item);
	}

	function browserKey(chord: string): boolean {
		const entry = browserRows[browserPosition];
		if (chord === "/") { draft.set(browserQuery()); offset.set(0); return true; }
		if (chord === "b" && browserDetail()) {
			browserDetail.set(false);
			offset.set(0);
			if (PAGES[page()] === "Work") refresh();
			return true;
		}
		if ((chord === "j" || chord === "k" || chord === "up" || chord === "down") && !browserDetail()) {
			const index = Math.max(0, Math.min(browserRows.length - 1, browserPosition + (chord === "k" || chord === "up" ? -1 : 1)));
			browserPosition = index;
			browserChoice.set(browserRows[index]?.row.id);
			offset.set(0);
			return true;
		}
		if (!entry) return false;
		const { row } = entry;
		if (chord === "d" || chord === "enter" && (!entry.children || browserDetail())) {
			if (row.detail?.length || browserDetail()) {
				const work = PAGES[page()] === "Work";
				if (work && !browserDetail() && row.task) selected = row.task;
				browserDetail.set(!browserDetail());
				if (work) refresh();
				offset.set(0);
				return true;
			}
		}
		if ((chord === "enter" || chord === "x") && entry.children) {
			const next = new Map(branchOverrides());
			next.set(`${page()}:${row.id}`, !entry.open);
			branchOverrides.set(next);
			return true;
		}
		if (chord === "t" && row.task && PAGES[page()] !== "Work") {
			openBrowserPage("Work", `task:${row.task}`, `task:${row.task}`);
			selected = row.task;
			browserDetail.set(true);
			return true;
		}
		if (chord === "o" && row.agent && PAGES[page()] !== "Team") { openBrowserPage("Team", `agent:${row.agent}`); return true; }
		if (chord === "p" && PAGES[page()] !== "Communication") {
			if (PAGES[page()] === "Work" && row.task) { openBrowserPage("Communication", `task:${row.task}`); return true; }
			if (row.agent) { openBrowserPage("Communication", `agent:${row.agent}`); return true; }
		}
		if (chord === "l" && row.replyTo) {
			const target = content().browser?.rows.find(item => item.id === row.replyTo);
			if (!target) return false;
			if (target.parent) branchOverrides.set(new Map(branchOverrides()).set(`${page()}:${target.parent}`, true));
			browserQuery.set("");
			browserChoice.set(target.id);
			browserDetail.set(true);
			offset.set(0);
			return true;
		}
		if (chord === "l" && row.timeline) {
			backFromTimeline = page();
			setQuery(row.timeline);
			scopeMode.set("project");
			selectPage(timelinePage);
			return true;
		}
		return false;
	}

	function impactKey(chord: string): boolean {
		if (chord === "b" && (impactChain || impactEvents && !browserDetail())) {
			if (impactChain) impactChain = undefined;
			else {
				impactEvents = false;
				browserQuery.set(impactReportQuery);
				browserChoice.set(impactModule);
			}
			offset.set(0);
			refresh();
			return true;
		}
		if (chord !== "l" || impactChain) return false;
		const id = browserRows[browserPosition]?.row.id;
		if (id?.startsWith("impact-event:")) {
			browserChoice.set(id);
			impactChain = id.slice("impact-event:".length);
		} else if (id === "impact-query" || id?.startsWith("impact-module:")) {
			impactModule = id;
			impactReportQuery = browserQuery();
			if (id !== "impact-query") browserQuery.set(impactModuleQuery(impactReportQuery, id.slice("impact-module:".length)));
			browserChoice.set(undefined);
			impactEvents = true;
		} else return false;
		browserDetail.set(false);
		offset.set(0);
		refresh();
		return true;
	}
	async function applyQueue(wave: string, change: QueueChange, expected: number | QueueTaskTarget) {
		queueUpdating = true;
		const id = typeof expected === "number" ? wave : expected.task;
		queueNotice.set({ text: language() === "zh-CN" ? `正在更新 ${id}…` : `Updating ${id}…`, tone: "dim" });
		const result = await options.changeQueue(wave, change, expected);
		queueUpdating = false;
		if (options.signal.aborted) return;
		queueNotice.set(result);
		if (page() === queuePage && !paused()) refresh();
	}

	function queueKey(key: KeyEvent): boolean {
		const chord = key.id;
		const focus = queueFocus();
		const item = browserRows[browserPosition]?.row;
		if (focus && (chord === "b" || chord === "escape")) {
			if (key.kind !== "press") return true;
			queueFocus.set(focus.task === undefined ? undefined : { wave: focus.wave });
			browserChoice.set(focus.task === undefined ? queueReturnSelection : `queue:${focus.wave}:${focus.task}`);
			browserQuery.set(focus.task === undefined ? queueReturnQuery : "");
			offset.set(0);
			return true;
		}
		if (chord === "enter" || chord === "d" || chord === "t") {
			if (key.kind !== "press" || !item?.queue || focus?.task !== undefined) return true;
			if (!focus) {
				queueReturnQuery = browserQuery();
				queueReturnSelection = item.id;
			}
			queueFocus.set({ wave: item.queue.wave, task: !focus && chord === "d" ? undefined : item.queue.task });
			browserChoice.set(undefined);
			browserQuery.set("");
			queueSelection = undefined;
			offset.set(0);
			return true;
		}
		const moveKey = chord === "shift+[" ? "{" : chord === "shift+]" ? "}" : key.text || chord;
		const move = Object.hasOwn(queueMoves, moveKey) ? queueMoves[moveKey as keyof typeof queueMoves] : undefined;
		if (!move && chord !== "p" && chord !== "x") return false;
		if (key.kind !== "press" || queueUpdating) return true;
		const zh = language() === "zh-CN";
		if (paused()) {
			queueNotice.set({ text: zh ? "请先恢复实时队列。" : "Resume the queue display first.", tone: "warning" });
			return true;
		}
		if (move) {
			const queue = item?.queue;
			if (!focus && queue?.pending) void applyQueue(queue.wave, move, queue.pending.rank);
			else queueNotice.set({ text: zh ? "请在队列总览选择有待派发任务的批次。" : "Select a batch with pending dispatch in the queue overview.", tone: "warning" });
			return true;
		}
		const selectedTask = item?.queue?.task ? item.queue : focus;
		const target = selectedTask && content().queueTask?.(selectedTask);
		if (!selectedTask || !target) {
			queueNotice.set({ text: zh ? "请选择实时队列中尚未准入的任务。" : "Select a pending task with a fresh queue sample.", tone: "warning" });
			return true;
		}
		if (item) browserChoice.set(item.id);
		queueNotice.set(undefined);
		queueEdit.set({ wave: selectedTask.wave, target, action: chord === "x" ? "withdraw" : "priority", input: "" });
		offset.set(0);
		return true;
	}

	const node = new UiNode("col", {
		onKey: (key: KeyEvent) => {
			if (key.kind === "release") return true;
			const chord = key.id;
			const input = draft();
			if (chord === "alt+v" || (chord === "v" && input === undefined)) {
				if (key.kind === "press") {
					try {
						options.changeLanguage();
						chrome.set(panelText(options.shortcut));
						const frame = content();
						content.set(frame.queue && paused() ? { ...frame } : options.read(PAGES[page()], selected));
					} catch {
						options.unavailable();
					}
				}
				return true;
			}
			const prompt = queueEdit();
			if (prompt) {
				if (chord === "escape" && key.kind === "press") {
					queueEdit.set(undefined);
					queueNotice.set(undefined);
				} else if (chord === "enter" && key.kind === "press") {
					const change = prompt.action === "withdraw" ? "withdraw" : Number(prompt.input);
					if (change !== "withdraw" && (!/^[-+]?\d{1,3}$/.test(prompt.input) || Math.abs(change) > 100)) {
						queueNotice.set({ text: language() === "zh-CN" ? "请输入 -100 至 100 的整数。" : "Enter an integer from -100 to 100.", tone: "warning" });
						return true;
					}
					queueEdit.set(undefined);
					void applyQueue(prompt.wave, change, prompt.target);
				} else if (prompt.action === "priority") {
					if (chord === "backspace" && prompt.input) queueEdit.set({ ...prompt, input: prompt.input.slice(0, -1) });
					else if (key.text && /^[-+]?\d{0,3}$/.test(prompt.input + key.text)) queueEdit.set({ ...prompt, input: prompt.input + key.text });
				}
				return true;
			}
			if (input !== undefined) {
				if (chord === "escape") draft.set(undefined);
				else if (chord === "enter") {
					const route = PAGES[page()];
					if (route === "Queue") queueSelection = undefined;
					if (route === "Impact" && !impactEvents) impactModule = browserRows[browserPosition]?.row.id;
					if (browserPage()) { browserQuery.set(input); browserChoice.set(undefined); browserDetail.set(false); }
					else setQuery(input);
					draft.set(undefined);
					if (route === "Impact") {
						impactChain = undefined;
						impactReportQuery = input;
						impactEvents = true;
					}
					if (route === "Impact" || route === "Work") refresh();
				}
				else if (chord === "backspace") {
					const last = filterGraphemes.segment(input).containing(input.length - 1);
					if (last) draft.set(input.slice(0, last.index));
				} else if (key.text) appendDraft(input, key.text);
				return true;
			}
			if (!showingHelp() && eventPage()) {
				if (chord === "b" && backFromTimeline !== undefined) { selectPage(backFromTimeline); backFromTimeline = undefined; return true; }
				if (chord === "/") { draft.set(query()); offset.set(0); return true; }
				if (chord === "w") { rangeIndex.set((rangeIndex() + 1) % ranges.length); selection.set(undefined); offset.set(0); return true; }
				if (chord === "s") {
					const frame = content();
					const scope = activeScope(frame);
					scopeMode.set(scope === "session" ? "project" : scope === "project" && (frame.scopes?.length ?? 0) > 1 ? "authorized" : "session");
					selection.set(undefined);
					offset.set(0);
					return true;
				}
				if (chord === "j" || chord === "k") {
					const target = Math.max(0, Math.min(filtered.length - 1, position + (chord === "j" ? 1 : -1)));
					selection.set(filtered[target]?.id);
					offset.set(0);
					return true;
				}
				if (chord === "enter" && filtered[position]) { selection.set(filtered[position].id); detail.set(!detail()); offset.set(0); return true; }
				if (chord === "l") {
					const item = filtered[position];
					const link = item?.link ?? item?.related?.[0];
					if (item && (link || item.task || item.session)) {
						const scope = activeScope(content());
						const filter = link ? `link:${link}` : item.task ? `task:${item.task}` : `session:${item.session}`;
						setQuery(!link && item.task && item.project && scope === "authorized" ? `${filter} project:${item.project}` : filter);
						if ((link || item.task) && scope === "session") scopeMode.set("project");
					}
					return true;
				}
			}
			if (!showingHelp() && PAGES[page()] === "Impact" && impactKey(chord)) return true;
			const route = PAGES[page()];
			if (!showingHelp() && chord === "z" && (route === "Principles" || route === "Knowledge")) {
				if (key.kind === "press") options.openWorkbench(route);
				return true;
			}
			if (!showingHelp() && chord === "z" && (route === "Goal" || route === "Governance") && options.editResearch) {
				if (key.kind === "press") options.editResearch(route, browserRows[browserPosition]?.row.id);
				return true;
			}
			if (!showingHelp() && chord === "z" && route === "Network") {
				const selected = (browserRows[browserPosition]?.row as NetworkSessionRow | undefined)?.readySession;
				if (key.kind === "press" && selected) options.openNetworkSession(selected);
				return true;
			}
			if (!showingHelp() && chord === "s" && route === "Work" && options.changeTodoFocus) {
				if (key.kind === "press") void options.changeTodoFocus().then(() => {
					if (options.signal.aborted || PAGES[page()] !== "Work") return;
					selected = undefined;
					browserChoice.set(undefined);
					browserDetail.set(false);
					offset.set(0);
					refresh();
				}).catch(options.unavailable);
				return true;
			}
			if (!showingHelp() && route === "Queue" && queueKey(key)) return true;
			if (!showingHelp() && browserPage() && !(route === "Queue" && queueFocus()?.task !== undefined) && browserKey(chord)) return true;
			if (!showingHelp() && chord === "b" && returnPage !== undefined) {
				const previous = returnPage;
				returnPage = undefined;
				selectPage(previous);
				return true;
			}
			if (chord === "escape" || chord === "q" || chord === options.shortcut) {
				if (key.kind === "press") options.close();
			} else if (chord === "?" && key.kind === "press") {
				showingHelp.set(!showingHelp());
				offset.set(0);
				if (PAGES[page()] === "Work" || PAGES[page()] === "Network" || PAGES[page()] === "Impact") refresh();
			} else if (chord === "space" && key.kind === "press") {
				paused.set(!paused());
				if (!paused()) refresh();
			} else if (chord === "r" && key.kind === "press") {
				refresh();
			} else if (chord === "left" || chord === "shift+tab") {
				selectPage((page() + PAGES.length - 1) % PAGES.length);
			} else if (chord === "right" || chord === "tab") {
				selectPage((page() + 1) % PAGES.length);
			} else if (keysByPage.includes(chord)) {
				selectPage(keysByPage.indexOf(chord));
			} else if ((chord === "t" && page() !== timelinePage) || (chord === "y" && PAGES[page()] === "Team")) {
				const route = PAGES[page()];
				backFromTimeline = page();
				const task = route === "Work" ? selected ?? options.taskIds()[0] : undefined;
				setQuery(chord === "y" ? "kind:advisor" : task ? `task:${task}` : route === "Usage" ? "kind:model" : route === "Team" ? "kind:communication" :
					route === "Memory" ? "kind:memory" : route === "Harness" ? "kind:harness" : route === "Context" ? "kind:context" : route === "Project" ? "kind:science" : "");
				scopeMode.set(route === "Context" || chord === "y" ? "session" : "project");
				selectPage(timelinePage);
			} else if (chord === "up" || chord === "down") {
				scroll(Math.min(offset(), maxOffset) + (chord === "up" ? -1 : 1));
			} else if (chord === "pageUp" || chord === "pageDown") {
				scroll(Math.min(offset(), maxOffset) + (chord === "pageUp" ? -pageHeight : pageHeight));
			} else if (chord === "home" || chord === "end") {
				scroll(chord === "home" ? 0 : maxOffset);
			} else if (PAGES[page()] === "Work" && !showingHelp() && ["7", "8"].includes(chord)) {
				const ids = options.taskIds();
				if (ids.length) {
					const current = Math.max(0, selected === undefined ? 0 : ids.indexOf(selected));
					const step = chord === "8" ? 1 : ids.length - 1;
					selected = ids[(current + step) % ids.length];
					browserChoice.set(`task:${selected}`);
					browserQuery.set(selected ?? "");
					browserDetail.set(true);
				}
				offset.set(0);
				refresh();
			}
			return true;
		},
		onPaste: ({ text }: PasteEvent) => {
			const prompt = queueEdit();
			if (prompt?.action === "priority" && /^[-+]?\d{0,3}$/.test(prompt.input + text)) {
				queueEdit.set({ ...prompt, input: prompt.input + text });
				return true;
			}
			const input = draft();
			if (input !== undefined) appendDraft(input, text);
			return true;
		},
		children: () => {
			const { columns, rows } = host.size();
			const inset = columns >= 40 ? "  " : "";
			const width = Math.max(1, columns - 2 * inset.length);
			const editing = draft() !== undefined || queueEdit() !== undefined;
			const labels = chrome();
			if (rows <= 1) return [textNode(truncate(editing ? labels.cancel : labels.close, width), "accent")];
			const frame = content();
			const active = page();
			const helpOpen = showingHelp();
			let browser = frame.browser;
			if (!helpOpen && frame.queue) {
				const focus = queueFocus();
				if (queueProjection?.frame !== frame || queueProjection.focus !== focus) queueProjection = { frame, focus, value: frame.queue(focus) };
				browser = queueProjection.value;
			}
			const sections = helpOpen ? labels.helpSections : eventPage() ? eventSections(frame)
				: browser ? browserSections(browser) : frame.sections;
			if (cachedBody?.sections !== sections || cachedBody.width !== width) {
				cachedBody = { sections, width, rows: bodyRows(sections, width, !helpOpen && browser?.stacked === true) };
			}
			const body = cachedBody.rows;
			const separators = rows >= 8;
			const showTabs = rows >= 3;
			pageHeight = Math.max(0, rows - 2 - Number(showTabs) - (separators ? 2 : 0));
			maxOffset = Math.max(0, body.length - pageHeight);
			const start = Math.min(offset(), maxOffset);
			const title = width >= 36 ? tr("RESEARCH ULTRA  /  CONTROL CENTER") : tr("CONTROL CENTER");
			const status = `v${options.release} · ${paused() ? tr("PAUSED") : frame.note}`;
			const statusGap = width - visibleWidth(title) - visibleWidth(status);
			const titleRow: Span[] = [{ t: truncate(title, width), s: "accent strong" }];
			if (statusGap >= 2) titleRow.push({ t: " ".repeat(statusGap) }, { t: status, s: paused() ? "warning strong" : "dim" });
			const tabRow = helpOpen ? [{ t: truncate(` ${tr("Help · ? to return")} `, width), s: "accent strong inverse" }]
				: labels.tabsWidth <= width ? labels.tabs.map((t, i) => ({ t, s: i === active ? "accent strong inverse" : "dim" }))
					: [{ t: truncate(` ‹ ${labels.tabs[active].trim()} ${active + 1}/${PAGES.length} › `, width), s: "accent strong inverse" }];
			const keys = editing ? labels.filterKeys : labels.keys;
			const compactKeys = editing ? labels.compactFilterKeys : labels.compactKeys;
			const hint = visibleWidth(keys) <= width ? keys : visibleWidth(compactKeys) <= width ? compactKeys
				: editing ? "Esc · Alt+V 中/EN" : "Esc · ? · v 中/EN";
			const range = maxOffset ? `${start + 1}–${Math.min(start + pageHeight, body.length)}/${body.length}` : "";
			const rangeGap = width - visibleWidth(hint) - visibleWidth(range);
			const footer: Span[] = [{ t: truncate(hint, width), s: "dim" }];
			if (range && rangeGap >= 2) footer.push({ t: " ".repeat(rangeGap) }, { t: range, s: "accent" });
			const visible = [titleRow];
			const divider = [{ t: "─".repeat(width), s: "dim" }];
			if (showTabs) visible.push(tabRow);
			if (separators) visible.push(divider);
			for (let row = 0; row < pageHeight; row++) visible.push(body[start + row] ?? []);
			if (separators) visible.push(divider);
			visible.push(footer);
			return visible.map(spans => new UiNode("text", { spans: [{ t: inset || (spans.length ? "" : " ") }, ...spans], wrap: "none" }));
		},
	});
	return { node, sample };
}
