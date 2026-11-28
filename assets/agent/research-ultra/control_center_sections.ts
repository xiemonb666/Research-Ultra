import { cacheShare, type Source } from "./control_center_data";
import { eventText, term, tr } from "./control_center_i18n";
import { DAY, type IndexedRequest, type Observation, type RequestIndex } from "./control_center_observation";
import type { Row, Section } from "./control_center_view";

const GLYPHS = "▁▂▃▄▅▆▇█";
const number = new Intl.NumberFormat("en-US", { maximumFractionDigits: 1 });

export function block(title: string, values: readonly (string | Row)[]): Section {
	return { title, rows: values.map(value => typeof value === "string" ? { text: value } : value) };
}

export function sourceState(source: Source<unknown> | undefined) {
	return !source ? term("pending") : source.state === "unset" ? tr("not found / not configured") : term(source.state);
}

interface Counter { sum: number; measured: number }
interface Prompt { input: number; read: number; write: number; measured: number }
interface Day extends Prompt { count: number }
interface Group {
	title: string;
	n: number; bad: number; input: Counter; read: Counter; write: Counter; out: Counter; total: Counter; prompt: Prompt;
	price: number; priced: number; latency: number[]; output: number; generationMs: number;
}

const emptyCounter = (): Counter => ({ sum: 0, measured: 0 });

function add(counter: Counter, value: number | undefined) {
	if (value === undefined) return;
	counter.sum += value;
	counter.measured++;
}

function addPrompt(prompt: Prompt, input: number, read: number, write: number) {
	prompt.input += input;
	prompt.read += read;
	prompt.write += write;
	prompt.measured++;
}

function formatPartial(value: string, partial: boolean) {
	return partial ? tr`${value} (partial)` : value;
}

function formatCounter(counter: Counter, rows: number) {
	return counter.measured ? formatPartial(number.format(counter.sum), counter.measured < rows) : "—";
}

export function indexSections(index: Source<RequestIndex> | undefined, now: number): Section[] {
	if (index?.state !== "ready") return [block(tr("Scoped model index"), [tr`Source ${sourceState(index)} · no session index attribution available.`])];
	const { requests, capped } = index.value;
	const groups = new Map<string, Group>();
	const days = new Map<string, Day[]>();
	const end = Math.floor(now / DAY);
	let tree = 0;
	for (const row of requests) {
		if (row.current) tree++;
		const handoff = row.purpose === "compaction:handoff";
		const auxiliary = !handoff && row.purpose && row.purpose !== "discarded-turn";
		const lane = handoff ? "Handoff" : auxiliary ? `auxiliary (${row.lane})` : row.lane;
		const label = row.model ?? "Other";
		const key = `${lane} · ${label}`;
		let group = groups.get(key);
		if (!group) {
			const laneName = handoff ? tr("Handoff") : auxiliary ? tr`auxiliary (${term(row.lane)})` : term(row.lane);
			groups.set(key, group = { title: `${laneName} · ${row.model ?? tr("Other")}`, n: 0, bad: 0,
				input: emptyCounter(), read: emptyCounter(), write: emptyCounter(), out: emptyCounter(), total: emptyCounter(),
				prompt: { input: 0, read: 0, write: 0, measured: 0 }, price: 0, priced: 0, latency: [], output: 0, generationMs: 0 });
		}
		group.n++;
		if (row.stop === "error" || row.stop === "aborted" || row.stop === "cancelled") group.bad++;
		const { input, read, write, output } = row;
		add(group.input, input); add(group.read, read); add(group.write, write); add(group.out, output); add(group.total, row.total);
		const measuredPrompt = input !== undefined && read !== undefined && write !== undefined;
		if (measuredPrompt) addPrompt(group.prompt, input, read, write);
		if (row.estimate !== undefined) { group.priced++; group.price += row.estimate; }
		if (row.ttft !== undefined && row.ttft > 0) group.latency.push(row.ttft);
		if (output !== undefined && row.ttft !== undefined && row.duration !== undefined && row.duration > row.ttft) {
			group.output += output;
			group.generationMs += row.duration - row.ttft;
		}
		const day = Math.floor(row.at / DAY) - end + 6;
		if (day < 0 || day > 6) continue;
		let values = days.get(label);
		if (!values) days.set(label, values = Array.from({ length: 7 }, () => ({ count: 0, input: 0, read: 0, write: 0, measured: 0 })));
		const value = values[day]!;
		value.count++;
		if (measuredPrompt) addPrompt(value, input, read, write);
	}
	const sections = [block(tr("Scoped model index · last 7 days"), [
		tr`${requests.length} indexed rows in the project bucket · ${tree} attributed to this session tree`,
		capped ? tr("Newest 2,048 rows only; totals and filters are partial.") : tr("Native index may lag, deduplicate forks or omit provider attempts."),
		tr("Indexed estimates do not reconcile the gateway bill. Live primary counters are separate."),
	])];
	const trends = [];
	for (const [label, values] of days) {
		const activity = values.map(v => v.count).join(" / ");
		// A partial day has no comparable daily cache share.
		const cache = values.map(v => {
			const share = v.measured === v.count ? cacheShare(v.input, v.read, v.write) : undefined;
			return share === undefined ? "·" : GLYPHS[Math.round(share * 7)];
		}).join("");
		trends.push(tr`${label === "Other" ? tr("Other") : label}  ${cache}  ·  rows ${activity}`);
	}
	if (trends.length) sections.push(block(tr("Request history · 7 UTC days"), trends));
	for (const [, g] of [...groups].sort(([a], [b]) => a.localeCompare(b))) {
		const { input, read, write, measured } = g.prompt;
		const ratio = cacheShare(input, read, write);
		const share = ratio === undefined ? "—" : formatPartial((ratio * 100).toFixed(1) + "%", measured < g.n);
		const generation = g.generationMs ? formatPartial(number.format(1000 * g.output / g.generationMs), g.out.measured < g.n) : "—";
		g.latency.sort((a, b) => a - b);
		const p50 = g.latency[Math.ceil(g.latency.length * .50) - 1];
		const p95 = g.latency[Math.ceil(g.latency.length * .95) - 1];
		sections.push(block(g.title, [
			tr`${g.n} rows · ${g.bad} error/abort · ${formatCounter(g.total, g.n)} provider total tokens`,
			tr`in ${formatCounter(g.input, g.n)} · read ${formatCounter(g.read, g.n)} · write ${formatCounter(g.write, g.n)} · out ${formatCounter(g.out, g.n)}`,
			tr`Prompt read ${share} · TTFT ${p50 ?? "—"}/${p95 ?? "—"} ms p50/p95`,
			tr`Generation ${generation} tok/s · OMP estimate ${g.priced ? "$" + g.price.toFixed(5) : "—"} (${g.priced}/${g.n} priced)`,
		]));
	}
	return sections;
}

export function observedRows(events: readonly Observation[], maximum: number) {
	return events.filter(event => Number.isFinite(event.at) && event.at >= 0 && event.at <= 8.64e15).sort((a, b) => b.at - a.at).slice(0, maximum).map(event => {
		const day = new Date(event.at).toISOString().slice(5, 16).replace("T", " ");
		const label = event.label === event.task ? event.label : eventText(event.label);
		return `${day}Z · ${label} · ${term(event.state)}`;
	});
}

export function modelRows(requests: readonly IndexedRequest[], session: string) {
	let count = 0;
	const output = emptyCounter();
	for (const row of requests) if (row.session === session) { count++; add(output, row.output); }
	return count ? tr` · ${count} indexed · ${formatCounter(output, count)} out` : "";
}
