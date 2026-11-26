import type { ExtensionUiHost } from "@oh-my-pi/pi-coding-agent";
import { signal, UiNode } from "@oh-my-pi/pi-tui";
import { truncate, visibleWidth, wrap } from "@oh-my-pi/pi-tui/text/width";

export const PAGES = ["Overview", "Team", "Usage", "Work", "Project", "Health"] as const;
export type Page = (typeof PAGES)[number];
export type Tone = "accent" | "success" | "warning" | "error" | "dim";
export interface Row { text: string; tone?: Tone }
export interface Section { title: string; rows: Row[] }
export interface Frame { note: string; sections: Section[] }
export const CONTROL_KEYS = { "alt+1": true, "alt+2": true, "alt+3": true, "alt+4": true, "alt+5": true, "alt+6": true,
	"alt+,": true, "alt+.": true, "alt+0": true, "alt+7": true, "alt+8": true, "alt+9": true, "alt+space": true } as const;

interface Span { t: string; s?: string }

export function textNode(line: string, style?: string): UiNode {
	return new UiNode("text", { spans: [{ t: line, s: style }], wrap: "none" });
}

function sectionRows(section: Section, width: number): Span[][] {
	return [[{ t: truncate(section.title, width), s: "accent strong" }],
		...section.rows.flatMap(row => wrap(row.text.slice(0, 800), width).map(t => [{ t, s: row.tone }])), []];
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
	for (const [index, section] of sections.entries()) {
		const [lane, laneWidth] = index % 2 === 0 ? [left, leftWidth] : [right, rightWidth];
		lane.push(...sectionRows(section, laneWidth));
	}
	return Array.from({ length: Math.max(left.length, right.length) }, (_, index) => {
		const a = left[index] ?? [];
		const used = a.reduce((size, span) => size + visibleWidth(span.t), 0);
		return [...a, { t: " ".repeat(Math.max(0, leftWidth + gap - used)) }, ...(right[index] ?? [])];
	});
}

const help: Section[] = [{ title: "Keyboard · composer stays usable", rows: [
	{ text: "Ctrl+←/→ with an empty draft or Alt+1–6  Tabs" },
	{ text: "Alt+Comma/Period  Scroll    Alt+7/8  Select a task" },
	{ text: "Alt+9  Refresh    Alt+Space  Pause    Alt+0  Help" },
	{ text: "Esc keeps OMP's native behavior. Alt+X closes without touching your draft." },
] }, { title: "Commands / native details", rows: [
	{ text: "/research work|overview|team|usage|project|health" },
	{ text: "/research close   ·   Alt+A Agent Hub   ·   /jobs native jobs" },
] }];

interface PanelOptions {
	shortcut: string;
	initial: Page;
	read: (page: Page, selected?: string) => Frame;
	refresh: (page: Page, force: boolean) => void;
	taskIds: () => readonly string[];
}

export interface Panel {
	node: UiNode;
	key: (chord: string) => boolean;
	sample: () => void;
	selectPage: (route: Page) => void;
}

export function createPanel(host: ExtensionUiHost, options: PanelOptions): Panel {
	const page = signal(PAGES.indexOf(options.initial));
	const offset = signal(0);
	const paused = signal(false);
	const showingHelp = signal(false);
	const content = signal<Frame>({ note: "Loading local data", sections: [] });
	let selected: string | undefined;
	let dirty = true;
	let force = true;
	let maxOffset = 0;
	let pageHeight = 1;
	let cachedBody: { frame: Frame; width: number; roomy: boolean; help: boolean; rows: Span[][] } | undefined;

	const selectPage = (route: Page) => {
		page.set(PAGES.indexOf(route)); offset.set(0); showingHelp.set(false); dirty = force = true;
	};
	const sample = () => {
		if (paused() && !dirty) return;
		const route = PAGES[page()];
		options.refresh(route, force);
		content.set(options.read(route, selected));
		dirty = force = false;
	};
	const key = (chord: string) => {
		if (chord === "alt+0") { showingHelp.set(!showingHelp()); offset.set(0); }
		else if (chord === "alt+space") { paused.set(!paused()); dirty = !paused(); }
		else if (chord === "alt+9") dirty = force = true;
		else if (chord === "ctrl+left" || chord === "ctrl+right") {
			const step = chord === "ctrl+right" ? 1 : PAGES.length - 1;
			selectPage(PAGES[(page() + step) % PAGES.length]);
		} else if (/^alt\+[1-6]$/.test(chord)) selectPage(PAGES[Number(chord.at(-1)) - 1]);
		else if (chord === "alt+," || chord === "alt+.") {
			offset.set(Math.max(0, Math.min(maxOffset, offset() + (chord === "alt+." ? 2 : -2))));
		} else if ((chord === "alt+7" || chord === "alt+8") && PAGES[page()] === "Work") {
			const ids = options.taskIds();
			if (ids.length) {
				const i = selected ? ids.indexOf(selected) : 0;
				selected = ids[(i + (chord === "alt+8" ? 1 : ids.length - 1)) % ids.length];
				dirty = true; offset.set(0);
			}
		} else return false;
		return true;
	};

	const node = new UiNode("col", {
		children: () => {
			const { columns, rows } = host.size();
			const width = Math.max(1, columns - 4);
			if (columns < 32 || rows < 12) return [textNode(truncate(`RU · ${options.shortcut} closes`, Math.max(1, columns)), "accent")];
			const active = PAGES[page()];
			const tabs = PAGES.map((name, index) => ({ t: ` ${index + 1} ${name} `,
				s: name === active ? "accent strong inverse" : "dim" }));
			const tabRow = tabs.reduce((n, tab) => n + visibleWidth(tab.t), 0) <= width ? tabs
				: [{ t: truncate(` Alt+${page() + 1} · ${active}`, width), s: "accent strong" }];
			const frame = content();
			const helpOpen = showingHelp();
			const roomy = rows >= 24;
			if (cachedBody?.frame !== frame || cachedBody.width !== width || cachedBody.roomy !== roomy || cachedBody.help !== helpOpen) {
				cachedBody = { frame, width, roomy, help: helpOpen, rows: bodyRows(helpOpen ? help : frame.sections, width, roomy ? 24 : 12) };
			}
			const body = cachedBody.rows;
			pageHeight = Math.max(1, Math.min(22, rows - 12));
			maxOffset = Math.max(0, body.length - pageHeight);
			const start = Math.min(offset(), maxOffset);
			const scrolling = maxOffset ? `  ${start + 1}–${Math.min(start + pageHeight, body.length)}/${body.length}` : "";
			const header = `${helpOpen ? "HELP" : active.toUpperCase()}  ·  ${paused() ? "PAUSED" : frame.note}`;
			const hint = `${options.shortcut} close · Ctrl+←/→ (empty) or Alt+1–6 tabs · Alt+,/. scroll · Alt+0 help${scrolling}`;
			const visible = [[{ t: truncate(`RESEARCH ULTRA  /  CONTROL CENTER`, width), s: "accent strong" }],
				[{ t: truncate(header, width), s: paused() ? "warning strong" : "dim" }], tabRow,
				...body.slice(start, start + pageHeight), [{ t: truncate(hint, width), s: "dim" }]];
			return visible.map(spans => new UiNode("text", { spans: [{ t: "  " }, ...spans], wrap: "none" }));
		},
	});
	return { node, key, sample, selectPage };
}
