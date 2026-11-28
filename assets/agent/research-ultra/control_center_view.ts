import type { ExtensionUiHost } from "@oh-my-pi/pi-coding-agent";
import { type KeyEvent, type PasteEvent, signal, UiNode } from "@oh-my-pi/pi-tui";
import { stripEscapes } from "@oh-my-pi/pi-tui/text/ansi";
import { replaceTabs, truncate, visibleWidth, wrap, wrapChars } from "@oh-my-pi/pi-tui/text/width";
import { eventText, term, tr } from "./control_center_i18n";
import { DAY, EVENT_FACETS, filterEvents, HOUR, type Observation } from "./control_center_observation";

export const PAGES = ["Overview", "Team", "Usage", "Work", "Project", "Health", "Context", "Memory", "Harness", "Timeline", "Intelligence", "Communication", "Hardware"] as const;
export type Page = (typeof PAGES)[number];
export type Tone = "accent" | "success" | "warning" | "error" | "dim";
export interface Row { text: string; tone?: Tone; raw?: boolean }
export interface Section { title: string; rows: Row[] }
export interface Frame {
	note: string;
	sections: Section[];
	events?: readonly Observation[];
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

function bodyRows(sections: Section[], width: number): Span[][] {
	if (width < 96 || sections.length < 2) return sections.flatMap(section => sectionRows(section, width));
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

const keysByPage = ["1", "2", "3", "4", "5", "6", "c", "m", "h", "e", "i", "a", "g"];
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
		{ text: tr("↑ / ↓  Scroll · PgUp / PgDn  Page · Home / End  First / last line") },
		{ text: tr("7 / 8  Select a project task on Work") },
		{ text: tr("Work: f focus · x collapse · b group by Agent or phase · d detail") },
		{ text: tr("Timeline: / filter · s scope · w range · j/k select · Enter detail · l related · b back") },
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
	help: boolean;
	signal: AbortSignal;
	close: () => void;
	unavailable: () => void;
	changeLanguage: () => void;
	read: (page: Page, selected?: string) => Frame;
	refresh: (page: Page, force: boolean, selected?: string) => void;
	taskIds: () => readonly string[];
	todoControl?: (action: string, selected?: string) => string | undefined;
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
	const communicationPage = PAGES.indexOf("Communication");
	const eventPage = () => page() === timelinePage || page() === communicationPage;
	let filtered: Observation[] = [];
	const selection = signal<string | undefined>(undefined);
	let position = 0;
	let backFromTimeline: number | undefined;
	let eventCache: { frame: Frame; query: string; scope: EventScope; range: number; rows: Observation[] } | undefined;
	const PAGE_EVENTS = 10;
	let selected = options.initialTask;
	let force = true;
	let maxOffset = 0;
	let pageHeight = 1;
	let cachedBody: { sections: Section[]; width: number; rows: Span[][] } | undefined;

	const sample = () => {
		if (options.signal.aborted || (paused() && !force)) return;
		const route = PAGES[page()];
		try {
			options.refresh(route, force, selected);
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
		page.set(index);
		offset.set(0);
		showingHelp.set(false);
		refresh();
	};
	const scroll = (line: number) => offset.set(Math.max(0, Math.min(maxOffset, line)));
	const appendDraft = (input: string, text: string) => {
		if (text && input.length + text.length <= 100 && !/[\p{Cc}\p{Cs}]/u.test(text)) draft.set(input + text);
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
			const events = frame.events?.filter(event => (page() !== communicationPage || event.kind === "communication")
				&& (event.project === undefined || event.project === project || allowed?.has(event.project))) ?? [];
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
						content.set(options.read(PAGES[page()], selected));
					} catch {
						options.unavailable();
					}
				}
				return true;
			}
			if (input !== undefined) {
				if (chord === "escape") draft.set(undefined);
				else if (chord === "enter") { setQuery(input); draft.set(undefined); }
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
			if (chord === "escape" || chord === "q" || chord === options.shortcut) {
				if (key.kind === "press") options.close();
			} else if (chord === "?" && key.kind === "press") {
				showingHelp.set(!showingHelp());
				offset.set(0);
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
				const task = route === "Work" ? selected ?? options.taskIds()[0] : route === "Communication" ? filtered[position]?.task : undefined;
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
			} else if (PAGES[page()] === "Work" && !showingHelp() && ["7", "8", "f", "x", "b", "d"].includes(chord)) {
				if (options.todoControl && !["7", "8"].includes(chord)) selected = options.todoControl(chord, selected);
				else {
					const ids = options.taskIds();
					if (ids.length) {
						const current = Math.max(0, selected === undefined ? 0 : ids.indexOf(selected));
						const step = chord === "8" ? 1 : ids.length - 1;
						selected = ids[(current + step) % ids.length];
					}
				}
				offset.set(0);
				refresh();
			}
			return true;
		},
		onPaste: ({ text }: PasteEvent) => {
			const input = draft();
			if (input !== undefined) appendDraft(input, text);
			return true;
		},
		children: () => {
			const { columns, rows } = host.size();
			const inset = columns >= 40 ? "  " : "";
			const width = Math.max(1, columns - 2 * inset.length);
			const editing = draft() !== undefined;
			const labels = chrome();
			if (rows <= 1) return [textNode(truncate(editing ? labels.cancel : labels.close, width), "accent")];
			const frame = content();
			const active = page();
			const helpOpen = showingHelp();
			const sections = helpOpen ? labels.helpSections : eventPage() ? eventSections(frame) : frame.sections;
			if (cachedBody?.sections !== sections || cachedBody.width !== width) {
				cachedBody = { sections, width, rows: bodyRows(sections, width) };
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
