import type { ExtensionAPI, ExtensionContext } from "@oh-my-pi/pi-coding-agent";
import { isAbsolute, join, dirname } from "node:path";
import { createHash } from "node:crypto";
import type { ProjectActor, ProjectDriver } from "./research_project_client";
import { inProject } from "./research_project_client";

export type AssetDomain = "rpg" | "rkg" | "common" | "evidence";
const OVERLAY = "research-ultra:current-principles:v1";
const MAX_REQUEST = 2 * 1024 * 1024;
const MAX_RESULT = 2 * 1024 * 1024;
const REQUEST_MS = 5000;
const MAX_POLICY_BYTES = 5300;
const MAINTENANCE_INTERVAL = 6000;

export interface AssetsDriver { project: ProjectDriver; args: string[]; env: Record<string, string | undefined> }
export function assetsDriver(project: ProjectDriver): AssetsDriver | undefined {
	const db = process.env.OMP_RU_ASSETS_DB, network = process.env.OMP_RU_ASSETS_NETWORK;
	if (!db || !network || !isAbsolute(db) || !isAbsolute(network)) return;
	const env = Object.fromEntries(Object.entries(process.env).filter(([key]) => /^(?:PATH|SYSTEMROOT|WINDIR|HOME|USERPROFILE|PROGRAMDATA|TEMP|TMP|HOMEDRIVE|HOMEPATH)$/i.test(key)));
	env.PYTHONIOENCODING = "utf-8";
	env.OMP_RU_KNOWLEDGE_DB = project.knowledge;
	env.OMP_RU_NETWORK_DB = network;
	return { project, args: [project.python, "-B", join(dirname(project.driver), "research_assets.py"),
		"--db", db, "--network", network, "--project", project.root], env };
}

export async function assetRequest<T>(driver: AssetsDriver, origin: ProjectActor, domain: AssetDomain,
	operation: string, data: object, key?: string, signal?: AbortSignal) {
	const input = JSON.stringify({ origin, domain, operation, data, key });
	if (Buffer.byteLength(input) > MAX_REQUEST) throw new Error("Research assets request exceeds 2 MiB.");
	const deadline = AbortSignal.timeout(REQUEST_MS);
	const child = Bun.spawn([...driver.args, "native"], {
		cwd: driver.project.root, env: driver.env, stdin: new Blob([input]), stdout: "pipe", stderr: "pipe",
		signal: signal ? AbortSignal.any([signal, deadline]) : deadline,
	});
	const [code, result, error] = await Promise.all([child.exited, new Response(child.stdout).text(), new Response(child.stderr).text()]);
	if (code !== 0 || Buffer.byteLength(result) > MAX_RESULT) throw new Error(error.trim().slice(0, 360) || "Research assets unavailable.");
	return JSON.parse(result) as T;
}

interface EffectivePrinciples {
	digest: string;
	principles: { id: string; version: number; title: string; summary: string; scope: string; level: string; task_kinds?: string[] }[];
	conflicts: unknown[];
	blocked: boolean;
}
interface MaintenanceResult { items: { event: number; kind: string; task: string; draft?: string | null }[] }
interface UpdateResult { items: { event: number; id: string; version: number | null; action: string }[] }
interface DecisionResult { event: number }
interface BoundaryResult { policy: EffectivePrinciples; maintenance: MaintenanceResult; updates: UpdateResult;
	related: { id: string; version: number; kind: string; validation: string }[] }

// Existing run targets are checked by the task driver at dispatch, including when the catalog is unavailable.
const PROJECT_DECISIONS = { science_question: true, science_experiment: true, harness_enroll: true, harness_stage: true, advance: true, reopen: true };
const RESEARCH_QUERY = /\b(?:experiment|hypothes\w+|research|mechanism|baseline|architecture|ablation|counterexample)\b|研究|机制|实验|对照|架构|假设|反例|复验|迁移/u;
const COMMON_QUERY_WORD = /^(?:research|mechanism|experiment|architecture|baseline|hypothesis|about|could|explain|compare|prior|which)$/i;

export function installAssets(pi: ExtensionAPI, project: ProjectDriver, actor: (ctx: ExtensionContext) => ProjectActor | undefined) {
	const driver = assetsDriver(project);
	if (!driver) return;
	const refreshTimes = new Map<string, number>();
	const lookups = new Map<string, string[]>();
	let generation = 0;
	const reset = () => {
		generation++;
		refreshTimes.clear();
		lookups.clear();
	};
	pi.on("session_switch", reset);
	pi.on("session_clear", reset);
	pi.on("session_shutdown", reset);
	pi.on("before_agent_start", (event, ctx) => {
		if (event.reason !== "prompt") return;
		const session = ctx.sessionManager.getSessionId();
		const prompt = event.prompt.slice(0, 600).toLowerCase();
		lookups.delete(session);
		if (!RESEARCH_QUERY.test(prompt)) return;
		const candidates = prompt.match(/[a-z][a-z0-9_-]{3,31}|[\p{Script=Han}]{3,16}/gu) ?? [];
		const terms = [...new Set(candidates.filter(term => !COMMON_QUERY_WORD.test(term)))].slice(0, 3);
		if (terms.length) lookups.set(session, terms);
	});
	const register = (domain: "rpg" | "rkg", name: string, label: string, description: string) => pi.registerTool({
		name, label, description, approval: "read", loadMode: "essential", strict: false,
		parameters: pi.zod.object({ operation: pi.zod.string(), data: pi.zod.record(pi.zod.string(), pi.zod.unknown()).optional(), key: pi.zod.string().optional() }),
		async execute(_id, args, signal, _update, ctx) {
			try {
				const origin = actor(ctx);
				if (!origin || !await inProject(project, ctx)) throw new Error("Research assets require a verified project participant.");
				const op = args.operation;
				const lane = op.startsWith("common:") ? "common" : domain === "rkg" && op.startsWith("evidence:") ? "evidence" : domain;
				const result = await assetRequest(driver, origin, lane, lane === domain ? op : op.slice(op.indexOf(":") + 1),
					args.data ?? {}, args.key, signal);
				return { content: [{ type: "text" as const, text: JSON.stringify(result) }] };
			} catch (error) {
				return { isError: true, content: [{ type: "text" as const, text: error instanceof Error ? error.message : "Research assets unavailable." }] };
			}
		},
	});
	register("rpg", "research_principles", "Research principles", [
		"Manage research principles in RPG. Recognize explicit requests for durable rules, project mission, stage goals, and session constraints.",
		"Use effective for the current scoped rules, list for summaries, get {id,version} for full text, history and diff for revisions, and impact for affected scopes.",
		"Use propose {id,expected:0,title,summary,body,scope,level,projects?,session?,stage?}. Scope is global, project, stage or session. Level is HARD, DEFAULT or GUIDANCE. A global proposal has no projects list, and 'wait for approval' is implicit.",
		"Use revise {id,expected,changes} or rollback {id,expected,version,reason} with a stable key. Approval, activation, exceptions and deletions are operator decisions in the RPG workbench.",
		"Use common:decision {kind,subject,reason,knowledge:[{id,version}]} for significant commitments. Link exact RKG and experiment versions. A policy is normative; evidence remains separate.",
	].join(" "));
	register("rkg", "research_graph", "Research knowledge graph", [
		"Search the authorized RKG before designing mechanisms, choosing experiments, reviewing failures or transferring knowledge. search {query?,kind?,category?,project?,tag?,status?,evidence_kind?,limit?}; get {id,version?}; graph {id,mode:'ancestors'|'descendants'|'neighborhood',depth?}.",
		"A result uses create {id?,kind:'experiment_result',title,summary,body,evidence?:[[id,version]]}. Link a new node to an existing source with edge {action:'create',kind:'derived_from',source,target,reason}.",
		"Save durable ideas, alternatives, deductions, results and failure boundaries using create. Give writes a stable key and revisions the current expected version. Use evidence-backed contribute, edge, review, and history; preserve counterexamples and abandoned ideas. Experiment exit alone cannot justify a verified claim.",
		"Use help for operation shapes. Open verified execution evidence with evidence:open {id,version}; use the evidence ID listed in the draft, not the task ID. For an unlinked execution, use evidence:append {expected:0,source:{kind:'task',id,version}}.",
		"Use common:maintenance to see pending source events, then common:maintenance_resolve {event,node} after citing the source in the node, or {event,reason} for a non-transferable observation. Use common:subscribe, common:updates and common:ack for relevant authorized changes.",
	].join(" "));
	pi.on("context", async ({ messages }, ctx) => {
		const attached = generation;
		const origin = actor(ctx);
		if (!origin || !await inProject(project, ctx).catch(() => false)) return;
		const { sessionManager: manager } = ctx;
		let output: string[];
		try {
			const now = Date.now();
			const refresh = now - (refreshTimes.get(origin.session) ?? 0) >= MAINTENANCE_INTERVAL;
			const terms = lookups.get(origin.session);
			const { policy, maintenance, updates, related } = await assetRequest<BoundaryResult>(driver, origin, "common", "boundary", { maintain: refresh, terms });
			if (terms === lookups.get(origin.session)) lookups.delete(origin.session);
			if (refresh) refreshTimes.set(origin.session, now);
			output = [`Research Ultra RPG current effective snapshot ${policy.digest.slice(0, 16)}. Use current versions when past notes differ.`];
			let bytes = Buffer.byteLength(output[0]!);
			for (const item of policy.principles) {
				const scope = item.task_kinds?.length ? `${item.scope}, ${item.task_kinds.join(", ")}` : item.scope;
				const line = `${item.level} ${item.id}@${item.version} [${scope}] ${item.summary.replace(/\s+/g, " ")}`;
				bytes += Buffer.byteLength(line);
				if (bytes > MAX_POLICY_BYTES) {
					output.push("Read research_principles effective for the complete current inventory before making a governed decision.");
					break;
				}
				output.push(line);
			}
			if (policy.blocked) output.push("An unresolved HARD principle conflict blocks new governed decisions. Open research_principles conflicts.");
			for (const { event, kind, task, draft } of maintenance.items.slice(0, 4)) {
				output.push(`RKG maintenance: project ledger #${event}, ${task}, ${kind}.${draft ? ` Open draft ${draft} to inspect the execution source and record the scientific finding or failure boundary.` : " Assess durable knowledge before stage handoff."}`);
			}
			if (updates.items.length) output.push(`RKG has ${updates.items.length} scoped subscription updates. Use common:updates to inspect exact IDs.`);
			if (related.length) output.push(`RKG related records: ${related.map(item => `${item.id}@${item.version} (${item.kind}, ${item.validation})`).join("; ")}. Check applicability before reuse.`);
		} catch {
			output = ["Research Ultra could not verify the current RPG principles. Refresh with research_principles before any governed decision or new formal experiment; treat historical policy text as archival."];
		}
		// A child-completion entry may advance the journal while the policy is being read.
		if (generation !== attached || manager.getSessionId() !== origin.session) return;
		return { messages: [...messages.filter(msg => msg.role !== "custom" || msg.customType !== OVERLAY), {
			role: "custom", customType: OVERLAY, content: output.join("\n"), display: false, timestamp: 0,
		}] };
	});

	return async (ctx: ExtensionContext, origin: ProjectActor, action: string, data: object, callId: string, signal?: AbortSignal) => {
		if (!Object.hasOwn(PROJECT_DECISIONS, action)) return;
		const value = data as Record<string, unknown>;
		const subject = String(value.id ?? value.task ?? (Array.isArray(value.targets) ? value.targets.join(",") : action)).slice(0, 120);
		const key = createHash("sha256").update(`${origin.session}:${callId}:${action}`).digest("hex");
		const receipt = await assetRequest<DecisionResult>(driver, origin, "common", "decision", {
			kind: action.replaceAll("_", "-"), subject, reason: `Requested by native ${action} tool at call ${callId.slice(0, 100)}.`,
			knowledge: Array.isArray(value.knowledge) ? value.knowledge : [],
		}, `decision-${key}`, signal);
		if (!Number.isSafeInteger(receipt.event) || ctx.sessionManager.getSessionId() !== origin.session) throw new Error("Governed decision identity changed.");
	};
}
