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
		...section.rows.flatMap(row => wrap(row.text, width).map(t => [{ t, s: row.tone }])), []];
}

function bodyRows(sections: Section[], width: number, height: number): Span[][] {
	if (width < 98 || sections.length < 2 || height < 16) {
		return sections.flatMap(section => sectionRows(section, width));
	}
	const gap = 4;
	const leftWidth = Math.floor((width - gap) / 2);
	const rightWidth = width - gap - leftWidth;
	const left: Span[][] = [];
	const right: Span[][] = [];
	for (const section of sections) {
		const [lane, laneWidth] = left.length <= right.length ? [left, leftWidth] : [right, rightWidth];
		lane.push(...sectionRows(section, laneWidth));
	}
	return Array.from({ length: Math.max(left.length, right.length) }, (_, index) => {
		const a = left[index] ?? [];
		const used = a.reduce((size, span) => size + visibleWidth(span.t), 0);
		return [...a, { t: " ".repeat(Math.max(0, leftWidth + gap - used)) }, ...(right[index] ?? [])];
	});
}

const help: Section[] = [{ title: "Keyboard", rows: [
	{ text: "1–6  Open a tab    ← → or Tab  Change tabs" },
	{ text: "↑ ↓ or j k  Scroll    PgUp PgDn  Move a viewport" },
	{ text: "r  Refresh local sources    Space  Pause or resume updates" },
	{ text: "?  Toggle help    Esc or q  Close    Alt+X  Close" },
] }, { title: "Open native details after closing", rows: [
	{ text: "Alt+A  Agent Hub    /hub  Activity    /advisor status  Reviewers" },
	{ text: "/context  Context breakdown    /jobs  Background jobs" },
	{ text: "/research  Reopen this panel" },
] }];

interface PanelOptions {
	version: string;
	heading: string;
	shortcut?: string;
	read: (page: Page) => Frame;
	refresh: (page: Page, force: boolean) => void;
	close: () => void;
}

export function createPanel(host: ExtensionUiHost, options: PanelOptions) {
	const page = signal(0);
	const offset = signal(0);
	const paused = signal(false);
	const showingHelp = signal(false);
	const content = signal(options.read("Overview"));
	let maxOffset = 0;
	let pageHeight = 1;

	const sample = (force: boolean) => {
		if (paused() && !force) return;
		const route = PAGES[page()];
		options.refresh(route, force);
		content.set(options.read(route));
	};

	const node = new UiNode("col", {
		onKey: key => {
			if (key.kind === "release") return true;
			const chord = key.id;
			if (chord === "escape" || chord === "q" || chord === options.shortcut) {
				if (showingHelp() && chord === "escape") { showingHelp.set(false); offset.set(0); }
				else options.close();
				return true;
			}
			if (chord === "?") { showingHelp.set(!showingHelp()); offset.set(0); return true; }
			if (chord === "space") { paused.set(!paused()); if (!paused()) sample(true); return true; }
			if (chord === "r") { sample(true); return true; }
			const next = /^[1-6]$/.test(chord) ? Number(chord) - 1
				: chord === "right" || chord === "tab" ? (page() + 1) % PAGES.length
				: chord === "left" || chord === "shift+tab" ? (page() + PAGES.length - 1) % PAGES.length : undefined;
			if (next !== undefined) {
				page.set(next);
				offset.set(0);
				showingHelp.set(false);
				sample(true);
				return true;
			}
			const scroll = chord === "down" || chord === "j" ? 1 : chord === "up" || chord === "k" ? -1
				: chord === "pagedown" ? pageHeight : chord === "pageup" ? -pageHeight : 0;
			if (scroll) offset.set(Math.max(0, Math.min(maxOffset, offset() + scroll)));
			// This full-screen view owns keys until it closes. They never reach the composer.
			return true;
		},
		onPaste: () => true,
		children: () => {
			const { columns, rows } = host.size();
			const width = Math.max(1, columns - 4);
			const active = PAGES[page()];
			const tabs = PAGES.map((name, index) => ({ t: ` ${index + 1} ${name} `,
				s: name === active ? "accent strong inverse" : "dim" }));
			const tabRow = tabs.reduce((n, tab) => n + visibleWidth(tab.t), 0) <= width ? tabs
				: [{ t: truncate(` ${page() + 1}/${PAGES.length} ${active}  ← → tabs`, width), s: "accent strong" }];
			const frame = content();
			const annex = showingHelp() ? help : frame.sections;
			const body = bodyRows(annex, width, rows);
			pageHeight = Math.max(1, rows - 7);
			maxOffset = Math.max(0, body.length - pageHeight);
			const start = Math.min(offset(), maxOffset);
			const info = `${active.toUpperCase()}  ·  v${options.version}  ·  ${paused() ? "PAUSED" : frame.note}`;
			const scrollHint = maxOffset > 0 ? `  ${start + 1}–${Math.min(start + pageHeight, body.length)}/${body.length}` : "";
			const hint = width >= 58 ? `1–6 tabs  ↑↓ scroll  r refresh  Space pause  ? help  Esc close${scrollHint}`
				: `←→ tabs  ? help  Esc close${scrollHint}`;
			const visible = [[{ t: truncate(`[RU]  RESEARCH ULTRA  /  ${options.heading}`, width), s: "accent strong" }],
				[{ t: truncate(info, width), s: paused() ? "warning strong" : "dim" }], tabRow,
				[{ t: "─".repeat(width), s: "dim" }], ...body.slice(start, start + pageHeight), [],
				[{ t: truncate(hint, width), s: "dim" }]];
			return visible.map(spans => new UiNode("text", { spans: [{ t: "  " }, ...spans], wrap: "none" }));
		},
	});
	return { node, sample };
}
