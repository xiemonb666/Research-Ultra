import { Database } from "bun:sqlite";
import type { ExtensionAPI, ExtensionContext } from "@oh-my-pi/pi-coding-agent";
import { isAbsolute, join, dirname } from "node:path";
import { createHash } from "node:crypto";
import { lstatSync, realpathSync, watch, type FSWatcher } from "node:fs";
import type { ProjectActor, ProjectDriver } from "./research_project_client";
import { inProject } from "./research_project_client";
import type { ProjectInstruction } from "./research_instructions";

export type AssetDomain = "rpg" | "rkg" | "common" | "evidence";
const OVERLAY = "research-ultra:current-principles:v1";
const MAX_REQUEST = 2 * 1024 * 1024;
const MAX_RESULT = 2 * 1024 * 1024;
const REQUEST_MS = 5000;
const MAX_POLICY_BYTES = 5300;
const MAINTENANCE_DELAY_MS = 500;
const POLICY_UNAVAILABLE = "Research Ultra could not verify current RPG principles. Read research_principles effective before a governed decision.";

export interface AssetsDriver { project: ProjectDriver; catalog: string; registry: string; args: string[]; env: Record<string, string | undefined> }
export function assetsDriver(project: ProjectDriver): AssetsDriver | undefined {
	const db = process.env.OMP_RU_ASSETS_DB, network = process.env.OMP_RU_ASSETS_NETWORK;
	if (!db || !network || !isAbsolute(db) || !isAbsolute(network)) return;
	const env = Object.fromEntries(Object.entries(process.env).filter(([key]) => /^(?:PATH|SYSTEMROOT|WINDIR|HOME|USERPROFILE|PROGRAMDATA|TEMP|TMP|HOMEDRIVE|HOMEPATH)$/i.test(key)));
	env.PYTHONIOENCODING = "utf-8";
	env.OMP_RU_KNOWLEDGE_DB = project.knowledge;
	env.OMP_RU_NETWORK_DB = network;
	return { project, catalog: db, registry: network, args: [project.python, "-B", join(dirname(project.driver), "research_assets.py"),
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
	recheck_at: number | null;
	context: { project: string; session: string; root: string; role: string };
}
interface PolicyRead { policy: EffectivePrinciples; checked_at: number; anchor: string; locator: string }
interface MaintenanceProgress { cursor: number | null; head: number | null }
interface DecisionResult { event: number }
interface DatabaseObservation {
	db: Database;
	mark: string;
	version(): number;
	current(): boolean;
}
interface AssetClock { catalog: string; registry: string }
interface PolicyCache {
	identity: ProjectActor;
	clock: AssetClock;
	binding: { project: string; anchor: string; locator: string };
	checkedAt: number;
	recheckAt: number | null;
	text: string;
}

// Existing run targets are checked by the task driver at dispatch, including when the catalog is unavailable.
const PROJECT_DECISIONS = { science_question: true, science_experiment: true, harness_enroll: true, harness_stage: true, advance: true, reopen: true };

function sameActor(current: ProjectActor | undefined, origin: ProjectActor) {
	return current !== undefined && current.session === origin.session && current.root === origin.root && current.native === origin.native &&
		current.depth === origin.depth && current.role === origin.role && current.parent === origin.parent;
}

function databaseMark(path: string) {
	const stat = lstatSync(path, { bigint: true });
	if (!stat.isFile() || realpathSync(path) !== path) throw new Error("Research asset database path changed.");
	// Keep writes and WAL checkpoints out of the file identity. The clocks below detect committed changes.
	return `${stat.dev}:${stat.ino}:${stat.birthtimeNs}`;
}

function observe(path: string): DatabaseObservation {
	const mark = databaseMark(path);
	const db = new Database(path, { readonly: true, create: false });
	try {
		db.exec("PRAGMA trusted_schema=OFF; PRAGMA busy_timeout=0");
		return {
			db, mark,
			version() {
				return db.query<{ data_version: number }, []>("PRAGMA data_version").get()!.data_version;
			},
			current: () => databaseMark(path) === mark,
		};
	} catch (error) {
		db.close();
		throw error;
	}
}

async function observeAssets<T>(driver: AssetsDriver, work: (catalog: DatabaseObservation, registry: DatabaseObservation) => T | Promise<T>) {
	// Keep observation handles short-lived, including on Windows where an open handle can obstruct replacement.
	const catalog = observe(driver.catalog);
	try {
		const registry = observe(driver.registry);
		try { return await work(catalog, registry); } finally { registry.db.close(); }
	} finally { catalog.db.close(); }
}

function policyClock(catalog: DatabaseObservation, registry: DatabaseObservation,
	{ project, anchor, locator }: PolicyCache["binding"], session: string): AssetClock | undefined {
	// This observes invalidation only. Python verifies enrollment, native identity, authority and the effective rules.
	const catalogVersion = catalog.version(), registryVersion = registry.version();
	const tip = catalog.db.query<{ seq: number; at: number }, []>("SELECT seq,at FROM asset_events ORDER BY seq DESC LIMIT 1").get();
	const exists = registry.db.query("SELECT 1 FROM sqlite_schema WHERE name='checkout_rebinds' AND type='table'").get();
	const rebind = exists && registry.db.query("SELECT 1 FROM checkout_rebinds WHERE project=? AND done=0 LIMIT 1").get(project);
	const { value } = registry.db.query<{ value: string }, [string, string, string, string]>(`SELECT json_array(
		(SELECT json_array(path) FROM projects WHERE id=?1),
		(SELECT json_array(id,root,role,depth) FROM actors WHERE project=?1 AND session=?2),
		(SELECT json_array(locator,anchor,event,digest) FROM asset_authorities
			WHERE locator=?3 OR anchor=?4 ORDER BY (locator=?3) DESC LIMIT 1),
		(SELECT json_group_array(json_array(a,b,since)) FROM (
			SELECT a,b,since FROM grants WHERE (a=?1 OR b=?1)
			AND EXISTS (SELECT 1 FROM json_each(scopes) WHERE value='governance') ORDER BY a,b))) AS value`).get(project, session, locator, anchor)!;
	if (!catalog.current() || !registry.current() || catalogVersion !== catalog.version() || registryVersion !== registry.version()) return;
	return { catalog: `${catalog.mark}:${tip?.seq ?? 0}:${tip?.at ?? 0}`, registry: `${registry.mark}:${Boolean(rebind)}:${value}` };
}

function policyClockMatches(driver: AssetsDriver, snapshot: PolicyCache) {
	if (!validTime(snapshot.checkedAt, snapshot.recheckAt)) return false;
	const catalog = observe(driver.catalog);
	try {
		const registry = observe(driver.registry);
		try {
			const clock = policyClock(catalog, registry, snapshot.binding, snapshot.identity.session);
			return clock?.catalog === snapshot.clock.catalog && clock.registry === snapshot.clock.registry &&
				validTime(snapshot.checkedAt, snapshot.recheckAt);
		} finally { registry.db.close(); }
	} finally { catalog.db.close(); }
}

function renderPolicy(policy: EffectivePrinciples) {
	if (!policy.principles.length && !policy.conflicts.length && !policy.blocked) return "";
	const lines = [];
	if (policy.blocked) {
		lines.push("An unresolved HARD principle conflict blocks new governed decisions. Open research_principles conflicts.");
	} else if (policy.conflicts.length) {
		lines.push("Review scoped RPG conflicts with research_principles conflicts before relying on the affected rules.");
	}
	if (policy.principles.length) lines.push(`Research Ultra RPG current effective snapshot ${policy.digest.slice(0, 16)}. Use current versions when past notes differ.`);
	let bytes = Buffer.byteLength(lines.join("\n"));
	const truncated = "Read research_principles effective for the complete current inventory before making a governed decision.";
	for (const item of policy.principles) {
		const scope = item.task_kinds?.length ? `${item.scope}, ${item.task_kinds.join(", ")}` : item.scope;
		const line = `${item.level} ${item.id}@${item.version} [${scope}] ${item.summary.replace(/\s+/g, " ")}`;
		bytes += 1 + Buffer.byteLength(line);
		if (bytes + 1 + truncated.length > MAX_POLICY_BYTES) {
			lines.push(truncated);
			break;
		}
		lines.push(line);
	}
	return lines.join("\n");
}

function validTime(checkedAt: number, recheckAt: number | null) {
	const now = Date.now() / 1000;
	return Number.isFinite(checkedAt) && now + 0.001 >= checkedAt && (recheckAt === null || now < recheckAt);
}

function installMaintenance(pi: ExtensionAPI, driver: AssetsDriver, actor: (ctx: ExtensionContext) => ProjectActor | undefined) {
	const directory = join(driver.project.root, ".ru-tasks"), path = join(directory, "state.sqlite");
	type Attachment = { ctx: ExtensionContext; origin: ProjectActor; lifetime: AbortController; watcher?: FSWatcher; queued: boolean; processed?: string };
	let active: Attachment | undefined;
	let flight = false;
	let timer: ReturnType<typeof setTimeout> | undefined;
	const stop = () => {
		if (timer) clearTimeout(timer);
		timer = undefined;
		const old = active;
		active = undefined;
		old?.lifetime.abort();
		old?.watcher?.close();
	};
	function schedule(target: Attachment) {
		if (target !== active) return;
		target.queued = true;
		if (flight || timer) return;
		timer = setTimeout(() => {
			timer = undefined;
			if (active !== target) return;
			target.queued = false;
			flight = true;
			void catchUp(target).catch(() => {}).finally(() => {
				flight = false;
				if (active?.queued) schedule(active);
			});
		}, MAINTENANCE_DELAY_MS);
		timer.unref();
	}
	async function catchUp(target: Attachment) {
		const { ctx, origin, lifetime } = target;
		if (!await inProject(driver.project, ctx) || target !== active || ctx.sessionManager.getSessionId() !== origin.session) return;
		if (!target.watcher && lstatSync(directory).isDirectory() && realpathSync(directory) === directory) {
			try {
				const watcher = watch(directory, { persistent: false }, (_event, file) => {
					if (file === "events.signal" || file === null) schedule(target);
				});
				const lost = () => {
					if (target.watcher !== watcher) return;
					target.watcher = undefined;
					watcher.close();
				};
				watcher.on("error", lost).on("close", lost);
				target.watcher = watcher;
			} catch { /* The next work or session boundary checks the durable ledger. */ }
		}
		const source = observe(path);
		let head: number;
		try {
			head = source.db.query<{ head: number }, []>("SELECT coalesce(max(seq),0) AS head FROM events").get()!.head;
			if (!source.current()) return;
		} finally { source.db.close(); }
		if (target.processed === `${source.mark}:${head}`) return;
		const result = await assetRequest<MaintenanceProgress>(driver, origin, "common", "maintenance_catch_up", {}, undefined, lifetime.signal);
		if (target !== active || result.cursor === null || result.head === null) return;
		target.processed = `${source.mark}:${result.cursor}`;
		if (result.cursor < result.head) schedule(target);
	}
	const attach = (_event: unknown, ctx: ExtensionContext) => {
		stop();
		const origin = actor(ctx);
		if (origin?.role !== "main") return;
		active = { ctx, origin, lifetime: new AbortController(), queued: false };
		schedule(active);
	};
	pi.on("session_start", attach);
	pi.on("session_switch", attach);
	pi.on("session_branch", attach);
	pi.on("session_clear", attach);
	pi.on("session_shutdown", stop);
	pi.on("agent_end", (_event, ctx) => {
		if (active?.origin.session === ctx.sessionManager.getSessionId()) schedule(active);
		else attach(_event, ctx);
	});
}

export function installAssets(pi: ExtensionAPI, project: ProjectDriver, actor: (ctx: ExtensionContext) => ProjectActor | undefined,
	projectInstruction: ProjectInstruction) {
	const driver = assetsDriver(project);
	if (!driver) return;
	let cache: PolicyCache | undefined;
	let generation = 0;
	let lifetime = new AbortController();
	const reset = () => {
		generation++;
		cache = undefined;
		lifetime.abort();
		lifetime = new AbortController();
	};
	pi.on("session_start", reset);
	pi.on("session_switch", reset);
	pi.on("session_branch", reset);
	pi.on("session_clear", reset);
	pi.on("session_tree", reset);
	pi.on("session_shutdown", reset);
	installMaintenance(pi, driver, actor);

	async function currentPolicy(origin: ProjectActor, attached: () => boolean, signal: AbortSignal) {
		const previous = cache;
		if (previous && sameActor(previous.identity, origin)) {
			try { if (attached() && policyClockMatches(driver, previous)) return previous; } catch { /* Re-resolve the policy. */ }
		}
		cache = undefined;
		const budget = AbortSignal.any([signal, AbortSignal.timeout(REQUEST_MS)]);
		for (let attempt = 0; attempt < 2 && attached() && !budget.aborted; attempt++) {
			const read = await observeAssets(driver, async (catalog, registry) => {
				const catalogVersion = catalog.version(), registryVersion = registry.version();
				const { policy, checked_at, anchor, locator } = await assetRequest<PolicyRead>(driver, origin, "common", "policy", {}, undefined, budget);
				if (!attached()) return;
				const { project, session, root, role } = policy.context;
				if (session !== origin.session || root !== origin.root || role !== origin.role) throw new Error("Research policy context changed.");
				const binding = { project, anchor, locator };
				const clock = policyClock(catalog, registry, binding, origin.session);
				if (!clock || catalogVersion !== catalog.version() || registryVersion !== registry.version() || !validTime(checked_at, policy.recheck_at)) return;
				return { identity: origin, binding, clock, checkedAt: checked_at, recheckAt: policy.recheck_at, text: renderPolicy(policy) };
			});
			if (!attached()) return;
			if (read && validTime(read.checkedAt, read.recheckAt)) {
				cache = read;
				return read;
			}
		}
	}
	const register = (domain: "rpg" | "rkg", name: string, label: string, description: string) => pi.registerTool({
		name, label, description, approval: "read", loadMode: "essential", strict: false,
		parameters: pi.zod.object({ operation: pi.zod.string(), data: pi.zod.record(pi.zod.string(), pi.zod.unknown()).optional(), key: pi.zod.string().optional() }),
		async execute(_id, args, signal, _update, ctx) {
			try {
				const origin = actor(ctx);
				if (!origin || !await inProject(project, ctx)) throw new Error("Research assets require a verified project participant.");
				const op = args.operation;
				const lane = op.startsWith("common:") ? "common" : domain === "rkg" && op.startsWith("evidence:") ? "evidence" : domain;
				if (op === "common:maintenance_catch_up") throw new Error("Use common:maintenance to inspect committed review work.");
				if (op === "common:policy" || op === "common:principle_status") throw new Error("Use research_principles effective to inspect the current scope.");
				const result = await assetRequest(driver, origin, lane, lane === domain ? op : op.slice(op.indexOf(":") + 1),
					args.data ?? {}, args.key, signal);
				return { content: [{ type: "text" as const, text: JSON.stringify(result) }] };
			} catch (error) {
				return { isError: true, content: [{ type: "text" as const, text: error instanceof Error ? error.message : "Research assets unavailable." }] };
			}
		},
	});
	register("rpg", "research_principles", "Research principles", [
		"Read scoped rules with effective, conflicts, or get {id,version}. For durable rules, missions or scoped constraints use help, then propose or revise with a stable key. Operator approval governs activation and exceptions.",
		"Record significant commitments with common:decision {kind,subject,reason,knowledge:[{id,version}]}; pin exact evidence separately.",
		"Read skill://research-ultra/RPG-RKG.zh-CN.md for examples and authority requirements.",
	].join(" "));
	register("rkg", "research_graph", "Research knowledge graph", [
		"Read matching authorized RKG records on demand with search {query,kind?,limit?}, then get {id,version}. Use help for write shapes; record durable findings and counterexamples with exact evidence and stable keys.",
		"Open execution sources with evidence:open {id,version} using the source evidence ID. Exit status alone is insufficient for a verified claim.",
		"At relevant handoffs inspect common:maintenance or common:updates. Cite the source or a non-transferable rationale in common:maintenance_resolve.",
		"Read skill://research-ultra/RPG-RKG.zh-CN.md for examples and authority requirements.",
	].join(" "));
	pi.on("context", async ({ messages }, ctx) => {
		const hasOverlay = messages.some(message => message.role === "custom" && message.customType === OVERLAY);
		const prior = hasOverlay ? messages.filter(message => message.role !== "custom" || message.customType !== OVERLAY) : messages;
		const stripped = hasOverlay ? { messages: prior } : undefined;
		const turn = generation;
		const origin = actor(ctx);
		if (!origin) return stripped;
		const { sessionManager: manager } = ctx;
		const leaf = manager.getLeafId(), file = manager.getSessionFile(), cwd = ctx.cwd;
		const sameScope = () => turn === generation && manager.getSessionId() === origin.session &&
			manager.getSessionFile() === file && ctx.cwd === cwd && sameActor(actor(ctx), origin);
		const attached = () => sameScope() && manager.getLeafId() === leaf;
		if (!await inProject(project, ctx).catch(() => false) || !attached()) return stripped;
		const snapshot = await currentPolicy(origin, attached, lifetime.signal).catch(() => undefined);
		const text = snapshot?.text ?? POLICY_UNAVAILABLE;
		if (!text || !attached()) return stripped;
		return { messages: [...prior, projectInstruction(ctx, { role: "custom", customType: OVERLAY, content: text, display: false, timestamp: 0 },
			() => sameScope() && (!snapshot || policyClockMatches(driver, snapshot)))] };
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
