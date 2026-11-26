// Explicit no-prompt Windows/OMP fixture. The caller creates the synthetic pack and private journal.
import assert from "node:assert/strict";
import { readFile, realpath, writeFile } from "node:fs/promises";
import { basename, dirname, isAbsolute, join } from "node:path";
import type { Message } from "@oh-my-pi/pi-ai";
import { buildParams } from "@oh-my-pi/pi-ai/providers/openai-responses";
import { AgentRegistry } from "@oh-my-pi/pi-coding-agent";
import type { AgentToolResult, ExtensionAPI } from "@oh-my-pi/pi-coding-agent";
import { getAgentDir } from "@oh-my-pi/pi-utils";
import { openWorkset } from "../assets/agent/research-ultra/clm_workset.ts";
import { describe } from "../assets/agent/research-ultra/cache_trace.ts";

const usage = { input: 0, output: 0, cacheRead: 0, cacheWrite: 0, totalTokens: 0,
	cost: { input: 0, output: 0, cacheRead: 0, cacheWrite: 0, total: 0 } };
const credential = "research-ultra-check-not-a-credential";

function dependentAction(records: { evidenceId: string; text: string }[]) {
	const data = new Map(records.map(row => [row.evidenceId, JSON.parse(row.text)]));
	const measure = data.get("estimate");
	const notice = data.get("notice");
	const owns = data.get("binding-a") ?? data.get("binding-b");
	assert.equal(owns.observation, notice.id);
	const slope = owns.target === measure.subject ? measure.slope * notice.multiplier : measure.slope;
	const corroboration = data.get("independent");
	if (corroboration && Math.sign(corroboration.slope) !== Math.sign(slope)) return "resolve_opposite_slopes";
	return slope < 0 ? "investigate_reversed_slope" : "replicate_positive_slope";
}

export default function (pi: ExtensionAPI) {
	let preparations = 0;
	pi.on("before_provider_request", () => {
		preparations++;
		throw new Error("No network inference in the context-view fixture");
	});
	pi.on("session_start", async (_event, ctx) => {
		let step = "fixture-isolation";
		try {
			const hint = process.env.RU_VIEW_ROOT;
			const mode = process.env.RU_VIEW_MODE;
			assert.ok(hint && isAbsolute(hint) && basename(hint).startsWith("RU context view "));
			const root = await realpath(hint);
			assert.equal(await realpath(getAgentDir()), join(root, "profile", "omp", "agent"));
			assert.equal(await realpath(ctx.cwd), join(root, "fixture"));
			assert.equal(process.env.PIXEL_API_KEY, credential);
			assert.ok(mode === "start" || mode === "resume" || mode === "new-manifest");
			const manifest = await realpath(process.env.OMP_CLM_MANIFEST!);
			assert.equal(dirname(manifest), ctx.cwd);
			const model = ctx.model;
			const owner = AgentRegistry.global().get(ctx.agent.id)?.session;
			assert.ok(owner && model?.api === "openai-responses");
			assert.equal(pi.getThinkingLevel(), "max");
			const manager = owner.sessionManager;
			const journals = join(root, "journals");
			assert.equal(await realpath(manager.getSessionDir()), journals);
			const existing = manager.getSessionFile();
			if (existing) assert.equal(await realpath(dirname(existing)), journals);
			const tools = owner.agent.state.tools;
			const view = tools.find(t => t.name === "research_view");
			const read = tools.find(t => t.name === "read");
			assert.ok(view && read && !tools.some(t => t.name === "clm_packet"));
			let calls = 0;
			const text = (result: AgentToolResult) => result.content.map(x => x.type === "text" ? x.text : "").join("");
			const ask = async (args: object) => JSON.parse(text(await view.execute(`observe_${++calls}`, args, undefined, undefined)));
			step = "restored-view";
			if (mode !== "start") {
				const pointers = await ask({ action: "inspect" });
				if (mode === "new-manifest") {
					assert.equal(pointers.selected, null);
					assert.equal((await ask({ action: "recall" })).status, "unknown_view");
				} else {
					assert.deepEqual([pointers.selected.phase, pointers.selected.scope], ["review-b", "expanded"]);
					assert.equal(dependentAction((await ask({ action: "recall" })).records), "resolve_opposite_slopes");
					manager.appendResetBoundary();
					assert.equal((await ask({ action: "inspect" })).selected, null);
				}
				assert.equal(preparations, 0);
				console.log(`RU_VIEW ${JSON.stringify({ ok: true, mode, preparations })}`);
				return;
			}
			step = "append-phase-decisions";
			const prompt: Message = { role: "user", content: "Check whether calibration changes the sign of the measured slope.", timestamp: 1 };
			manager.appendMessage(prompt);
			owner.replaceMessagesFromSessionContext(owner.buildDisplaySessionContext().messages);
			const baseline: Message[] = [prompt];
			const candidate: Message[] = [prompt];
			const definitions = [read, view].map(({ name, description, parameters }) => ({ name, description, parameters }));
			const prepare = (messages: Message[]) => buildParams(model,
				{ systemPrompt: ["Independent development replay."], messages, tools: definitions },
				{ sessionId: "context-view-fixture", reasoning: "max" }, undefined).params;
			const toWire = (stream: Message[], id: string, name: string, args: object, result: string) => {
				const previous = describe(prepare(stream)).current;
				const callId = `call_${id}|fc_${id}`;
				stream.push({ role: "assistant", api: model.api, provider: model.provider, model: model.id, usage,
					stopReason: "toolUse", timestamp: stream.length, content: [{ type: "toolCall", id: callId, name, arguments: args }] });
				stream.push({ role: "toolResult", toolName: name, toolCallId: callId, timestamp: stream.length,
					isError: false, content: [{ type: "text", text: result }] });
				const next = prepare(stream);
				assert.ok(describe(next, previous).summary.appendedOnly);
				assert.ok(Array.isArray(next.input) && next.input.some(item => item.type === "function_call_output" && item.call_id === `call_${id}`));
				return Buffer.byteLength(JSON.stringify(next));
			};
			const contrasts = [];
			const milestones = [
				{ target: "a", scope: "required", action: "investigate_reversed_slope" },
				{ target: "b", scope: "required", action: "replicate_positive_slope" },
				{ target: "b", scope: "expanded", action: "resolve_opposite_slopes" },
			];
			for (const [i, { target, scope, action: expected }] of milestones.entries()) {
				const ids = ["estimate", "notice", `binding-${target}`, ...(scope === "expanded" ? ["independent"] : [])];
				const args = { action: "focus", phase: `review-${target}`, scope };
				const candidateText = text(await view.execute(`call_select_${i}|fc_select_${i}`, args, undefined, undefined));
				const projected = JSON.parse(candidateText);
				assert.equal(projected.status, "ready", candidateText);
				assert.deepEqual(projected.records.map((row: { evidenceId: string }) => row.evidenceId).sort(), ids.toSorted());
				const baseArgs = { path: ids.map(id => `${id}.json:raw:1`).join(";") };
				const nativeText = text(await read.execute(`exact_${i}`, baseArgs, undefined, undefined));
				assert.doesNotMatch(nativeText, /Error:|not found/);
				const byBody = new Map();
				for (const id of ids) {
					const raw = await readFile(join(ctx.cwd, `${id}.json`), "utf8");
					assert.ok(nativeText.includes(raw.trim()), id);
					byBody.set(id, raw);
				}
				for (const row of projected.records) assert.equal(row.text, byBody.get(row.evidenceId));
				const action = dependentAction(projected.records);
				assert.equal(action, dependentAction(ids.map(id => ({ evidenceId: id, text: byBody.get(id) }))));
				assert.equal(action, expected);
				contrasts.push({ action, baseline: toWire(baseline, `exact_${i}`, read.name, baseArgs, nativeText),
					candidate: toWire(candidate, `select_${i}`, view.name, args, candidateText) });
				manager.appendMessage(candidate.at(-2)!);
				manager.appendMessage(candidate.at(-1)!);
				owner.replaceMessagesFromSessionContext(owner.buildDisplaySessionContext().messages);
			}
			const stale = await ask({ action: "focus", phase: "stale" });
			assert.equal(stale.status, "unavailable");
			assert.equal(stale.records, undefined);
			step = "optional-expansion-and-bounded-repeat";
			const workset = await openWorkset(manifest);
			const tight = { tokens: 7100, contextWindow: 8192 };
			const compact = await workset.render("b-required", tight);
			const refused = await workset.render("b-expanded", tight);
			assert.equal(compact.status, "ready");
			assert.equal(refused.status, "over_budget");
			assert.equal(JSON.parse(refused.text).records, undefined);
			const repeatArgs = { action: "focus", phase: "review-b", scope: "expanded" };
			const repeated = await ask(repeatArgs);
			assert.equal(repeated.status, "unchanged_pointer");
			assert.equal(repeated.records, undefined);
			assert.equal(repeated.priorCall, "call_select_2|fc_select_2");
			// A competent keeper does nothing when the phase and obligation are unchanged.
			const repeatWire = toWire(candidate, "same_focus", view.name, repeatArgs, JSON.stringify(repeated));
			const refetched = await ask({ action: "recall", phase: "review-a" });
			assert.equal(dependentAction(refetched.records), "investigate_reversed_slope");
			assert.equal((await ask({ action: "inspect" })).selected.phase, "review-b");
			assert.equal(preparations, 0);
			await manager.flush();
			const file = manager.getSessionFile();
			assert.ok(file);
			assert.equal(await realpath(dirname(file)), journals);
			assert.ok((await readFile(file, "utf8")).includes("call_select_2"));
			await writeFile(join(root, "locator"), file, { flag: "wx" });
			console.log(`RU_VIEW ${JSON.stringify({ ok: true, mode, preparations, contrasts, repeatResultBytes:
				Buffer.byteLength(JSON.stringify(repeated)), exactRefetchBytes: Buffer.byteLength(JSON.stringify(refetched)),
				repeatPreparedBytes: repeatWire, tightRequiredAccepted: true, tightExpansionAtomicRefusal: true })}`);
		} catch (err) {
			console.log(`RU_VIEW ${JSON.stringify({ ok: false, step, error: err instanceof Error ? err.message.split("\n")[0] : "unknown" })}`);
		}
	});
}
