import { createHash } from "node:crypto";
import { lstat, open, opendir, realpath } from "node:fs/promises";
import { isAbsolute, join, relative, resolve, sep } from "node:path";
import { nonnegative, type Source, withReadOnlyDb } from "./control_center_data";
import { alias, dateMs, object, token, type Observation } from "./control_center_observation";

const MAX_JSON = 65_536;
const RECEIPT_LIMIT = 48;
const LAB_LIMIT = 32;
const digest = /^[a-f0-9]{64}$/;
const choices = ["goal", "phase", "hypothesis", "alternative", "experiment", "negative", "obligation", "assessment", "decision", "transfer"];
const suppliedStates = ["open", "active", "blocked", "recorded", "rejected", "accepted", "withdrawn"];

async function checkedLocal(root: string, path: string) {
	const target = resolve(root, path);
	const rel = relative(root, target);
	if (!rel || isAbsolute(rel) || rel === ".." || rel.startsWith(`..${sep}`) || await realpath(target) !== target) {
		throw new Error("outside project or redirected");
	}
	return target;
}

async function readJson(path: string) {
	const first = await lstat(path);
	if (!first.isFile() || first.size > MAX_JSON) throw new Error("unsupported evidence source");
	const file = await open(path, "r");
	try {
		const bytes = Buffer.alloc(first.size + 1);
		const { bytesRead } = await file.read(bytes);
		if (bytesRead !== first.size) throw new Error("evidence changed");
		return { data: object(JSON.parse(bytes.toString("utf8", 0, bytesRead))), bytes: bytes.subarray(0, bytesRead), at: first.mtimeMs };
	} finally { await file.close(); }
}

export interface ProjectEvidence {
	stateModified?: number;
	indexState: "missing" | "ready" | "partial" | "unavailable";
	receipts: number;
	capped: boolean;
	events: Observation[];
}

// The conventional scan never explores arbitrary SQLite, candidate, or evaluator directories.
export async function projectEvidence(cwd: string): Promise<Source<ProjectEvidence>> {
	try {
		const root = await realpath(cwd);
		const data: ProjectEvidence = { indexState: "missing", receipts: 0, capped: false, events: [] };
		const state = await checkedLocal(root, "research/STATE.md").then(path => lstat(path)).catch(() => undefined);
		if (state?.isFile()) {
			data.stateModified = state.mtimeMs;
			data.events.push({ id: "handoff", at: state.mtimeMs, kind: "science", source: "project", label: "Research handoff",
				state: "file updated", details: ["Locator: research/STATE.md", "File timestamp only; it is not a decision or acceptance event."] });
		}
		let declared: Record<string, unknown> | undefined;
		const index = join(root, "research", "observability.json");
		try {
			declared = (await readJson(await checkedLocal(root, index))).data;
			if (declared?.schema !== 1 || !Array.isArray(declared.evidence)) throw new Error("unsupported evidence index");
			data.indexState = declared.evidence.length > 64 ? "partial" : "ready";
			const ids = new Set<string>();
			for (const value of declared.evidence.slice(0, 64)) {
				const item = object(value);
				const id = token(item?.id);
				const kind = token(item?.kind);
				const status = token(item?.state);
				const at = dateMs(item?.at);
				if (!id || !kind || !status || !at || !choices.includes(kind) || !suppliedStates.includes(status) || ids.has(id)) {
					data.indexState = "partial";
					continue;
				}
				ids.add(id);
				const task = token(item?.task);
				// Details are locators only. No raw notes or evidence bodies are transmitted to the TUI.
				const locator = typeof item?.path === "string" && /^research\/[a-z0-9_.\/-]{1,150}$/i.test(item.path)
					&& item.path.split("/").slice(1).every(part => part && part !== "." && part !== "..") ? item.path : undefined;
				const linked = locator ? await checkedLocal(root, locator).then(path => lstat(path)).catch(() => undefined) : undefined;
				data.events.push({ id: `sci:${id}`, at, kind: "science", source: "project", label: `${kind} · ${id}`, state: status, task,
					details: ["Operator-declared research metadata; not independently verified.",
						...(locator ? [`${linked?.isFile() ? "Locator" : "Unavailable locator"}: ${locator}`] : [])] });
			}
		} catch (error) {
			if ((error as NodeJS.ErrnoException).code !== "ENOENT") data.indexState = "unavailable";
		}
		const runs = ["receipts", "research/receipts"];
		const research = await checkedLocal(root, "research").then(path => opendir(path)).catch(() => undefined);
		if (research) {
			let scanned = 0;
			for await (const dir of research) {
				if (++scanned > 256 || runs.length >= 14) { data.capped = true; break; }
				if (dir.isDirectory() && /^e[0-9][\w.-]{0,60}$/i.test(dir.name)) runs.push(`research/${dir.name}/runs`);
			}
		}
		outer: for (const runRoot of runs) {
			const directory = await checkedLocal(root, runRoot).then(path => opendir(path)).catch(() => undefined);
			if (!directory) continue;
			let scanned = 0;
			for await (const entry of directory) {
				if (data.receipts >= RECEIPT_LIMIT) { data.capped = true; break outer; }
				if (++scanned > 128) { data.capped = true; break; }
				if (!entry.isDirectory() || !/^[a-z0-9][\w.-]{0,80}$/i.test(entry.name)) continue;
				const ref = `${runRoot}/${entry.name}`;
				try {
					const spec = await readJson(await checkedLocal(root, `${ref}/spec.json`));
					if (spec.data?.schema !== 1 || spec.data.id !== entry.name) continue;
					data.receipts++;
					const result = await readJson(await checkedLocal(root, `${ref}/result.json`)).catch(() => undefined);
					const record = result?.data;
					const declaredSeal = record?.spec_sha256;
					const bound = record !== undefined && record.id === spec.data.id && typeof spec.data.head === "string" && spec.data.head.length > 0
						&& record.head === spec.data.head && Number.isSafeInteger(spec.data.seed) && record.seed === spec.data.seed;
					const sealOk = typeof declaredSeal === "string" && digest.test(declaredSeal) && createHash("sha256").update(spec.bytes).digest("hex") === declaredSeal;
					const status = !record ? "incomplete" : !bound ? "binding mismatch" : declaredSeal && !sealOk ? "seal mismatch"
						: ["succeeded", "failed", "timed_out", "timeout", "invalid_evidence", "launch_failed"].includes(record.status as string) ? String(record.status) : "unknown";
					data.events.push({ id: alias("receipt", ref), at: result?.at ?? spec.at, kind: "science", source: "receipt",
						label: `Runner receipt · ${entry.name}`, state: status, details: [`Locator: ${ref}`,
							`Spec ${sealOk ? "seal matched" : "not verified"} · artifact bytes and scientific acceptance not checked`,
							`Reported elapsed ${nonnegative(record?.elapsed_seconds) ?? "—"} s · artifacts ${Object.keys(object(record?.artifacts) ?? {}).length}`] });
				} catch { /* No trusted receipt metadata at this location. */ }
			}
		}
		return { state: "ready", value: data };
	} catch { return { state: "unavailable" }; }
}

export interface LabEvidence {
	selection: "explicit" | "project development";
	stable: { model: string; revision: number }[];
	recent: number;
	capped: boolean;
	events: Observation[];
}
interface ContrastRow { id: string; model: string; baseline: string; candidates: string; status: string; cases: number; repeats: number; revision: number; at: number; report: string | null }
const labModels = ["sol", "astra"];
const labStatuses = ["running", "incomplete", "complete"];
const armStates = ["completed", "no_completion", "unexpected_route", "incomplete_trace", "unexpected_tool_trace", "trace_limit", "timeout", "launch_failed"];
const earlyAssessmentDecisions = ["unverified_cost_coverage", "unverified_rollout_link", "unverified_exact_charges",
	"unverified_billed_route", "different_billed_route", "unverified_token_coverage", "unverified_answer_or_time_coverage"];
const noAcceptedDecision = "no_accepted_deliverable_in_at_least_one_arm";

function assessmentAxis(raw: unknown, slot: number, correct: number, accepted: number) {
	const axis = object(raw);
	if (!axis || axis.slot !== slot || axis.correct_cases !== correct || axis.accepted_deliverables !== accepted) return undefined;
	const quota = nonnegative(axis.actual_gross_quota);
	const tokens = nonnegative(axis.gateway_total_tokens_all_attempts);
	const seconds = nonnegative(axis.elapsed_seconds);
	if (quota === undefined || !Number.isSafeInteger(quota) || seconds === undefined
		|| (axis.gateway_total_tokens_all_attempts !== null && (tokens === undefined || !Number.isSafeInteger(tokens)))) return undefined;
	const quotaPer = accepted ? quota / accepted : null;
	const secondsPer = accepted ? seconds / accepted : null;
	const tokensPer = accepted && tokens !== undefined ? tokens / accepted : null;
	if (axis.quota_per_accepted_deliverable !== quotaPer || axis.seconds_per_accepted_deliverable !== secondsPer
		|| axis.gateway_tokens_per_accepted_deliverable !== tokensPer) return undefined;
	return { quota, tokens, seconds, quotaPer, secondsPer };
}

function assessmentEvent(saved: Record<string, unknown>, contrast: ContrastRow, protocols: unknown, report: Record<string, unknown> | undefined): Observation | undefined {
	const result = object(saved.result);
	const candidate = result?.candidate;
	const at = dateMs(saved.at);
	const decision = result?.decision;
	if (!at || !result || result.promotion_changed !== false || typeof decision !== "string"
		|| typeof candidate !== "string" || !digest.test(candidate) || !Array.isArray(protocols)
		|| !Number.isSafeInteger(contrast.cases) || contrast.cases < 1
		|| !Number.isSafeInteger(contrast.repeats) || contrast.repeats < 1 || contrast.repeats > 3) return undefined;
	const slot = protocols.indexOf(candidate) + 1;
	if (slot <= 0 || slot > 3) return undefined;
	const comparison = object(report?.[candidate]);
	const expected = comparison?.pairs ?? [];
	const measured = result.quality_pairs;
	if (!Array.isArray(expected) || !Array.isArray(measured) || measured.length !== expected.length || measured.length > contrast.repeats) return undefined;
	let baselineCorrect = 0, candidateCorrect = 0, baselineAccepted = 0, candidateAccepted = 0, regression = false;
	for (const [i, pair] of measured.entries()) {
		const savedPair = object(pair), grade = object(expected[i]);
		if (!savedPair || !grade || !["baseline_correct", "candidate_correct", "wins", "losses"].every(key => {
			const value = nonnegative(grade[key]);
			return value !== undefined && Number.isSafeInteger(value) && value <= contrast.cases && value === savedPair[key];
		})) return undefined;
		const baseline = grade.baseline_correct as number, variant = grade.candidate_correct as number;
		const wins = grade.wins as number, losses = grade.losses as number;
		if (variant - baseline !== wins - losses || wins > Math.min(variant, contrast.cases - baseline)
			|| losses > Math.min(baseline, contrast.cases - variant)) return undefined;
		baselineCorrect += baseline;
		candidateCorrect += variant;
		if (baseline === contrast.cases) baselineAccepted++;
		if (variant === contrast.cases) candidateAccepted++;
		regression ||= losses > 0;
	}
	const qualityGate = contrast.status !== "complete" || comparison?.repeats_graded !== contrast.repeats || measured.length !== contrast.repeats
		? "unverified_quality" : regression ? "quality_regression" : undefined;
	const link = alias("contrast", contrast.id);
	const details = ["Saved lab.py pareto result · same development contrast and grades · charges were not re-reconciled by the panel.",
		`Contrast ${contrast.id} · candidate ${candidate.slice(0, 12)}`];
	if (result.axes === undefined) {
		if (result.cost_source !== undefined || (qualityGate ? decision !== qualityGate : !earlyAssessmentDecisions.includes(decision))) return undefined;
	} else {
		if (qualityGate || !Array.isArray(result.axes) || result.axes.length !== 2) return undefined;
		const baseline = assessmentAxis(result.axes[0], 0, baselineCorrect, baselineAccepted);
		const variant = assessmentAxis(result.axes[1], slot, candidateCorrect, candidateAccepted);
		if (!baseline || !variant || (baseline.tokens === undefined) !== (variant.tokens === undefined)) return undefined;
		if (baseline.quotaPer === null || variant.quotaPer === null || baseline.secondsPer === null || variant.secondsPer === null) {
			if (decision !== noAcceptedDecision || result.cost_source !== undefined) return undefined;
			details.push(`Accepted deliverables: baseline ${baselineAccepted} · candidate ${candidateAccepted}. No cost comparison.`);
		} else {
			if (result.cost_source !== "pixel-api-log-token") return undefined;
			let expectedDecision = "unverified_all_attempt_token_coverage";
			if (baseline.tokens !== undefined && variant.tokens !== undefined) {
				// Keep the axis direction and zero/tie ordering of cache_audit.py:assess.
				const changes = [variant.quota - baseline.quota, variant.quotaPer - baseline.quotaPer,
					variant.tokens - baseline.tokens, variant.seconds - baseline.seconds, baselineCorrect - candidateCorrect];
				expectedDecision = changes.every(value => value === 0) ? "tie"
					: changes.every(value => value <= 0) ? "candidate_dominates_observed_axes"
					: changes.every(value => value >= 0) ? "baseline_dominates_observed_axes" : "tradeoff";
			}
			if (decision !== expectedDecision) return undefined;
			details.push(`Baseline · gross ${baseline.quota} quota · ${baselineAccepted} accepted · ${baseline.tokens ?? "—"} all-attempt tokens · ${baseline.seconds}s`,
				`Per accepted: ${baseline.quotaPer.toFixed(2)} quota · ${baseline.secondsPer.toFixed(2)}s`,
				`Candidate · gross ${variant.quota} quota · ${candidateAccepted} accepted · ${variant.tokens ?? "—"} all-attempt tokens · ${variant.seconds}s`,
				`Per accepted: ${variant.quotaPer.toFixed(2)} quota · ${variant.secondsPer.toFixed(2)}s`);
		}
	}
	return { id: `assessment:${link}:${candidate.slice(0, 12)}`, at, kind: "harness", source: "project", label: "Matched Lab assessment", state: decision, link, details };
}

export async function labEvidence(cwd: string, explicit: string | undefined): Promise<Source<LabEvidence>> {
	let path: string;
	let assessment: Record<string, unknown> | undefined;
	try {
		if (explicit) {
			if (!isAbsolute(explicit) || await realpath(explicit) !== resolve(explicit) || !((await lstat(explicit)).isFile())) return { state: "unavailable" };
			path = explicit;
		} else {
			const root = await realpath(cwd);
			const index = await readJson(await checkedLocal(root, "research/observability.json"));
			if (index.data?.schema !== 1 || index.data.developmentLab !== true) return { state: "unset" };
			path = await checkedLocal(root, "research/lab.dev.sqlite");
			if (!(await lstat(path)).isFile()) return { state: "unavailable" };
		}
	} catch (error) {
		return !explicit && (error as NodeJS.ErrnoException).code === "ENOENT" ? { state: "unset" } : { state: "unavailable" };
	}
	const root = await realpath(cwd).catch(() => undefined);
	if (root) {
		const saved = await checkedLocal(root, "research/lab.pareto.json").then(readJson).catch(() => undefined);
		if (saved?.data?.schema === 1) assessment = saved.data;
	}
	return withReadOnlyDb(path, db => {
		if (db.query<{ user_version: number }, []>("PRAGMA user_version").get()?.user_version !== 1) throw new Error("Lab schema");
		const contrasts = db.query<ContrastRow, [number]>(`
			WITH recent AS MATERIALIZED (SELECT rowid FROM contrasts WHERE holdout IS NULL ORDER BY rowid DESC LIMIT 256)
			SELECT c.id,c.model,c.baseline,CASE WHEN length(c.candidates)<=512 THEN c.candidates ELSE '[]' END AS candidates,
			c.status,s.size AS cases,c.repeats,c.revision,c.created_ns/1000000 AS at,CASE WHEN length(c.report)<=16384 THEN c.report END AS report
			FROM recent r JOIN contrasts c ON c.rowid=r.rowid JOIN suites s ON s.id=c.suite WHERE s.split='dev'
			ORDER BY c.created_ns DESC LIMIT ?`).all(LAB_LIMIT + 1);
		const recent = contrasts.slice(0, LAB_LIMIT).filter(row => /^[a-f0-9]{32}$/.test(row.id) && labModels.includes(row.model));
		const stable = db.query<{ model: string; revision: number }, []>("SELECT model,revision FROM stable WHERE model IN ('sol','astra') ORDER BY model").all();
		const lessons = db.query<{ id: number; contrast: string; candidate: string; at: number }, []>(`
			WITH recent AS MATERIALIZED (SELECT id,contrast,candidate,created_ns FROM experience ORDER BY id DESC LIMIT 128)
			SELECT e.id,e.contrast,e.candidate,e.created_ns/1000000 AS at FROM recent e
			JOIN contrasts c ON c.id=e.contrast JOIN suites s ON c.suite=s.id
			WHERE s.split='dev' AND c.holdout IS NULL AND c.status='complete' ORDER BY e.id DESC LIMIT 32`).all();
		const arms = db.query<{ slot: number; repeat: number; receipt: string }, [string]>(`
			SELECT slot,repeat,receipt FROM observations WHERE contrast=? AND length(receipt)<=8192 ORDER BY repeat,slot LIMIT 12`);
		const events: Observation[] = [];
		for (const row of recent) {
			const link = alias("contrast", row.id);
			const details = [`Contrast ${row.id} · stable revision ${row.revision} · ${row.repeats} planned repeats`,
				`Baseline ${digest.test(row.baseline) ? row.baseline.slice(0, 12) : "unknown"}`];
			const report = row.report ? object(JSON.parse(row.report)) : undefined;
			const candidates = JSON.parse(row.candidates) as unknown;
			const recorded = arms.all(row.id);
			details.push(`Recorded ${recorded.length}/${row.repeats * (1 + (Array.isArray(candidates) ? candidates.length : 0))} planned rollouts`);
			for (const item of Array.isArray(candidates) ? candidates.slice(0, 3) : []) {
				if (typeof item !== "string" || !digest.test(item)) continue;
				const result = object(report?.[item]);
				const pairs = Array.isArray(result?.pairs) ? result.pairs.slice(0, 3).map(object) : [];
				details.push(`Candidate ${item.slice(0, 12)} · ${pairs.length ? `grade ${result?.meets_gate === true ? "met dev gate" : "did not meet dev gate"}` : "not graded"}`);
				for (const pair of pairs) {
					details.push(`Baseline ${nonnegative(pair?.baseline_correct) ?? "—"} / candidate ${nonnegative(pair?.candidate_correct) ?? "—"} correct · wins ${nonnegative(pair?.wins) ?? "—"} · losses ${nonnegative(pair?.losses) ?? "—"}`);
				}
			}
			for (const obs of recorded) {
				const record = object(JSON.parse(obs.receipt));
				const buckets = object(record?.tokens);
				const parts = [buckets?.input, buckets?.cacheRead, buckets?.cacheWrite, buckets?.output].map(nonnegative);
				const tokens = parts.every(n => n !== undefined) ? parts.reduce<number>((a, b) => a + b!, 0) : undefined;
				const seconds = nonnegative(record?.seconds);
				const outcome = armStates.includes(record?.status as string) ? record?.status : "unavailable";
				const quality = record?.answer_format_valid === true && nonnegative(record.correct) === row.cases ? "all cases correct"
					: record?.answer_format_valid === false ? "invalid format" : `correct ${nonnegative(record?.correct) ?? "—"}/${row.cases}`;
				details.push(`Repeat ${obs.repeat} · arm ${obs.slot} · ${outcome} · ${quality} · ${tokens ?? "—"} token buckets · ${seconds ?? "—"} s`);
			}
			details.push("Development comparison only. Actual bill, compute and production transfer require independently matched receipts.");
			events.push({ id: link, at: row.at, kind: "harness", source: "lab", label: `Dev contrast · ${row.model}`,
				model: row.model === "sol" ? "Sol" : "Astra", state: labStatuses.includes(row.status) ? row.status : "unknown", link, details });
			if (assessment?.contrast === row.id) {
				const result = assessmentEvent(assessment, row, candidates, report);
				if (result) events.push(result);
			}
		}
		for (const row of lessons) {
			if (!/^[a-f0-9]{32}$/.test(row.contrast) || !digest.test(row.candidate)) continue;
			events.push({ id: `lesson:${row.id}`, at: row.at, kind: "harness", source: "lab", label: `Development lesson ${row.id}`,
				state: "retained", link: alias("contrast", row.contrast), details: [`Contrast ${row.contrast} · candidate ${row.candidate.slice(0, 12)}`,
					"Recorded lesson, not evidence of retrieval, application or transfer."] });
		}
		const revisions = db.query<{ id: number; model: string; kind: string; at: number }, []>(`
			SELECT id,model,kind,created_ns/1000000 AS at FROM revisions WHERE model IN ('sol','astra') ORDER BY id DESC LIMIT 32`).all();
		for (const row of revisions) {
			if (row.kind !== "promote" && row.kind !== "rollback") continue;
			events.push({ id: `lab-revision:${row.id}`, at: row.at, kind: "harness", source: "lab", label: `Lab ${row.model} pointer`,
				model: row.model === "sol" ? "Sol" : "Astra", state: row.kind, details: ["Operator pointer history. Protected trial data and protocol bodies are not exposed."] });
		}
		return { selection: explicit ? "explicit" : "project development", stable, recent: recent.length, capped: contrasts.length > LAB_LIMIT, events };
	});
}

export interface MemoryEvidence { working: number; episodic: number; events: Observation[]; capped: boolean }
interface MemoryRow { id: string; source: string | null; session_id: string | null; at: string | null; created_at: string | null; recall_count: number; last_recalled: string | null; valid_until: string | null; superseded_by: string | null; veracity: string | null }
const memorySources = ["coding-agent-retain", "retain", "manual", "transcript", "consolidated", "session", "agent", "user"];
const veracityLabels = ["unknown", "tool", "user", "verified", "inference", "inferred", "stated"];

export function memoryEvidence(path: string | undefined, now: number): Source<MemoryEvidence> {
	return withReadOnlyDb(path, db => {
		const events: Observation[] = [];
		const counts = [];
		let capped = false;
		for (const [table, store] of [["working_memory", "Working"], ["episodic_memory", "Episodic"]] as const) {
			counts.push(db.query<{ n: number }, []>(`SELECT count(*) AS n FROM ${table}`).get()?.n ?? 0);
			const recent = db.query<MemoryRow, []>(`SELECT id,source,session_id,timestamp AS at,created_at,recall_count,
				last_recalled,valid_until,superseded_by,veracity FROM ${table} ORDER BY timestamp DESC LIMIT 49`).all();
			capped ||= recent.length > 48;
			for (const row of recent.slice(0, 48)) {
				const at = dateMs(row.at) ?? dateMs(row.created_at?.replace(" ", "T") + "Z");
				if (at === undefined || typeof row.id !== "string") continue;
				const id = alias("mem", row.id);
				const expiry = dateMs(row.valid_until);
				const origin = memorySources.includes(row.source ?? "") ? row.source : "other / unknown";
				const details = [`${store} bank row · source ${origin} · veracity ${veracityLabels.includes(row.veracity ?? "") ? row.veracity : "unknown"}`,
					`Recall counter ${nonnegative(row.recall_count) ?? "—"} · retrieval is not proof of use`,
					...(row.superseded_by ? [`Replacement: ${alias("mem", row.superseded_by)}`] : []),
					...(row.session_id ? [`Stored scope: ${alias("bank-session", row.session_id)}`] : [])];
				events.push({ id: `${id}:${store}`, at, kind: "memory", source: "bank", label: `${store} · ${id}`,
					state: row.superseded_by ? "superseded (current)" : expiry !== undefined && expiry <= now ? "expired (current)" : "stored", link: id, details });
				const recall = dateMs(row.last_recalled);
				if (recall) events.push({ id: `${id}:${store}:recall`, at: recall, kind: "memory", source: "bank", label: `Last retrieval · ${id}`,
					state: "retrieval recorded", link: id, details });
			}
		}
		return { working: counts[0], episodic: counts[1], capped, events };
	});
}
