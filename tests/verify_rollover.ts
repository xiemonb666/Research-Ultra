// Opt-in verification for a disposable profile and journal only.
import assert from "node:assert/strict";
import { realpath, writeFile } from "node:fs/promises";
import { basename, dirname, isAbsolute, join } from "node:path";
import { buildParams } from "@oh-my-pi/pi-ai/providers/openai-responses";
import { AgentRegistry } from "@oh-my-pi/pi-coding-agent";
import type { ExtensionAPI } from "@oh-my-pi/pi-coding-agent";
import { lookup } from "@oh-my-pi/pi-coding-agent/config/registry";
import { convertToLlm } from "@oh-my-pi/pi-coding-agent/session/messages";
import { getAgentDir } from "@oh-my-pi/pi-utils";
import { describe } from "../assets/agent/research-ultra/cache_trace.ts";

const priorEvidence = "Old raw control: unit conversion made a negative result reverse the provisional trend.";
const currentEvidence = "Most recent control tool output: observation status is unresolved.";
const revision = "Current notebook: ask for the old raw control before deciding. Do not submit on the provisional trend.";
const superseded = "Superseded notebook: check the prior calculation.";
const callId = "call_nativecontrol";
const call = `${callId}|fc_nativecontrol`;
const usage = { input: 0, output: 0, cacheRead: 0, cacheWrite: 0, totalTokens: 0,
	cost: { input: 0, output: 0, cacheRead: 0, cacheWrite: 0, total: 0 } };

export default function (pi: ExtensionAPI) {
	let providerPrepares = 0;
	pi.on("before_provider_request", () => {
		providerPrepares++;
		throw new Error("Network inference is not part of the fixture");
	});
	pi.on("session_start", async (_event, ctx) => {
		let step = "host";
		let blockedPosts = 0;
		const priorFetch = globalThis.fetch;
		globalThis.fetch = new Proxy(priorFetch, {
			apply(target, self, args) {
				const method = args[1]?.method ?? (args[0] instanceof Request ? args[0].method : "GET");
				if (String(method).toUpperCase() === "POST") {
					blockedPosts++;
					throw new Error("Stop: provider POST in offline fixture");
				}
				return Reflect.apply(target, self, args);
			},
		});
		try {
			const root = process.env.RU_NATIVE_WINDOW_ROOT;
			const mode = process.env.RU_NATIVE_WINDOW_MODE;
			assert.ok(root && isAbsolute(root) && basename(root).startsWith("RU native window "));
			assert.ok(mode === "rollover" || mode === "reopen");
			const privateRoot = await realpath(root);
			assert.equal(await realpath(ctx.cwd), join(privateRoot, "fixture"));
			assert.equal(await realpath(getAgentDir()), join(privateRoot, "profile", "omp", "agent"));
			assert.equal(process.env.PIXEL_API_KEY, "research-ultra-check-not-a-credential");
			const owner = AgentRegistry.global().get(ctx.agent.id)?.session;
			const model = ctx.model;
			assert.ok(owner && model?.api === "openai-responses");
			assert.equal(lookup("compaction.experimentalContextManagement")?.get(owner.settings), true);
			const registry = owner.agent.state.tools;
			const notes = registry.find(t => t.name === "context_notes");
			const read = registry.find(t => t.name === "read");
			assert.ok(notes && read && registry.some(t => t.name === "new_context") && registry.some(t => t.name === "grep"));
			const manager = owner.sessionManager;
			const journalDir = join(privateRoot, "fixture-sessions");
			assert.equal(await realpath(manager.getSessionDir()), journalDir);
			const existingFile = manager.getSessionFile();
			if (existingFile) assert.equal(await realpath(dirname(existingFile)), journalDir);
			const getPrepared = () => buildParams(model, {
				systemPrompt: ["Offline native rollover scientific verification."],
				messages: convertToLlm(owner.buildDisplaySessionContext().messages, model),
				tools: [{ name: read.name, description: read.description, parameters: read.parameters }],
			}, { reasoning: "max", sessionId: "ru-native-window" }, undefined).params;
			let keepItemCount: number | null = null;
			let compactedItemCount: number | null = null;
			let revisionCommonItems: number | null = null;
			if (mode === "rollover") {
				step = "write-notebook";
				assert.equal(manager.getBranch().some(entry => entry.type === "message"), false);
				const completed = (text: string, timestamp: number) => ({
					role: "assistant" as const, api: model.api, model: model.id, provider: model.provider,
					usage, stopReason: "stop" as const, timestamp, content: [{ type: "text" as const, text }],
				});
				manager.appendMessage({ role: "user", content: "Evaluate a theorem with qualified observations.", timestamp: 1 });
				manager.appendMessage(completed(priorEvidence, 2));
				for (let i = 0; i < 4; i++) {
					manager.appendMessage({ role: "user", content: `Review a different archived proof branch ${i}`, timestamp: 3 + i * 2 });
					const branch = Array.from({ length: 70 }, (_, j) => `Intermediate tool note ${i}:${j} requires separate consistency verification.`);
					manager.appendMessage(completed(branch.join("\n"), 4 + i * 2));
				}
				manager.appendMessage({ role: "user", content: "Inspect the final local feasibility control.", timestamp: 18 });
				manager.appendMessage({ ...completed("", 19), stopReason: "toolUse",
					content: [{ type: "toolCall", id: call, name: "read", arguments: { path: "proof.control" } }] });
				manager.appendMessage({ role: "toolResult", toolCallId: call, toolName: "read",
					content: [{ type: "text", text: currentEvidence }], isError: false, timestamp: 20 });
				await notes.execute("note-old", { text: superseded }, undefined, undefined);
				const firstState = getPrepared();
				await notes.execute("note-current", { text: revision }, undefined, undefined);
				const keep = getPrepared();
				revisionCommonItems = describe(keep, describe(firstState).current).summary.stablePreparedItems;
				assert.ok(Array.isArray(firstState.input) && revisionCommonItems !== null);
				assert.ok(revisionCommonItems < firstState.input.length);
				assert.ok(JSON.stringify(keep.input).includes(priorEvidence));
				owner.replaceMessagesFromSessionContext(owner.buildDisplaySessionContext().messages);
				step = "native-rollover";
				const result = await owner.compact();
				assert.equal((result.details as { kind: string }).kind, "experimental-context-rollover");
				const rebuilt = getPrepared();
				assert.ok(Array.isArray(keep.input) && Array.isArray(rebuilt.input));
				keepItemCount = keep.input.length;
				compactedItemCount = rebuilt.input.length;
				assert.ok(compactedItemCount < keepItemCount);
				assert.equal(describe(rebuilt, describe(keep).current).summary.appendedOnly, false);
				await manager.flush();
				const file = manager.getSessionFile();
				assert.ok(file);
				assert.equal(await realpath(dirname(file)), journalDir);
				await writeFile(join(privateRoot, "locator"), file, { flag: "wx" });
			}
			step = "history-and-recovery";
			const rehydrated = getPrepared();
			const result = await read.execute("recover", { path: "history://current/full" }, undefined, undefined);
			const raw = result.content.filter(block => block.type === "text").map(block => block.text).join(" ");
			const preparedBody = JSON.stringify(rehydrated.input);
			assert.ok(preparedBody.includes(revision) && !preparedBody.includes(superseded) && !preparedBody.includes(priorEvidence));
			assert.ok(raw.includes(priorEvidence));
			assert.ok(Array.isArray(rehydrated.input));
			const toolCall = rehydrated.input.some(item => item.type === "function_call" && item.call_id === callId);
			const toolResult = rehydrated.input.find(item => item.type === "function_call_output" && item.call_id === callId);
			assert.ok(toolCall && toolResult && JSON.stringify(toolResult).includes(currentEvidence));
			assert.equal(providerPrepares, 0);
			assert.equal(blockedPosts, 0);
			console.log(`RU_WINDOW ${JSON.stringify({ ok: true, mode, keepItemCount, compactedItemCount, revisionCommonItems,
				oldRawControlRecovered: true, latestNotebook: true, toolPairRetained: true, providerPrepares, blockedPosts })}`);
		} catch {
			console.log(`RU_WINDOW ${JSON.stringify({ ok: false, step })}`);
		} finally {
			globalThis.fetch = priorFetch;
		}
	});
}