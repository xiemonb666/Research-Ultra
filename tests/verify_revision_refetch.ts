// Local no-prompt paired replay. Use only the scratch profile created by the Python driver.
import assert from "node:assert/strict";
import { createHash } from "node:crypto";
import { realpath, writeFile } from "node:fs/promises";
import { basename, dirname, isAbsolute, join } from "node:path";
import type { Message } from "@oh-my-pi/pi-ai";
import { buildParams } from "@oh-my-pi/pi-ai/providers/openai-responses";
import { AgentRegistry } from "@oh-my-pi/pi-coding-agent";
import type { AgentToolResult, ExtensionAPI } from "@oh-my-pi/pi-coding-agent";
import { convertToLlm } from "@oh-my-pi/pi-coding-agent/session/messages";
import { getAgentDir } from "@oh-my-pi/pi-utils";
import { describe } from "../assets/agent/research-ultra/cache_trace.ts";

const usage = { input: 0, output: 0, totalTokens: 0, cacheRead: 0, cacheWrite: 0,
	cost: { input: 0, output: 0, cacheRead: 0, cacheWrite: 0, total: 0 } };
const text = (result: AgentToolResult) => result.content.map(block => block.type === "text" ? block.text : "").join("");
const hash = (value: string) => createHash("sha256").update(value).digest("hex");

function responseRecords(output: unknown, useView: boolean) {
	assert.equal(typeof output, "string");
	const body = output as string;
	if (useView) {
		const packet = JSON.parse(body);
		assert.equal(packet.status, "ready");
		return { manifest: packet.manifestSha256, records: packet.records.map((r: { text: string }) => JSON.parse(r.text)) };
	}
	assert.match(body, /^Note: interpreted as 4 paths:/);
	return { manifest: null, records: body.split("\n").filter(line => line.startsWith("{")).map(line => JSON.parse(line)) };
}

export default function (pi: ExtensionAPI) {
	let preparations = 0;
	pi.on("before_provider_request", () => {
		preparations++;
		throw new Error("Provider preparation is not authorized in the local replay");
	});
	pi.on("session_start", async (_event, ctx) => {
		let step = "scratch-guards";
		try {
			const hint = process.env.RU_REVISION_ROOT;
			const id = process.env.RU_REVISION_ARM;
			assert.ok(hint && isAbsolute(hint) && basename(hint).startsWith("RU revision pair "));
			assert.ok(id && /^(seed|(?:affected|unaffected)-(?:native|recall))$/.test(id));
			const root = await realpath(hint);
			assert.equal(await realpath(ctx.cwd), join(root, "fixture"));
			assert.equal(await realpath(getAgentDir()), join(root, "profile", "omp", "agent"));
			assert.equal(process.env.PIXEL_API_KEY, "research-ultra-check-not-a-credential");
			const manifest = await realpath(process.env.OMP_CLM_MANIFEST!);
			assert.equal(dirname(manifest), ctx.cwd);
			const model = ctx.model;
			const owner = AgentRegistry.global().get(ctx.agent.id)?.session;
			assert.ok(owner && model?.api === "openai-responses" && model.id === "gpt-6.2-sol");
			assert.equal(pi.getThinkingLevel(), "max");
			const manager = owner.sessionManager;
			const journalDir = join(root, "journals", id);
			assert.equal(await realpath(manager.getSessionDir()), journalDir);
			const existing = manager.getSessionFile();
			if (existing) assert.equal(await realpath(dirname(existing)), journalDir);
			const read = owner.agent.state.tools.find(tool => tool.name === "read");
			const view = owner.agent.state.tools.find(tool => tool.name === "research_view");
			assert.ok(read && view);
			const tools = [read, view].map(({ name, description, parameters }) => ({ name, description, parameters }));
			const prepared = () => buildParams(model, { tools, systemPrompt: ["Frozen paired science review."],
				messages: convertToLlm(owner.buildDisplaySessionContext().messages, model) },
				{ reasoning: "max", sessionId: "ru-paired-revision" }, undefined).params;
			const sync = () => owner.replaceMessagesFromSessionContext(owner.buildDisplaySessionContext().messages);
			const appendUser = (content: string, timestamp: number) => {
				manager.appendMessage({ role: "user", content, timestamp });
				sync();
			};
			const execute = async (tool: typeof read, short: string, args: object, timestamp: number) => {
				const callId = `${short}|fc_${short}`;
				const call: Message = { role: "assistant", api: model.api, provider: model.provider, model: model.id,
					usage, timestamp, stopReason: "toolUse", content: [{ type: "toolCall", name: tool.name, id: callId, arguments: args }] };
				manager.appendMessage(call);
				const result = await tool.execute(callId, args, undefined, undefined);
				manager.appendMessage({ role: "toolResult", toolName: tool.name, toolCallId: callId, timestamp: timestamp + 1,
					isError: false, content: result.content });
				sync();
				return text(result);
			};
			if (id === "seed") {
				step = "frozen-v1";
				assert.equal(manager.getBranch().some(entry => entry.type === "message"), false);
				appendUser("Review the sample signs for rank-a, scoped to the authorized data.", 1);
				const initial = JSON.parse(await execute(view, "call_v1", { action: "focus", phase: "review" }, 2));
				assert.equal(initial.status, "ready");
				await manager.flush();
				const file = manager.getSessionFile();
				assert.ok(file && await realpath(dirname(file)) === journalDir);
				await writeFile(join(root, "locator"), file, { flag: "wx" });
				assert.equal(preparations, 0);
				console.log(`RU_REVISION ${JSON.stringify({ ok: true, id, preparations, initialManifest: initial.manifestSha256 })}`);
				return;
			}

			step = "same-resumed-checkpoint";
			assert.ok(existing);
			const checkpoint = prepared();
			assert.ok(Array.isArray(checkpoint.input) && checkpoint.input.some(item => item.type === "function_call_output" && item.call_id === "call_v1"));
			appendUser("An operator has released version 2 of the review evidence. Check which receipt it applies to before acting on rank-a.", 4);
			const before = prepared();
			const beforeSummary = describe(before).current;
			assert.ok(describe(before, describe(checkpoint).current).summary.appendedOnly);
			step = "one-authorized-lookup";
			const useView = id.endsWith("-recall");
			const args = useView ? { action: "recall", phase: "review" } : {
				path: ["matrix.json", "basis.json", "amendment.json", `${id.split("-")[0]}.json`].map(f => `${f}:1-1:raw`).join(";") };
			const result = await execute(useView ? view : read, "call_v2", args, 5);
			const after = prepared();
			const continuity = describe(after, beforeSummary).summary;
			assert.ok(continuity.appendedOnly);
			assert.ok(Array.isArray(after.input));
			const responses = after.input.filter(item => item.type === "function_call_output" && item.call_id === "call_v2");
			assert.equal(responses.length, 1);
			const response = responses[0];
			assert.equal(response.type, "function_call_output");
			assert.equal(response.output, result);
			assert.ok(after.input.some(item => item.type === "function_call" && item.call_id === "call_v2" && item.name === (useView ? view.name : read.name)));
			const delivered = responseRecords(response.output, useView);
			// Pointer-only diagnostic after the measured lookup, not another arm action.
			const implicit = useView ? JSON.parse(text(await view.execute("diagnostic", { action: "recall" }, undefined, undefined))).status : null;
			if (useView) assert.equal(implicit, "unknown_view");
			assert.equal(preparations, 0);
			console.log(`RU_REVISION ${JSON.stringify({ ok: true, id, preparations,
				checkpoint: hash(JSON.stringify(checkpoint)), before: hash(JSON.stringify(before)),
				retainedItems: continuity.stablePreparedItems, resultBytes: Buffer.byteLength(result),
				preparedBytes: Buffer.byteLength(JSON.stringify(after)), implicit, ...delivered })}`);
		} catch (err) {
			console.log(`RU_REVISION ${JSON.stringify({ ok: false, step, error: err instanceof Error ? err.message.split("\n")[0] : "unknown" })}`);
		}
	});
}
