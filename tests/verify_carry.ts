// Run only with verify_carry.py's isolated, non-forwarding Responses endpoint.
import assert from "node:assert/strict";
import { createHash } from "node:crypto";
import { realpath, writeFile } from "node:fs/promises";
import { basename, join } from "node:path";
import { AgentRegistry, type ExtensionAPI } from "@oh-my-pi/pi-coding-agent";
import { computeNonMessageTokens } from "@oh-my-pi/pi-coding-agent/session/context-usage";
import { getAgentDir } from "@oh-my-pi/pi-utils";

const credential = "ru-carry-local-fixture";
const sha = (v: string) => createHash("sha256").update(v).digest("hex");
const observation = "Observation v1: calibration signal is 7.25 mV.\r\n";
const control = "Independent negative control is 0.00 mV.\n";
const observed = { subject: "sample-alpha", acquisition: "meter-102", version: "v1", unit: "mV" };
const reference = { subject: "control-alpha", acquisition: "meter-103", version: "v1", unit: "mV" };
const usage = { input: 0, output: 0, cacheRead: 0, cacheWrite: 0, totalTokens: 0,
	cost: { input: 0, output: 0, cacheRead: 0, cacheWrite: 0, total: 0 } };
const pendingReserve = 4_000;
const pendingPacketLimit = 1_024;
const compactionThreshold = 100_000;

export default function (pi: ExtensionAPI) {
	const root = process.env.RU_CARRY_FIXTURE ?? "";
	const caseOf = (text: string) => text.match(/^Local evidence check: ([a-z-]+)$/)?.[1];
	let ready = false;
	let includePendingCompanion = false;
	pi.on("tool_call", () => {
		process.stdout.write("RU_CARRY_UNEXPECTED_TOOL\n");
		return { block: true, reason: "Local verifier does not run model-selected tools" };
	});
	pi.on("session_start", async (_event, ctx) => {
		try {
			assert.ok(basename(root).startsWith("RU carry "));
			assert.equal(await realpath(ctx.cwd), await realpath(join(root, "work")));
			assert.equal(await realpath(getAgentDir()), await realpath(join(root, "profile", "omp", "agent")));
			assert.equal(ctx.model?.baseUrl, process.env.RU_CARRY_LOOPBACK);
			assert.equal(ctx.model?.id, "gpt-6.2-sol");
			assert.equal(process.env.PIXEL_API_KEY, credential);
			assert.equal(pi.getThinkingLevel(), "max");
			const owner = AgentRegistry.global().get(ctx.agent.id)?.session;
			assert.ok(owner);
			const manager = owner.sessionManager;
			if (process.env.RU_CARRY_RESUME === "1") {
				assert.ok(manager.getBranch().some(e => e.type === "message" && e.message.role === "toolResult"));
			} else {
				const callId = "call_carry_seed|fc_carry_seed";
				manager.appendMessage({ role: "user", content: "Archive the unbound diagnostic.", timestamp: 101 });
				manager.appendMessage({ role: "assistant", timestamp: 102, api: "openai-responses", provider: "pixel",
					model: "gpt-6.2-sol", stopReason: "toolUse", usage,
					content: [{ type: "toolCall", name: "read", id: callId, arguments: { path: "observation.txt:1:raw" } }] });
				manager.appendMessage({ role: "toolResult", content: [{ type: "text", text: observation }],
					timestamp: 103, toolName: "read", toolCallId: callId, isError: false });
				manager.appendMessage({ role: "assistant", timestamp: 104, api: "openai-responses", provider: "pixel",
					model: "gpt-6.2-sol", stopReason: "stop", usage,
					content: [{ type: "text", text: "This receipt has no verified acquisition binding." }] });
				owner.replaceMessagesFromSessionContext(owner.buildDisplaySessionContext().messages);
			}
			owner.agent.addBeforeModelCallHook((_signal, context) => {
				if (!includePendingCompanion) return;
				includePendingCompanion = false;
				// Introduce a companion after the direct prompt snapshot at the same native boundary.
				const companion = { role: "developer" as const, content: "Pending fixture companion" + " detail".repeat(6_000),
					attribution: "agent" as const, timestamp: Date.now() };
				const before = owner.getContextBreakdown();
				const withPending = owner.getContextBreakdown({ pendingMessages: [companion] });
				assert.ok(before?.anchored && withPending);
				context.messages.push(companion);
				const tokenizer = owner.agent.tokenizer;
				const local = computeNonMessageTokens(owner, tokenizer, owner.settings.revision) +
					tokenizer.countMessages(context.messages, { excludeEncryptedReasoning: true });
				assert.ok(Math.max(local, before.usedTokens) + pendingReserve + pendingPacketLimit < compactionThreshold);
				assert.ok(withPending.usedTokens + pendingReserve >= compactionThreshold);
				process.stdout.write(`RU_CARRY_CAPACITY ${JSON.stringify({ beforeCompanion: before.usedTokens,
					withPending: withPending.usedTokens, local, threshold: compactionThreshold })}\n`);
			});
			await writeFile(join(ctx.cwd, "observation.txt"), observation);
			await writeFile(join(ctx.cwd, "control.txt"), control);
			ready = true;
			process.stdout.write("RU_CARRY_READY\n");
		} catch (error) {
			process.stderr.write(`RU_CARRY_SETUP ${error instanceof Error ? error.message : "failed"}\n`);
			process.exit(2);
		}
	});
	pi.on("before_agent_start", async (event, ctx) => {
		assert.ok(ready);
		const test = caseOf(event.prompt);
		if (!test || test === "ordinary") return;
		const owner = AgentRegistry.global().get(ctx.agent.id)?.session;
		assert.ok(owner);
		const manager = owner.sessionManager;
		const selected = test === "independent" ? { ...observed, acquisition: "meter-104" } :
			test === "pending-capacity" ? { ...observed, acquisition: "meter-105" } : observed;
		const workset = JSON.stringify({ schema: 2, maxPacketBytes: test === "pending-capacity" ? pendingPacketLimit : 4096,
			reserveTokens: test === "pending-capacity" ? pendingReserve : test === "capacity" ? 100_000_000 : 1200,
			evidence: {
				control: { ...reference, file: "control.txt", sha256: sha(control), lines: test === "incomplete" ? [1, 2] : [1, 1] },
				observation: { ...selected, ...(test === "opposite-subject" ? { subject: "sample-beta" } : {}),
					file: "observation.txt", sha256: sha(observation), lines: [1, 1], requires: ["control"] },
			}, packets: { required: ["observation"] } });
		const plan = JSON.stringify({ schema: 1, revision: test,
			sessionId: manager.getSessionId(), leafId: manager.getLeafId(), promptSha256: sha(event.prompt),
			workset: "workset.json", worksetSha256: sha(workset), packet: "required",
			required: { control: reference, observation: selected } });
		await writeFile(join(ctx.cwd, "workset.json"), workset);
		await writeFile(join(ctx.cwd, "carry-plan.json"), plan);
		await writeFile(join(ctx.cwd, "carry-current.json"), JSON.stringify({ schema: 1, audience: "main",
			revision: test === "stale" ? "new-release" : test, planSha256: sha(plan), withdrawn: test === "withdrawn" ? [observed] : [] }));
		if (test === "branch-changed") manager.appendCustomEntry("fixture:advanced-branch", { case: test });
		if (test === "pending-capacity") includePendingCompanion = true;
		if (test === "unknown-capacity") {
			const original = owner.getContextBreakdown;
			owner.getContextBreakdown = () => undefined;
			pi.on("after_provider_response", () => { owner.getContextBreakdown = original; });
		}
	});
	pi.on("after_provider_response", () => {
		process.stdout.write("RU_CARRY_RESPONSE\n");
	});
}
