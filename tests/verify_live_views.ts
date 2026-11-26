// Exercised by verify_live_views.py in a fresh, inference-free OMP profile.
import assert from "node:assert/strict";
import { createHash } from "node:crypto";
import { readFile, realpath, rename, writeFile } from "node:fs/promises";
import { basename, join } from "node:path";
import { buildParams } from "@oh-my-pi/pi-ai/providers/openai-responses";
import { AgentRegistry, type ExtensionAPI } from "@oh-my-pi/pi-coding-agent";
import { convertToLlm } from "@oh-my-pi/pi-coding-agent/session/messages";
import { getAgentDir } from "@oh-my-pi/pi-utils";
import { openWorkset } from "../assets/agent/research-ultra/clm_workset.ts";
import { describe } from "../assets/agent/research-ultra/cache_trace.ts";

const hash = (v: string | Uint8Array) => createHash("sha256").update(v).digest("hex");
const usage = { input: 0, output: 0, totalTokens: 0, cacheRead: 0, cacheWrite: 0,
	cost: { input: 0, output: 0, cacheRead: 0, cacheWrite: 0, total: 0 } };

export default function (pi: ExtensionAPI) {
	let providerPreparations = 0;
	pi.on("before_provider_request", () => { providerPreparations++; });
	pi.on("session_start", async (_event, ctx) => {
		let stage = "isolation";
		try {
			const root = process.env.RU_LIVE_VIEW_ROOT ?? "";
			assert.ok(basename(root).startsWith("RU live views "));
			assert.equal(await realpath(ctx.cwd), join(root, "work"));
			assert.equal(await realpath(getAgentDir()), join(root, "profile", "omp", "agent"));
			assert.equal(process.env.PIXEL_API_KEY, "ru-live-view-fixture-only");
			const manifest = join(ctx.cwd, "current.json");
			assert.equal(process.env.OMP_CLM_MANIFEST, manifest);
			const owner = AgentRegistry.global().get(ctx.agent.id)?.session;
			const model = ctx.model;
			assert.ok(owner && model?.api === "openai-responses" && model.id === "gpt-6.2-sol");
			const tool = owner.agent.state.tools.find(t => t.name === "research_view");
			assert.ok(tool);
			const journal = owner.sessionManager;
			const originalPath = join(ctx.cwd, "observation.txt");
			const bytes = await readFile(originalPath);
			const first = await openWorkset(manifest);
			assert.equal(first.liveRevision, "r1");
			let seq = 0;
			const toolText = (res: {content: { type: string; text?: string }[]}) => res.content.map(c => c.text ?? "").join("");
			const invoke = async (args: object, persist = false) => {
				const n = ++seq;
				const callId = `call_live_${n}|fc_live_${n}`;
				if (persist) journal.appendMessage({ role: "assistant", api: model.api, provider: model.provider, model: model.id,
					timestamp: 10 + 2 * n, usage, stopReason: "toolUse", content: [{ type: "toolCall", name: tool.name, id: callId, arguments: args }] });
				const result = await tool.execute(callId, args, undefined, undefined);
				if (persist) {
					journal.appendMessage({ role: "toolResult", toolName: tool.name, toolCallId: callId,
						timestamp: 11 + 2 * n, content: result.content, isError: false });
					owner.replaceMessagesFromSessionContext(owner.buildDisplaySessionContext().messages);
				}
				return JSON.parse(toolText(result));
			};
			const prepare = () => buildParams(model, { systemPrompt: ["A bounded scientific review."],
				messages: convertToLlm(owner.buildDisplaySessionContext().messages, model),
				tools: [{ name: tool.name, description: tool.description, parameters: tool.parameters }] },
				{ reasoning: "max", sessionId: "ru-live-test" }, undefined).params;
			journal.appendMessage({ role: "user", content: "Review the currently released study controls.", timestamp: 1 });
			owner.replaceMessagesFromSessionContext(owner.buildDisplaySessionContext().messages);
			stage = "first-publication";
			const v1 = await invoke({ action: "focus", phase: "decision" }, true);
			assert.equal(v1.status, "ready");
			assert.equal(v1.records[0].acquisition, "run-x");
			const prefix = describe(prepare()).current;
			stage = "publication-advance";
			await rename(join(ctx.cwd, "published-r2.json"), manifest);
			assert.deepEqual(await readFile(originalPath), bytes);
			assert.equal((await first.render("active", ctx.getContextUsage())).status, "unavailable");
			const catalog = await invoke({ action: "inspect" });
			assert.equal(catalog.revision, "r2");
			assert.equal(catalog.selected, null);
			assert.equal((await invoke({ action: "recall" })).status, "unknown_view");
			const withdrawn = await invoke({ action: "focus", phase: "revoked" });
			assert.equal(withdrawn.status, "unavailable");
			assert.ok(!Object.hasOwn(withdrawn, "records"));
			const v2 = await invoke({ action: "focus", phase: "decision" }, true);
			assert.equal(v2.status, "ready");
			assert.equal(v2.revision, "r2");
			assert.deepEqual(v2.records.map(({acquisition, subject, text}: {acquisition:string;subject:string;text:string}) =>
				[acquisition, subject, text]), [["run-y", "sample", "PASS\n"], ["revision-two", "sample", "Withdraw run-x.\n"]]);
			const next = prepare();
			assert.equal(describe(next, prefix).summary.appendedOnly, true);
			assert.ok(Array.isArray(next.input));
			for (const call of [1, seq]) {
				assert.ok(next.input.some(item => item.type === "function_call" && item.call_id === `call_live_${call}`));
				assert.ok(next.input.some(item => item.type === "function_call_output" && item.call_id === `call_live_${call}`));
			}
			stage = "phase-headroom";
			const nativeUsage = owner.getContextUsage;
			let probes = 0;
			try {
				owner.getContextUsage = () => ({ tokens: 1000, contextWindow: 5000, percent: 20 });
				assert.equal((await invoke({ action: "recall", phase: "decision" })).status, "ready");
				const tight = await invoke({ action: "recall", phase: "review" });
				assert.equal(tight.status, "over_budget");
				assert.ok(!Object.hasOwn(tight, "records"));
				owner.getContextUsage = () => ++probes === 1 ? { tokens: 1000, contextWindow: 5000, percent: 20 } :
					{ tokens: 4500, contextWindow: 5000, percent: 90 };
				assert.equal((await invoke({ action: "recall", phase: "decision" })).status, "over_budget");
				stage = "native-progress-marker";
				for (const ownsMarker of [true, false]) {
					let journaled = false;
					owner.getContextUsage = () => {
						if (!journaled) {
							journaled = true;
							journal.appendCustomEntry("tool_execution_start", { toolCallId: ownsMarker
								? `call_live_${seq}|fc_live_${seq}` : "call_different|fc_different" });
						}
						return { tokens: 1000, contextWindow: 5000, percent: 20 };
					};
					const admission = await invoke({ action: "recall", phase: "decision" });
					assert.equal(admission.status, ownsMarker ? "ready" : "branch_advanced_retry_if_needed");
					if (!ownsMarker) assert.ok(!Object.hasOwn(admission, "records"));
				}
			} finally { owner.getContextUsage = nativeUsage; }
			stage = "invalid-authority";
			await writeFile(manifest, "{}\n");
			assert.equal((await invoke({ action: "recall", phase: "decision" })).status, "publication_unavailable");
			assert.equal(hash(await readFile(originalPath)), hash(bytes));
			assert.equal(providerPreparations, 0);
			process.stdout.write(`RU_LIVE_VIEW ${JSON.stringify({ ok: true, providerPreparations, staleRefused: true,
				withdrawalAtomic: true, identicalTextDifferentAcquisition: true, prefixPreserved: true,
				phaseReserveEnforced: true, headroomRechecked: true, unrelatedBranchAdvanceRefused: true })}\n`);
		} catch (e) {
			process.stdout.write(`RU_LIVE_VIEW ${JSON.stringify({ ok: false, stage,
				message: e instanceof Error ? e.message.split("\n")[0] : "failed" })}\n`);
		}
	});
}
