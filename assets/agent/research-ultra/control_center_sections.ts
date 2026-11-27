import { cacheShare, type Source } from "./control_center_data";
import { DAY, type IndexedRequest, type Observation, type RequestIndex } from "./control_center_observation";
import type { Row, Section } from "./control_center_view";

const GLYPHS = "▁▂▃▄▅▆▇█";
const number = new Intl.NumberFormat("en-US", { maximumFractionDigits: 1 });

export function block(title: string, values: readonly (string | Row)[]): Section {
	return { title, rows: values.map(value => typeof value === "string" ? { text: value } : value) };
}

export function sourceState(source: Source<unknown> | undefined) {
	return !source ? "pending" : source.state === "unset" ? "not found / not configured" : source.state;
}

interface Group {
	n: number; bad: number; input: number; read: number; write: number; out: number; total: number;
	price: number; priced: number; latency: number[]; output: number; generationMs: number;
}

export function indexSections(index: Source<RequestIndex> | undefined, now: number): Section[] {
	if (index?.state !== "ready") return [block("Scoped model index", [`Source ${sourceState(index)} · no session index attribution available.`])];
	const { requests, capped } = index.value;
	const groups = new Map<string, Group>();
	const days = new Map<string, { count: number; input: number; read: number; write: number }[]>();
	const end = Math.floor(now / DAY);
	let tree = 0;
	for (const row of requests) {
		if (row.current) tree++;
		const lane = !row.purpose || row.purpose === "discarded-turn" ? row.lane : `auxiliary (${row.lane})`;
		const label = row.model ?? "Other";
		const key = `${lane} · ${label}`;
		let group = groups.get(key);
		if (!group) groups.set(key, group = { n: 0, bad: 0, input: 0, read: 0, write: 0, out: 0, total: 0,
			price: 0, priced: 0, latency: [], output: 0, generationMs: 0 });
		group.n++;
		if (row.stop === "error" || row.stop === "aborted" || row.stop === "cancelled") group.bad++;
		group.input += row.input ?? 0; group.read += row.read ?? 0; group.write += row.write ?? 0; group.out += row.output ?? 0;
		group.total += row.total ?? 0;
		if (row.estimate !== undefined) { group.priced++; group.price += row.estimate; }
		if (row.ttft !== undefined && row.ttft > 0) group.latency.push(row.ttft);
		if (row.ttft !== undefined && row.duration !== undefined && row.duration > row.ttft) {
			group.output += row.output ?? 0;
			group.generationMs += row.duration - row.ttft;
		}
		const day = Math.floor(row.at / DAY) - end + 6;
		if (day < 0 || day > 6) continue;
		let values = days.get(label);
		if (!values) days.set(label, values = Array.from({ length: 7 }, () => ({ count: 0, input: 0, read: 0, write: 0 })));
		const value = values[day]!;
		value.count++; value.input += row.input ?? 0; value.read += row.read ?? 0; value.write += row.write ?? 0;
	}
	const sections = [block("Scoped model index · last 7 days", [
		`${requests.length} indexed rows in the project bucket · ${tree} attributed to this session tree`,
		capped ? "Newest 2,048 rows only; totals and filters are partial." : "Native index may lag, deduplicate forks or omit provider attempts.",
		"Indexed estimates do not reconcile the gateway bill. Live primary counters are separate.",
	])];
	const trends = [];
	for (const [label, values] of days) {
		const activity = values.map(v => v.count).join(" / ");
		const cache = values.map(v => {
			const share = cacheShare(v.input, v.read, v.write);
			return share === undefined ? "·" : GLYPHS[Math.round(share * 7)];
		}).join("");
		trends.push(`${label}  ${cache}  ·  rows ${activity}`);
	}
	if (trends.length) sections.push(block("Request history · 7 UTC days", trends));
	for (const [name, g] of [...groups].sort(([a], [b]) => a.localeCompare(b))) {
		const ratio = cacheShare(g.input, g.read, g.write);
		g.latency.sort((a, b) => a - b);
		const p50 = g.latency[Math.ceil(g.latency.length * .50) - 1];
		const p95 = g.latency[Math.ceil(g.latency.length * .95) - 1];
		sections.push(block(name, [
			`${g.n} rows · ${g.bad} error/abort · ${number.format(g.total)} provider total tokens`,
			`in ${number.format(g.input)} · read ${number.format(g.read)} · write ${number.format(g.write)} · out ${number.format(g.out)}`,
			`Prompt read ${ratio === undefined ? "—" : (ratio * 100).toFixed(1) + "%"} · TTFT ${p50 ?? "—"}/${p95 ?? "—"} ms p50/p95`,
			`Generation ${g.generationMs ? number.format(1000 * g.output / g.generationMs) : "—"} tok/s · OMP estimate ${g.priced ? "$" + g.price.toFixed(5) : "—"} (${g.priced}/${g.n} priced)`,
		]));
	}
	return sections;
}

export function observedRows(events: readonly Observation[], maximum: number) {
	return events.filter(event => Number.isFinite(event.at) && event.at >= 0 && event.at <= 8.64e15).sort((a, b) => b.at - a.at).slice(0, maximum).map(event => {
		const day = new Date(event.at).toISOString().slice(5, 16).replace("T", " ");
		return `${day}Z · ${event.label} · ${event.state}`;
	});
}

export function modelRows(requests: readonly IndexedRequest[], session: string) {
	let count = 0, output = 0;
	for (const row of requests) if (row.session === session) { count++; output += row.output ?? 0; }
	return count ? ` · ${count} indexed · ${number.format(output)} out` : "";
}
