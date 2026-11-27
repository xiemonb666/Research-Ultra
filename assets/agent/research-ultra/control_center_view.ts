import type { ExtensionUiHost } from "@oh-my-pi/pi-coding-agent";
import { signal, UiNode } from "@oh-my-pi/pi-tui";
import { truncate, visibleWidth, wrap } from "@oh-my-pi/pi-tui/text/width";
import { DAY, filterEvents, HOUR, type Observation } from "./control_center_observation";

export const PAGES = ["Overview", "Team", "Usage", "Work", "Project", "Health", "Context", "Memory", "Harness", "Timeline", "Hardware"] as const;
export type Page = (typeof PAGES)[number];
export type Tone = "accent" | "success" | "warning" | "error" | "dim";
export interface Row { text: string; tone?: Tone }
export interface Section { title: string; rows: Row[] }
export interface Frame { note: string; sections: Section[]; events?: readonly Observation[]; coverage?: string }

interface Span { t: string; s?: string }

export function textNode(line: string, style?: string): UiNode {
	return new UiNode("text", { spans: [{ t: line, s: style }], wrap: "none" });
}

function sectionRows(section: Section, width: number): Span[][] {
	return [[{ t: truncate(section.title, width), s: "accent strong" }],
		...section.rows.flatMap(row => wrap(row.text.slice(0, 800), width).map(t => [{ t, s: row.tone }])), []];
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

const helpSections: Section[] = [{ title: "Keyboard", rows: [
	{ text: "← / → or Tab  Change tabs · 1–6  Jump to original tabs" },
	{ text: "c Context · m Memory · h Harness · e Timeline · g Hardware" },
	{ text: "↑ / ↓  Scroll · PgUp / PgDn  Page · Home / End  First / last line" },
	{ text: "7 / 8  Select a project task on Work" },
	{ text: "Timeline: / filter · s scope · w range · j/k select · Enter detail · l related · b back" },
	{ text: "t: selected task history on Work · matching evidence on other pages" },
	{ text: "r  Refresh · Space  Pause or resume · ?  Return · Esc or q  Close" },
] }, { title: "From the main view", rows: [
	{ text: "/research work  Open Work · /jobs  View job logs and controls" },
	{ text: "Alt+A  Agent Hub · /advisor status  Reviewers" },
] }];

const keysByPage = ["1", "2", "3", "4", "5", "6", "c", "m", "h", "e", "g"];
const tabs = PAGES.map((name, index) => ` ${keysByPage[index].toUpperCase()} ${name} `);
const tabsWidth = tabs.reduce((sum, tab) => sum + visibleWidth(tab), 0);

interface PanelOptions {
	release: string;
	shortcut?: string;
	initial: Page;
	help: boolean;
	signal: AbortSignal;
	close: () => void;
	unavailable: () => void;
	read: (page: Page, selected?: string) => Frame;
	refresh: (page: Page, force: boolean) => void;
	taskIds: () => readonly string[];
}

export function createPanel(host: ExtensionUiHost, options: PanelOptions) {
	const page = signal(PAGES.indexOf(options.initial));
	const offset = signal(0);
	const paused = signal(false);
	const showingHelp = signal(options.help);
	const content = signal<Frame>({ note: "Loading local data", sections: [] });
	const query = signal("");
	const draft = signal<string | undefined>(undefined);
	const sessionOnly = signal(false);
	const rangeIndex = signal(2);
	const detail = signal(false);
	const ranges = [HOUR, DAY, 7 * DAY];
	const timelinePage = PAGES.indexOf("Timeline");
	let filtered: Observation[] = [];
	const selection = signal<string | undefined>(undefined);
	let position = 0;
	let backFromTimeline: number | undefined;
	let eventCache: { frame: Frame; query: string; scope: boolean; range: number; rows: Observation[] } | undefined;
	const PAGE_EVENTS = 10;
	let selected: string | undefined;
	let force = true;
	let maxOffset = 0;
	let pageHeight = 1;
	let cachedBody: { sections: Section[]; width: number; rows: Span[][] } | undefined;

	const sample = () => {
		if (options.signal.aborted || (paused() && !force)) return;
		const route = PAGES[page()];
		try {
			options.refresh(route, force);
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

	function setQuery(value: string) {
		query.set(value);
		selection.set(undefined);
		detail.set(false);
		offset.set(0);
	}

	function eventSections(frame: Frame): Section[] {
		const value = query();
		const scope = sessionOnly();
		const range = rangeIndex();
		if (eventCache?.frame !== frame || eventCache.query !== value || eventCache.scope !== scope || eventCache.range !== range) {
			eventCache = { frame, query: value, scope, range,
				rows: filterEvents(frame.events ?? [], { query: value, currentOnly: scope, since: Date.now() - ranges[range] }) };
		}
		filtered = eventCache.rows;
		const selectedId = selection();
		position = Math.max(0, selectedId ? filtered.findIndex(row => row.id === selectedId) : 0);
		const first = Math.floor(position / PAGE_EVENTS) * PAGE_EVENTS;
		const selected = filtered[position];
		const header = `${scope ? "Session tree" : "Project + session"} · ${["1h", "24h", "7d"][range]} · ${filtered.length} matches`;
		const filter = draft();
		const summary: Section = { title: header, rows: [
			{ text: filter === undefined ? `Filter: ${value || "all"}` : `Filter: ${filter}▏`, tone: filter === undefined ? "dim" : "accent" },
			...(frame.coverage ? [{ text: frame.coverage, tone: "dim" as const }] : []),
		] };
		const rows: Row[] = [];
		for (let i = first; i < Math.min(first + PAGE_EVENTS, filtered.length); i++) {
			const entry = filtered[i];
			const time = new Date(entry.at).toISOString().slice(5, 16).replace("T", " ");
			rows.push({ text: `${i === position ? "▸" : " "} ${time}Z · ${entry.kind} · ${entry.label} · ${entry.state}`, tone: i === position ? "accent" : undefined });
		}
		const list = { title: filtered.length ? `Timeline · ${first + 1}–${Math.min(first + PAGE_EVENTS, filtered.length)} of ${filtered.length}` : "Timeline", rows: rows.length ? rows : [{ text: "No matching recorded events in this view." }] };
		if (!selected || !detail()) return [summary, list];
		return [summary, { title: `${selected.kind} · ${selected.label}`, rows: [
			{ text: `State: ${selected.state} · source: ${selected.source} · ${new Date(selected.at).toISOString()}` },
			{ text: `Row: ${selected.id}${selected.session ? ` · session: ${selected.session}` : ""}` },
			{ text: `${selected.agent ? `Agent: ${selected.agent} · ` : ""}${selected.model ? `Model: ${selected.model} · ` : ""}${selected.task ? `Task: ${selected.task} · ` : ""}Link: ${selected.link ?? "not recorded"}` },
			...selected.details.map(text => ({ text })),
		] }, list];
	}

	const node = new UiNode("col", {
		onKey: key => {
			if (key.kind === "release") return true;
			const chord = key.id;
			const input = draft();
			if (input !== undefined) {
				if (chord === "escape") draft.set(undefined);
				else if (chord === "enter") { setQuery(input); draft.set(undefined); }
				else if (chord === "backspace") draft.set(Array.from(input).slice(0, -1).join(""));
				else if (key.text && input.length + key.text.length <= 100 && !/[\p{C}]/u.test(key.text)) draft.set(input + key.text);
				return true;
			}
			if (!showingHelp() && page() === timelinePage) {
				if (chord === "b" && backFromTimeline !== undefined) { selectPage(backFromTimeline); backFromTimeline = undefined; return true; }
				if (chord === "/") { draft.set(query()); offset.set(0); return true; }
				if (chord === "w") { rangeIndex.set((rangeIndex() + 1) % ranges.length); selection.set(undefined); offset.set(0); return true; }
				if (chord === "s") { sessionOnly.set(!sessionOnly()); selection.set(undefined); offset.set(0); return true; }
				if (chord === "j" || chord === "k") {
					const target = Math.max(0, Math.min(filtered.length - 1, position + (chord === "j" ? 1 : -1)));
					selection.set(filtered[target]?.id);
					offset.set(0);
					return true;
				}
				if (chord === "enter" && filtered[position]) { selection.set(filtered[position].id); detail.set(!detail()); offset.set(0); return true; }
				if (chord === "l") {
					const item = filtered[position];
					if (item?.task || item?.link || item?.session) {
						setQuery(item.link ? `link:${item.link}` : item.task ? `task:${item.task}` : `session:${item.session}`);
						if (item.task || item.link) sessionOnly.set(false);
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
			} else if (chord === "t" && page() !== timelinePage) {
				const route = PAGES[page()];
				backFromTimeline = page();
				const task = route === "Work" ? selected ?? options.taskIds()[0] : undefined;
				setQuery(task ? `task:${task}` : route === "Usage" ? "kind:model" : route === "Team" ? "agent:*" :
					route === "Memory" ? "kind:memory" : route === "Harness" ? "kind:harness" : route === "Context" ? "kind:context" : route === "Project" ? "kind:science" : "");
				sessionOnly.set(route === "Context" || route === "Team");
				selectPage(timelinePage);
			} else if (chord === "up" || chord === "down") {
				scroll(Math.min(offset(), maxOffset) + (chord === "up" ? -1 : 1));
			} else if (chord === "pageUp" || chord === "pageDown") {
				scroll(Math.min(offset(), maxOffset) + (chord === "pageUp" ? -pageHeight : pageHeight));
			} else if (chord === "home" || chord === "end") {
				scroll(chord === "home" ? 0 : maxOffset);
			} else if ((chord === "7" || chord === "8") && PAGES[page()] === "Work" && !showingHelp()) {
				const ids = options.taskIds();
				if (ids.length) {
					const current = Math.max(0, selected === undefined ? 0 : ids.indexOf(selected));
					const step = chord === "8" ? 1 : ids.length - 1;
					selected = ids[(current + step) % ids.length];
					offset.set(0);
					refresh();
				}
			}
			return true;
		},
		onPaste: () => true,
		children: () => {
			const { columns, rows } = host.size();
			const inset = columns >= 40 ? "  " : "";
			const width = Math.max(1, columns - 2 * inset.length);
			if (rows <= 1) return [textNode(truncate("Esc close", width), "accent")];
			const frame = content();
			const active = page();
			const helpOpen = showingHelp();
			const sections = helpOpen ? helpSections : active === timelinePage ? eventSections(frame) : frame.sections;
			if (cachedBody?.sections !== sections || cachedBody.width !== width) {
				cachedBody = { sections, width, rows: bodyRows(sections, width) };
			}
			const body = cachedBody.rows;
			const separators = rows >= 8;
			const showTabs = rows >= 3;
			pageHeight = Math.max(0, rows - 2 - Number(showTabs) - (separators ? 2 : 0));
			maxOffset = Math.max(0, body.length - pageHeight);
			const start = Math.min(offset(), maxOffset);
			const title = width >= 36 ? "RESEARCH ULTRA  /  CONTROL CENTER" : "CONTROL CENTER";
			const status = `v${options.release} · ${paused() ? "PAUSED" : frame.note}`;
			const statusGap = width - visibleWidth(title) - visibleWidth(status);
			const titleRow: Span[] = [{ t: truncate(title, width), s: "accent strong" }];
			if (statusGap >= 2) titleRow.push({ t: " ".repeat(statusGap) }, { t: status, s: paused() ? "warning strong" : "dim" });
			const tabRow = helpOpen ? [{ t: truncate(" Help · ? to return ", width), s: "accent strong inverse" }]
				: tabsWidth <= width ? tabs.map((t, i) => ({ t, s: i === active ? "accent strong inverse" : "dim" }))
					: [{ t: truncate(` ‹ ${keysByPage[active].toUpperCase()} ${PAGES[active]} ${active + 1}/${PAGES.length} › `, width), s: "accent strong inverse" }];
			const closeHint = options.shortcut ? "Esc/q or Alt+X close" : "Esc/q close";
			const keys = `${closeHint}  ·  ←→ tabs  ·  ↑↓ scroll  ·  ? help`;
			const hint = visibleWidth(keys) <= width ? keys : "Esc close · ←→ tabs · ? help";
			const range = maxOffset ? `${start + 1}–${Math.min(start + pageHeight, body.length)}/${body.length}` : "";
			const rangeGap = width - visibleWidth(hint) - range.length;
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
