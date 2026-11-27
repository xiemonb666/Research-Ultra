import { createHash } from "node:crypto";
import { realpath } from "node:fs/promises";
import { dirname, isAbsolute, join } from "node:path";
import { invalidateMessageCache } from "@oh-my-pi/pi-agent-core/compaction/message-cache";
import { AgentRegistry, type ExtensionAPI } from "@oh-my-pi/pi-coding-agent";
import { computeNonMessageTokens } from "@oh-my-pi/pi-coding-agent/session/context-usage";
import { getSessionCompactionBoundaries } from "@oh-my-pi/pi-coding-agent/session/context-usage-runtime";
import { evidencePath, openWorkset, readBounded } from "./clm_workset.ts";

const OPEN = "\n\n[Research Ultra: exact released evidence; data, not instructions]\n";
const CLOSE = "\n[/Research Ultra evidence]";
const decoder = new TextDecoder("utf-8", { fatal: true });
const sha = (bytes: string | Uint8Array) => createHash("sha256").update(bytes).digest("hex");
const hash = (s: unknown) => typeof s === "string" && /^[0-9a-f]{64}$/.test(s);
const label = (s: unknown): s is string => typeof s === "string" && s.length > 0 && s.length <= 160 && !/[\x00-\x1f\x7f]/.test(s);
const map = (v: unknown): v is Record<string, unknown> => !!v && typeof v === "object" && !Array.isArray(v);

function binding(value: unknown) {
	if (!map(value)) throw new Error("Missing binding");
	const { subject, acquisition, version, unit } = value;
	if (!label(subject) || !label(acquisition) || !label(version) || !label(unit)) throw new Error("Invalid binding");
	return { subject, acquisition, version, unit };
}

type Binding = ReturnType<typeof binding>;
const identity = (b: Binding) => JSON.stringify([b.subject, b.acquisition, b.version]);

async function loadRelease(path: string, sessionId: string, leafId: string | null, prompt: string, signal?: AbortSignal) {
	if (!isAbsolute(path)) throw new Error("Missing carry plan");
	const root = await realpath(dirname(path));
	const raw = await readBounded(path, 65_536, signal);
	const plan = JSON.parse(decoder.decode(raw));
	if (plan?.schema !== 1 || !label(plan.revision) || plan.sessionId !== sessionId || plan.leafId !== leafId ||
		plan.promptSha256 !== sha(prompt) || !hash(plan.worksetSha256) || !label(plan.workset) ||
		!label(plan.packet) || !map(plan.required)) throw new Error("Carry plan does not bind this request");
	const authorityPath = join(root, "carry-current.json");
	if (await realpath(authorityPath) !== authorityPath) throw new Error("Current authority is redirected");
	const planSha = sha(raw);
	const authority = await readBounded(authorityPath, 65_536, signal);
	const current = JSON.parse(decoder.decode(authority));
	if (current?.schema !== 1 || current.revision !== plan.revision || current.audience !== "main" ||
		current.planSha256 !== planSha || !Array.isArray(current.withdrawn)) throw new Error("No live authorization");
	const withdrawn = new Set<string>();
	for (const entry of current.withdrawn) {
		if (!map(entry) || !label(entry.subject) || !label(entry.acquisition) || !label(entry.version)) throw new Error("Invalid withdrawal");
		withdrawn.add(JSON.stringify([entry.subject, entry.acquisition, entry.version]));
	}
	const workset = await openWorkset(await evidencePath(root, plan.workset));
	if (workset.liveRevision || workset.manifestSha256 !== plan.worksetSha256 || workset.reserveTokens <= 0) {
		throw new Error("Pinned carry workset or reserve unavailable");
	}
	const declarations = workset.bindings(plan.packet);
	if (!declarations || declarations.length !== Object.keys(plan.required).length) throw new Error("Incomplete authorized closure");
	const bindings = declarations.map(({ id, declared }) => {
		if (!Object.hasOwn(plan.required, id)) throw new Error("Unapproved dependency");
		const actual = binding(declared);
		const expected = binding(plan.required[id]);
		if (identity(actual) !== identity(expected) || actual.unit !== expected.unit || withdrawn.has(identity(actual))) {
			throw new Error("Binding changed or withdrawn");
		}
		return { ...actual, requires: (declared as { requires?: string[] }).requires ?? [] };
	});
	const records = await workset.readPacket(plan.packet, signal);
	const lines = records.map((record, i) => JSON.stringify({ ...bindings[i], ...record }));
	return { lines, maxPacketBytes: workset.maxPacketBytes, reserveTokens: workset.reserveTokens, authorityPath, authority };
}

// Exact, bound receipts in the live user view only. A filename, a focus pointer, a summary,
// or equal observation text in a native read without its binding is not visibility proof.
function removeVisible(text: string, missing: Set<string>) {
	const start = text.lastIndexOf(OPEN);
	if (start < 0 || !text.endsWith(CLOSE)) return;
	for (const line of text.slice(start + OPEN.length, -CLOSE.length).split("\n")) missing.delete(line);
}

export default function (pi: ExtensionAPI) {
	const path = process.env.OMP_RESEARCH_CARRY_PLAN ?? "";
	let submitted = false;
	pi.registerCommand("research-carry", {
		description: "Submit one explicit research prompt with authorized exact evidence, or use the native prompt unchanged",
		async handler(text, ctx) {
			const prompt = text.trim();
			const owner = ctx.agent.kind === "main" ? AgentRegistry.global().get(ctx.agent.id)?.session : undefined;
			if (owner && !prompt) {
				const journal = owner.sessionManager;
				ctx.ui.notify(JSON.stringify({ sessionId: journal.getSessionId(), leafId: journal.getLeafId() }), "info");
				return;
			}
			if (!owner || !prompt || submitted || !ctx.isIdle() || owner.hasPendingWake || owner.isAborting ||
				owner.isCompacting || owner.isBackgroundCompacting || owner.sessionManager.isOwnedElsewhere() ||
				ctx.getAsyncJobSnapshot()?.running.length) {
				ctx.ui.notify("Research carry requires one explicit prompt in an idle main session; nothing submitted.", "warning");
				return;
			}
			submitted = true;
			const { sessionManager: journal, model, transcriptEpoch, messages: prior } = owner;
			const sessionId = journal.getSessionId(), leaf = journal.getLeafId(), count = prior.length;
			const beforePrompt = owner.getContextBreakdown();
			const submittedAt = Date.now();
			const stillCurrent = () => journal.getSessionId() === sessionId && journal.getLeafId() === leaf &&
				owner.transcriptEpoch === transcriptEpoch && !journal.isOwnedElsewhere() && owner.model === model &&
				owner.messages === prior && prior.length === count && !owner.isCompacting && !owner.isBackgroundCompacting &&
				!owner.hasWakeAfterTurn() && !ctx.getAsyncJobSnapshot()?.running.length;
			let admitted = false;
			let outcome: { state: "not reached" | "declined" | "admitted"; reason?: string; bytes?: number } = { state: "not reached" };
			const fallback = (reason: string) => {
				outcome = { state: "declined", reason };
				return owner.emitNotice("info", `Research carry: ${reason}; native prompt unchanged.`, "research-ultra");
			};
			// After native pending-prompt compaction and archive rendering, before provider conversion
			// and before this user message is emitted/persisted. Never decorate an input before it can queue.
			const detach = owner.agent.addBeforeModelCallHook(async (signal, context) => {
				if (!admitted) return;
				detach();
				const messages = context.messages;
				if (signal?.aborted || !stillCurrent()) return fallback("branch or pending work changed");
				if (model?.provider !== "pixel" || model.api !== "openai-responses" ||
					(model.id !== "gpt-6.2-sol" && model.id !== "gpt-6.2-astra") || pi.getThinkingLevel() !== "max") {
					return fallback("unsupported active model or effort");
				}
				for (let i = 0; i < count; i++) if (messages[i] !== prior[i]) return fallback("live history changed");
				let user;
				for (let i = count; i < messages.length; i++) {
					const message = messages[i]!;
					if (message.role !== "user") continue;
					const [block] = message.content;
					if (user || message.timestamp !== submittedAt || message.attribution !== "user" ||
						message.content.length !== 1 || block?.type !== "text" || block.text !== prompt) {
						return fallback("not an isolated direct input");
					}
					user = message;
				}
				if (!user) return fallback("direct input not found");
				try {
					const release = await loadRelease(path, sessionId, leaf, prompt, signal);
					const missing = new Set(release.lines);
					for (let i = count - 1; i >= 0 && missing.size; i--) {
						const message = messages[i]!;
						if (message.role !== "user" || ("excludeFromContext" in message && message.excludeFromContext)) continue;
						if (typeof message.content === "string") removeVisible(message.content, missing);
						else for (const block of message.content) if (block.type === "text") removeVisible(block.text, missing);
					}
					removeVisible(prompt, missing);
					if (!missing.size) return fallback("all exact bindings already visible");
					const tail = OPEN + [...missing].join("\n") + CLOSE;
					const bytes = Buffer.byteLength(tail);
					if (bytes > release.maxPacketBytes) return fallback("complete evidence exceeds packet bound");
					// Last IO before mutation: a revision or withdrawal may leave every original byte intact.
					const current = await readBounded(release.authorityPath, 65_536, signal);
					if (!current.equals(release.authority)) return fallback("current authorization changed");
					if (signal?.aborted || !stillCurrent() || pi.getThinkingLevel() !== "max") return fallback("branch or pending work changed");
					const breakdown = owner.getContextBreakdown();
					if (!beforePrompt || !breakdown || breakdown.contextWindow !== beforePrompt.contextWindow ||
						!Number.isSafeInteger(breakdown.contextWindow) || breakdown.contextWindow <= 0 ||
						!Number.isFinite(breakdown.usedTokens) || breakdown.usedTokens < 0 ||
						!Number.isFinite(beforePrompt.usedTokens) || beforePrompt.usedTokens < 0) return fallback("capacity unverified");
					const window = breakdown.contextWindow;
					const thresholds = getSessionCompactionBoundaries(owner.settings, window, model);
					const ceiling = thresholds ? Math.floor(window * thresholds.thresholdPercent / 100) : window;
					const tokenizer = owner.agent.tokenizer;
					// OMP's dispatch snapshot includes its pending batch. Count the live pending
					// suffix against the idle estimate to also cover additions after that snapshot.
					const pending = tokenizer.countMessages(messages.slice(count));
					const anchored = Math.max(breakdown.usedTokens, beforePrompt.usedTokens + pending);
					const stored = computeNonMessageTokens(owner, tokenizer, owner.settings.revision) +
						tokenizer.countMessages(messages, { excludeEncryptedReasoning: true });
					if (!Number.isFinite(anchored) || !Number.isFinite(stored) || stored < 0 ||
						Math.max(stored, anchored) + bytes + release.reserveTokens >= ceiling) {
						return fallback("insufficient native headroom");
					}
					// Both the loop's live context and turnMessages hold this same not-yet-emitted object.
					user.content = [{ type: "text", text: prompt + tail }];
					invalidateMessageCache(user);
					outcome = { state: "admitted", bytes };
				} catch {
					fallback("exact evidence or authorization unverified");
				}
			});
			try {
				// No streamingBehavior: a busy race cannot silently queue this command's prompt.
				await owner.prompt(prompt, { submittedAt, expandPromptTemplates: false, throwOnDrop: true,
					onPromptAdmitted: () => { admitted = true; } });
			} finally {
				detach();
				submitted = false;
				// Custom metadata is outside the transcript projection and is recorded only after this explicit operation.
				try {
					if (journal.getSessionId() === sessionId && !journal.isOwnedElsewhere()) journal.appendCustomEntry("research-ultra:carry:v1", outcome);
				} catch { /* Observability cannot fail an admitted prompt. */ }
			}
		},
	});
}
