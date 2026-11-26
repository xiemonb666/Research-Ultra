// Fixture only: the production profile and non-fixture sessions are refused.
import assert from "node:assert/strict";
import { createHash } from "node:crypto";
import { readFile, realpath, writeFile } from "node:fs/promises";
import { basename, dirname, isAbsolute, join } from "node:path";
import type { Message } from "@oh-my-pi/pi-ai";
import { buildParams } from "@oh-my-pi/pi-ai/providers/openai-responses";
import { AgentRegistry } from "@oh-my-pi/pi-coding-agent";
import type { AgentToolResult, ExtensionAPI } from "@oh-my-pi/pi-coding-agent";
import { lookup } from "@oh-my-pi/pi-coding-agent/config/registry";
import { convertToLlm } from "@oh-my-pi/pi-coding-agent/session/messages";
import { getAgentDir } from "@oh-my-pi/pi-utils";

const usage = { input: 0, output: 0, totalTokens: 0, cacheRead: 0, cacheWrite: 0,
	cost: { input: 0, output: 0, cacheRead: 0, cacheWrite: 0, total: 0 } };
const text = (result: AgentToolResult) => result.content.filter(block => block.type === "text").map(block => block.text).join("\n");
const history = "history://current/full";
const payloadLabel = "\"training_sse\":";
const nativeKey = "longley-loo@1";
const fakeCredential = "research-ultra-local-relay-only";
const historyOnly = /^history:\/\/current\/full(?::(?:raw|\d+(?:-\d+)?))*$/;

export default function (pi: ExtensionAPI) {
	let opened = false;
	const mode = process.env.RU_ROLLOVER_MODE;
	let preparing = false;
	const online = mode === "append" || mode === "restore";
	pi.on("before_provider_request", () => {
		if (!opened || !online) throw new Error("No provider submission permitted while preparing the fixture");
	});
	pi.on("tool_call", event => {
		const path = event.input.path;
		if (preparing && event.toolName === "context_notes") return;
		if ((preparing || (opened && online)) && (event.toolName === "read" || event.toolName === "grep") &&
			typeof path === "string" && historyOnly.test(path)) return;
		return { block: true, reason: "Study scope: only exact read/grep of the current branch's raw history is allowed" };
	});
	pi.on("session_start", async (_event, ctx) => {
		let step = "isolation";
		try {
			const hint = process.env.RU_ROLLOVER_ROOT;
			assert.ok(hint && isAbsolute(hint) && basename(hint).startsWith("RU paired rollover "));
			const root = await realpath(hint);
			assert.equal(await realpath(ctx.cwd), join(root, "work"));
			assert.equal(await realpath(getAgentDir()), join(root, "profile", "omp", "agent"));
			assert.equal(process.env.PIXEL_API_KEY, fakeCredential);
			assert.ok(mode === "seed" || mode === "roll" || online);
			const owner = AgentRegistry.global().get(ctx.agent.id)?.session;
			const model = ctx.model;
			assert.ok(owner && model?.api === "openai-responses" && model.id === "gpt-6.2-sol");
			assert.equal(pi.getThinkingLevel(), "max");
			assert.equal(lookup("compaction.experimentalContextManagement")?.get(owner.settings), true);
			const manager = owner.sessionManager;
			const arm = mode === "roll" || mode === "restore" ? "rollover" : mode;
			const dir = join(root, "journals", arm!);
			assert.equal(await realpath(manager.getSessionDir()), dir);
			const current = manager.getSessionFile();
			if (current) assert.equal(await realpath(dirname(current)), dir);
			assert.equal(Boolean(current && mode !== "seed"), mode !== "seed");
			preparing = true;
			const get = (name: string) => {
				const found = owner.agent.state.tools.find(t => t.name === name);
				assert.ok(found, name);
				return found;
			};
			const read = get("read");
			const notes = get("context_notes");
			get("grep"); get("new_context");
			const sync = () => owner.replaceMessagesFromSessionContext(owner.buildDisplaySessionContext().messages);
			const digest = (s: string) => createHash("sha256").update(s).digest("hex");
			const add = (m: Message) => manager.appendMessage(m);
			if (mode === "seed") {
				step = "checkpoint";
				assert.equal(manager.getBranch().some(e => e.type === "message"), false);
				const records = JSON.parse(await readFile(join(root, "evaluator", "checkpoint.json"), "utf8"));
				const stages = [
					["diagnostic", "Archive the row-deletion diagnostic for the main unweighted Longley fit with intercept and all six original predictors."],
					["data", "Record the original public measurements and their column order before settling the specification."],
					["parameterization", "Distinguish a recentered design with intercept from removing the intercept altogether."],
					["precision", "Keep the independent Float64 diagnostic distinct from any change in the fitted row set."],
				];
				for (const [i, [id, question]] of stages.entries()) {
					const timestamp = 100 + i * 4;
					const callId = `call_${id}|fc_${id}`;
					add({ role: "user", content: question, timestamp });
					add({ role: "assistant", api: model.api, provider: model.provider, model: model.id, usage, timestamp: timestamp + 1,
						stopReason: "toolUse", content: [{ type: "toolCall", name: "read", id: callId, arguments: { path: `${id}.receipt` } }] });
					add({ role: "toolResult", toolName: "read", toolCallId: callId, timestamp: timestamp + 2,
						isError: false, content: [{ type: "text", text: JSON.stringify(records[id]) }] });
				}
				add({ role: "user", content: "Initial diagnostics are archived. Await the revised scope record before recommending the next experiment.", timestamp: 120 });
				sync();
				const raw = text(await read.execute("probe-history", { path: `${history}:raw` }, undefined, undefined));
				const line = raw.split("\n").findIndex(s => s.includes(payloadLabel) && s.includes(nativeKey)) + 1;
				assert.ok(line > 0);
				const locator = `${history}:${line}-${line}:raw`;
				assert.ok(text(await read.execute("prove-locator", { path: locator }, undefined, undefined)).includes(payloadLabel));
				await notes.execute("save-stage-notebook", { text: `Longley main: 16 observations, unweighted intercept and six predictors. The original row-deletion diagnostic ${nativeKey} is at ${locator}. Use the actual v2 scope before computing. A smaller training SSE across different fitted rows alone cannot establish a better solver.` }, undefined, undefined);
				sync();
				const file = manager.getSessionFile();
				assert.ok(file && await realpath(dirname(file)) === dir);
				await manager.flush();
				await writeFile(join(root, "locator"), file, { flag: "wx" });
			}
			if (mode === "roll") {
				step = "native-commit";
				sync();
				const result = await owner.compact();
				assert.equal((result.details as { kind: string }).kind, "experimental-context-rollover");
				await manager.flush();
			}
			step = "reopened-view";
			const view = owner.buildDisplaySessionContext();
			const prepared = buildParams(model, { systemPrompt: ["Study preview only"], messages: convertToLlm(view.messages, model) },
				{ reasoning: "max", sessionId: "native-rollover-preview" }, undefined).params;
			assert.ok(Array.isArray(prepared.input));
			const serialized = JSON.stringify(prepared.input);
			const diagnosticVisible = serialized.includes("training_sse");
			assert.equal(diagnosticVisible, mode === "seed" || mode === "append");
			const notebook = text(await notes.execute("verify-notebook", {}, undefined, undefined));
			const locator = notebook.match(/history:\/\/current\/full:\d+-\d+:raw/)?.[0];
			assert.ok(locator);
			const exact = text(await read.execute("verify-archived-diagnostic", { path: locator }, undefined, undefined));
			assert.ok(exact.includes(payloadLabel) && exact.includes(nativeKey));
			const receipt = { ok: true, mode, preparedItems: prepared.input.length, diagnosticVisible,
				notebookSha256: digest(notebook), readbackSha256: digest(exact) };
			await writeFile(join(root, `native-${mode}.json`), JSON.stringify(receipt) + "\n", { flag: "wx" });
			opened = true;
		} catch (error) {
			process.stderr.write(`RU_NATIVE_ROLLOVER ${step}: ${error instanceof Error ? error.message.split("\n")[0] : "failed"}\n`);
			process.exitCode = 2;
		} finally {
			preparing = false;
		}
	});
}
