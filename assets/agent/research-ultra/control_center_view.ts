import type { ExtensionUiHost } from "@oh-my-pi/pi-coding-agent";
import { signal, UiNode } from "@oh-my-pi/pi-tui";
import { truncate, visibleWidth, wrap } from "@oh-my-pi/pi-tui/text/width";

export const PAGES = ["Overview", "Team", "Usage", "Work", "Project", "Health"] as const;
export type Page = (typeof PAGES)[number];
export type Tone = "accent" | "success" | "warning" | "error" | "dim";
export interface Row { text: string; tone?: Tone }
export interface Section { title: string; rows: Row[] }
export interface Frame { note: string; sections: Section[] }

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
	{ text: "← / → or Tab  Change tabs · 1–6  Jump to a tab" },
	{ text: "↑ / ↓  Scroll · PgUp / PgDn  Page · Home / End  First / last line" },
	{ text: "7 / 8  Select a project task on Work" },
	{ text: "r  Refresh · Space  Pause or resume · ?  Return · Esc or q  Close" },
] }, { title: "From the main view", rows: [
	{ text: "/research work  Open Work · /jobs  View job logs and controls" },
	{ text: "Alt+A  Agent Hub · /advisor status  Reviewers" },
] }];

const tabs = PAGES.map((name, index) => ` ${index + 1} ${name} `);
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

	const node = new UiNode("col", {
		onKey: key => {
			if (key.kind === "release") return true;
			const chord = key.id;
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
			} else if (/^[1-6]$/.test(chord)) {
				selectPage(Number(chord) - 1);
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
			const sections = helpOpen ? helpSections : frame.sections;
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
					: [{ t: truncate(` ${active + 1}/${PAGES.length} ${PAGES[active]} `, width), s: "accent strong inverse" }];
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
