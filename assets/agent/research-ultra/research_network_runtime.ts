import type { ExtensionAPI, ExtensionContext } from "@oh-my-pi/pi-coding-agent";
import { type KeyEvent, signal, UiNode } from "@oh-my-pi/pi-tui";
import { getAgentDir } from "@oh-my-pi/pi-utils";
import { randomUUID } from "node:crypto";
import { watch, type FSWatcher } from "node:fs";
import { basename, dirname, isAbsolute, join } from "node:path";
import { readLanguage, setLanguage, tr } from "./control_center_i18n";
import { inProject, type ProjectActor, type ProjectDriver } from "./research_project_client";

const OPERATIONS = ["contact", "discover", "profile", "match", "subscribe", "send", "inbox", "ack", "wait", "request", "respond", "bind", "deliver", "reopen", "team", "access_request", "access_status"] as const;
const TIP = "research-ultra:network-tip:v1";
const ACCESS_TIMEOUT = 30_000;
const CONTACT_WAIT_SECONDS = 45;
const ACCESS_SCOPES: Readonly<Record<string, true>> = { discover: true, message: true, delegation: true, team: true, knowledge: true, impact: true };
const ACCESS_DEFAULT = "discover,message";

type NetworkActor = (ctx: ExtensionContext) => ProjectActor | undefined;
type NetworkResult = Record<string, unknown>;
interface Presence {
	origin: ProjectActor;
	path: string;
	watcher?: FSWatcher;
	dirty: boolean;
	accessDirty: boolean;
	accessBusy: boolean;
	lifetime: AbortController;
}

type AccessOffer = { request: number; project: string; session: string; scopes: string[] };
type AccessAnswer = "yes" | "no" | "timeout";

function accessOffer(value: unknown): AccessOffer | undefined {
	if (!value || typeof value !== "object") return;
	const item = value as AccessOffer;
	if (!Number.isSafeInteger(item.request) || item.request < 1 || typeof item.project !== "string" ||
		!/^[\w-]{1,72}$/u.test(item.project) || typeof item.session !== "string" || !/^[\w-]{1,80}$/u.test(item.session) ||
		!Array.isArray(item.scopes) || !item.scopes.length || !item.scopes.every(scope => Object.hasOwn(ACCESS_SCOPES, scope))) return;
	return item;
}

async function confirmAccess(ctx: ExtensionContext, offer: AccessOffer, lifetime: AbortSignal) {
	const seconds = signal(ACCESS_TIMEOUT / 1000);
	let tick: NodeJS.Timeout | undefined;
	let timeout: NodeJS.Timeout | undefined;
	let select: ((answer: AccessAnswer | undefined) => void) | undefined;
	try {
		return await ctx.ui.custom<AccessAnswer | undefined>((_host, _theme, _keys, done) => {
			select = done;
			const rows = [
				new UiNode("text", { text: tr`Cross-project authorization #${offer.request}`, style: "accent", wrap: "word" }),
				new UiNode("text", { text: tr`Requested by project ${offer.project}`, wrap: "word" }),
				new UiNode("text", { text: tr`Session ${offer.session}`, wrap: "word" }),
				new UiNode("text", { text: tr`Project permissions for both sides: ${offer.scopes.join(", ")}`, wrap: "word" }),
				new UiNode("text", { spans: () => [{ t: tr`[Y] Approve (default)   [N] Deny   ·   Auto-approve in ${seconds()}s`, s: "accent" }], wrap: "word" }),
			];
			return new UiNode("col", {
				onKey: (key: KeyEvent) => {
					if (key.kind !== "press") return true;
					const id = key.id.toLowerCase();
					if (id === "y" || id === "shift+y" || id === "enter") done("yes");
					if (id === "n" || id === "shift+n" || id === "escape" || id === "ctrl+c") done("no");
					return true;
				},
				children: rows,
			});
		}, { overlay: true, signal: lifetime, onHandle: handle => {
			const deadline = performance.now() + ACCESS_TIMEOUT;
			tick = setInterval(() => {
				if (!handle.closed) seconds.set(Math.max(0, Math.ceil((deadline - performance.now()) / 1000)));
			}, 250);
			timeout = setTimeout(() => select?.(handle.closed || lifetime.aborted ? undefined : "timeout"), ACCESS_TIMEOUT);
		} });
	} finally {
		clearInterval(tick);
		clearTimeout(timeout);
	}
}

function watchActor(path: string, changed: () => void, lost: () => void): FSWatcher | undefined {
	const target = basename(path);
	try {
		const watcher = watch(dirname(path), { persistent: false }, (_event, file) => {
			if (file === target || file === null) changed();
		});
		return watcher.on("error", lost).on("close", lost);
	} catch {
		lost();
	}
}

async function waitForEvent(path: string, seconds: number, lookup: () => Promise<NetworkResult>,
	attached: () => boolean, signal?: AbortSignal): Promise<NetworkResult> {
	const deadline = seconds ? AbortSignal.timeout(seconds * 1000) : undefined;
	let notify: (() => void) | undefined;
	let changed = false;
	let unavailable = false;
	const wake = () => { changed = true; notify?.(); };
	const lost = () => { unavailable = true; wake(); };
	const watcher = deadline ? watchActor(path, wake, lost) : undefined;
	deadline?.addEventListener("abort", wake, { once: true });
	signal?.addEventListener("abort", wake, { once: true });
	try {
		for (;;) {
			signal?.throwIfAborted();
			if (!attached()) return { status: "session_changed" };
			changed = false;
			const terminal = unavailable ? "watch_unavailable" : deadline?.aborted ? "timeout" : undefined;
			const result = await lookup();
			signal?.throwIfAborted();
			if (!attached()) return { status: "session_changed" };
			if (result.status !== "waiting" || !deadline) return result;
			if (terminal) return { status: terminal };
			if (!changed) {
				const next = Promise.withResolvers<void>();
				notify = next.resolve;
				await next.promise;
				notify = undefined;
			}
		}
	} finally {
		watcher?.close();
		deadline?.removeEventListener("abort", wake);
		signal?.removeEventListener("abort", wake);
	}
}

export function installNetwork(pi: ExtensionAPI, project: ProjectDriver, identity: NetworkActor) {
	const db = process.env.OMP_RU_NETWORK_DB;
	if (!db || !isAbsolute(db)) return;
	const argv = [project.python, "-B", join(dirname(project.driver), "research_network.py"), "--db", db,
		"--project", project.root, ...(project.knowledge ? ["--knowledge", project.knowledge] : [])];
	const env = { PATH: process.env.PATH, SYSTEMROOT: process.env.SYSTEMROOT, HOME: process.env.HOME,
		USERPROFILE: process.env.USERPROFILE, TEMP: process.env.TEMP, TMP: process.env.TMP,
		PYTHONIOENCODING: "utf-8", OMP_RU_NETWORK_DB: db, OMP_RU_KNOWLEDGE_DB: project.knowledge };
	const languageFile = join(getAgentDir(), "research-ultra-ui.json");
	let presence: Presence | undefined;
	let binding: Promise<Presence | undefined> = Promise.resolve(undefined);
	let waiting = false;
	let generation = 0;

	async function call(origin: ProjectActor, action: string, data: object, signal?: AbortSignal, timeout = 8000, ui = false) {
		const input = JSON.stringify({ origin, action, data });
		if (Buffer.byteLength(input) > 65536) throw new Error("Collaboration arguments exceed 64 KiB.");
		const bound = AbortSignal.timeout(timeout);
		const process = Bun.spawn([...argv, ui ? "access-ui" : "actor"], { cwd: project.root, env, stdin: new Blob([input]), stdout: "pipe", stderr: "pipe",
			signal: signal ? AbortSignal.any([signal, bound]) : bound });
		const [code, text, diagnostic] = await Promise.all([process.exited, new Response(process.stdout).text(), new Response(process.stderr).text()]);
		if (code !== 0) throw new Error(diagnostic.trim().slice(0, 240) || "The collaboration service did not complete the operation.");
		return JSON.parse(text) as NetworkResult;
	}

	function attached(ctx: ExtensionContext, active: Presence) {
		return presence === active && !active.lifetime.signal.aborted && ctx.sessionManager.getSessionId() === active.origin.session;
	}

	function reportAccess(ctx: ExtensionContext, result: NetworkResult) {
		const status = result.state;
		if (status === "already_granted") {
			ctx.ui.notify(tr("These project permissions are already granted."), "info");
			return;
		}
		const label = status === "stale" ? tr("policy changed") : tr(String(status));
		ctx.ui.notify(tr`Authorization #${result.request}: ${label}`, status === "stale" ? "warning" : "info");
	}

	function scanAccess(ctx: ExtensionContext, active: Presence) {
		if (!ctx.hasUI || ctx.mode !== "tui" || active.origin.role !== "main" || !attached(ctx, active)) return;
		active.accessDirty = true;
		if (active.accessBusy) return;
		active.accessBusy = true;
		const signal = active.lifetime.signal;
		void (async () => {
			while (active.accessDirty && attached(ctx, active)) {
				active.accessDirty = false;
				const result = await call(active.origin, "pending", {}, signal, 2000, true);
				if (!attached(ctx, active) || result.pending === null) continue;
				const offer = accessOffer(result.pending);
				if (!offer) throw new Error("Invalid authorization request.");
				setLanguage(await readLanguage(languageFile));
				if (!attached(ctx, active)) return;
				const answer = await confirmAccess(ctx, offer, signal);
				if (!answer || !await inProject(project, ctx) || !attached(ctx, active)) return;
				const decision = await call(active.origin, "decide", { request: offer.request, answer }, signal, 4000, true);
				if (!attached(ctx, active)) return;
				reportAccess(ctx, decision);
				active.accessDirty = true;
			}
		})().catch(() => {
			if (attached(ctx, active)) ctx.ui.notify(tr("Could not check or record cross-project authorization."), "warning");
		}).finally(() => { active.accessBusy = false; });
	}

	function reset() {
		generation++;
		const old = presence;
		presence = undefined;
		old?.lifetime.abort();
		old?.watcher?.close();
		return old;
	}

	function connect(ctx: ExtensionContext, origin: ProjectActor) {
		if (presence?.origin.session === origin.session) return Promise.resolve(presence);
		const currentGeneration = generation;
		const prior = binding;
		binding = prior.catch(() => undefined).then(async () => {
			if (generation !== currentGeneration) return;
			if (presence?.origin.session === origin.session) return presence;
			if (!await inProject(project, ctx) || generation !== currentGeneration || ctx.sessionManager.getSessionId() !== origin.session) return;
			const opened = await call(origin, "touch", { status: ctx.isIdle() ? "idle" : "running",
				model: ctx.model?.id, effort: pi.getThinkingLevel() });
			if (generation !== currentGeneration || ctx.sessionManager.getSessionId() !== origin.session ||
				typeof opened.signal !== "string" || !isAbsolute(opened.signal)) return;
			const next: Presence = { origin, path: opened.signal, dirty: true, accessDirty: false, accessBusy: false, lifetime: new AbortController() };
			presence = next;
			next.watcher = watchActor(next.path, () => { next.dirty = true; scanAccess(ctx, next); }, () => {
				next.dirty = true;
				next.watcher = undefined;
			});
			scanAccess(ctx, next);
			return next;
		});
		return binding;
	}

	function start(ctx: ExtensionContext) {
		const origin = identity(ctx);
		if (origin) void connect(ctx, origin).catch(() => {});
	}

	pi.on("session_start", (_event, ctx) => start(ctx));
	const reattach = (_event: unknown, ctx: ExtensionContext) => {
		const old = reset();
		if (old && old.origin.session !== ctx.sessionManager.getSessionId()) void call(old.origin, "touch", { status: "paused" }).catch(() => {});
		start(ctx);
	};
	pi.on("session_switch", reattach);
	pi.on("session_clear", reattach);
	pi.on("session_shutdown", async () => {
		const old = reset();
		if (old) await call(old.origin, "touch", { status: "closed" }, undefined, 1000).catch(() => {});
	});
	pi.on("agent_end", ({ willContinue, awaitingAsyncWork }, ctx) => {
		const active = presence;
		if (!active || active.origin.session !== ctx.sessionManager.getSessionId()) return;
		if (!active.watcher) scanAccess(ctx, active);
		void call(active.origin, "touch", { status: awaitingAsyncWork ? "waiting" : willContinue ? "running" : "idle" }, undefined, 1000).catch(() => {});
	});
	pi.on("before_agent_start", async (event, ctx) => {
		if (event.reason !== "prompt" || !presence?.dirty || presence.origin.session !== ctx.sessionManager.getSessionId()) return;
		const active = presence;
		active.dirty = false;
		try {
			const branch = ctx.sessionManager.getLeafId();
			const last = ctx.sessionManager.getBranch().findLast(entry => entry.type === "custom_message" && entry.customType === TIP);
			const details = last?.type === "custom_message" ? last.details : undefined;
			const cursor = details && typeof details === "object" && "event" in details ? details.event : undefined;
			const prior = typeof cursor === "number" && Number.isSafeInteger(cursor) ? cursor : undefined;
			const current = await call(active.origin, "wait", prior === undefined ? {} : { after: prior }, undefined, 800);
			if (presence !== active || active.origin.session !== ctx.sessionManager.getSessionId() ||
				ctx.sessionManager.getLeafId() !== branch || current.status !== "ready" || typeof current.event !== "number") return;
			return { message: { customType: TIP, display: false, details: { event: current.event },
				content: "Research Ultra has a committed collaboration notification. Open research_network inbox at a safe boundary." } };
		} catch {
			active.dirty = true;
		}
	});

	pi.registerCommand("network-access", {
		description: "请求跨项目协作授权 / Request cross-project authorization",
		async handler(args, ctx) {
			const origin = identity(ctx);
			if (!ctx.hasUI || ctx.mode !== "tui" || origin?.role !== "main") return;
			setLanguage(await readLanguage(languageFile));
			if (ctx.sessionManager.getSessionId() !== origin.session) return;
			const [target, value, extra] = args.trim().split(/\s+/u);
			if (!target) {
				ctx.ui.notify(tr`This session ID: ${origin.session}`, "info");
				return;
			}
			if (extra || (target === "status" && !/^[1-9]\d*$/u.test(value ?? ""))) {
				ctx.ui.notify(tr("Use /network-access <session-id> [scopes] or /network-access status <request-id>."), "warning");
				return;
			}
			try {
				const active = await connect(ctx, origin);
				if (!active || !attached(ctx, active)) return;
				const result = target === "status"
					? await call(origin, "access_status", { request: Number(value) }, active.lifetime.signal)
					: await call(origin, "access_request", { session: target, scopes: (value ?? ACCESS_DEFAULT).split(","), key: randomUUID() }, active.lifetime.signal);
				if (attached(ctx, active)) reportAccess(ctx, result);
			} catch (error) {
				if (ctx.sessionManager.getSessionId() === origin.session) ctx.ui.notify(error instanceof Error ? error.message : String(error), "warning");
			}
		},
	});

	const reply = (body: unknown, failed = false) => ({ content: [{ type: "text" as const, text: JSON.stringify(body) }], isError: failed });
	pi.registerTool({
		name: "research_network", label: "Authorized cross-session research", approval: "write", loadMode: "essential", strict: false,
		description: [
			"When asked to contact or get help from another project, use contact {project,text,key}. Use the project name the user gave (for example LVCN), put the actual shareable research question in text, and use one stable key for the request. This finds a main session from the project name, requests discovery and message permissions if needed, and delivers the question after approval.",
			"A contact with state sent has a committed message ID. Use wait {replyTo,seconds} and open the exact reply with inbox. Use access_status {request} for a pending decision. If the approved receipt has message:null, repeat contact with the original arguments and key. For ambiguous_project, use the full project name. Report unavailable or denied contacts to the user.",
			"Discover authorized projects and peers. Publish only deliberately released metadata through profile; use match to find peers for a specific scientific question. Preserve sealed first judgments.",
			"Use subscribe {tags,projects?} for released questions on exact topics from approved projects. An empty tags list removes the subscription. Open an opportunity by its inbox notice ID before offering help.",
			"Address exact actor IDs with send. Use a stable key per intent. Use inbox for pending entries and to read an exact message and replyTo for its explicit reply; ack after processing.",
			"Open a scoped request with a question, context, deliverable, acceptance and applicable RU-SKB versions. Respond in the receiving project. Bind a local unclaimed Todo revision and deliver its committed result. A dependency requires current independent acceptance.",
			"Use wait with a finite seconds bound and optional after cursor. Waiting returns durable IDs. Open the original evidence before acting. Team connects authorized peers on the same question.",
			"To request specific cross-project permissions, use access_request {session,scopes,key} with the exact receiving main-session ID. Only that terminal decides. Use access_status {request} for the result.",
		].join(" "),
		parameters: pi.zod.object({ operation: pi.zod.enum(OPERATIONS), data: pi.zod.record(pi.zod.string(), pi.zod.unknown()).optional() }),
		execute: async (_id, { operation, data }, signal, _update, ctx) => {
			const origin = identity(ctx);
			if (!origin) return reply({ error: "This Agent role is outside the collaboration network." }, true);
			const manager = ctx.sessionManager;
			const branch = manager.getLeafId();
			const attached = () => manager.getSessionId() === origin.session &&
				(branch === null || manager.getLeafId() === branch || manager.getBranch().some(entry => entry.id === branch));
			try {
				signal?.throwIfAborted();
				if (!await inProject(project, ctx) || !attached()) return reply({ error: "Session is outside the bound checkout." }, true);
				const active = await connect(ctx, origin);
				if (!active || !attached()) return reply({ status: "session_changed" });
				if (operation !== "wait") {
					const result = await call(origin, operation, data ?? {}, signal);
					if (operation === "contact" && result.state === "pending" && typeof result.request === "number" && !waiting && attached()) {
						waiting = true;
						try {
							const decision = await waitForEvent(active.path, CONTACT_WAIT_SECONDS, async () => {
								const receipt = await call(origin, "access_status", { request: result.request }, signal);
								return receipt.state === "pending" ? { status: "waiting" } : receipt;
							}, attached, signal);
							if (!attached()) return reply({ status: "session_changed" });
							if (typeof decision.message === "number") return reply({ ...decision, state: "sent", authorization: "approved" });
							if (decision.state === "approved") {
								const sent = await call(origin, "contact", data ?? {}, signal);
								return attached() ? reply(sent) : reply({ status: "session_changed" });
							}
							return reply(decision.state ? decision : { ...result, wait: decision.status });
						} finally {
							waiting = false;
						}
					}
					return attached() ? reply(result) : reply({ status: "session_changed" });
				}
				const { seconds = 60, ...query } = data ?? {};
				if (typeof seconds !== "number" || !Number.isSafeInteger(seconds) || seconds < 0 || seconds > 86400) {
					return reply({ error: "Set the wait bound to an integer from 0 to 86400 seconds." }, true);
				}
				if (waiting) return reply({ status: "already_waiting" });
				waiting = true;
				try {
					if (seconds) await call(origin, "touch", { status: "waiting" }, signal, 1000).catch(() => {});
					return reply(await waitForEvent(active.path, seconds, () => call(origin, "wait", query, signal), attached, signal));
				} finally {
					waiting = false;
				}
			} catch (error) {
				signal?.throwIfAborted();
				return reply({ error: error instanceof Error ? error.message : "Collaboration service unavailable." }, true);
			}
		},
	});
}
