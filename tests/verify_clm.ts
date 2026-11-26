// Explicit no-prompt native integration: load the candidate and this verifier together.
import assert from "node:assert/strict";
import { createHash } from "node:crypto";
import { mkdtemp, readFile, rm, writeFile } from "node:fs/promises";
import { tmpdir } from "node:os";
import { dirname, join } from "node:path";
import type { Context, Message } from "@oh-my-pi/pi-ai";
import { buildParams } from "@oh-my-pi/pi-ai/providers/openai-responses";
import { AgentRegistry } from "@oh-my-pi/pi-coding-agent";
import type { ExtensionAPI } from "@oh-my-pi/pi-coding-agent";
import { openWorkset } from "../assets/agent/research-ultra/clm_workset.ts";
import { describe } from "../assets/agent/research-ultra/cache_trace.ts";

const usage = { input: 0, output: 0, cacheRead: 0, cacheWrite: 0, totalTokens: 0,
	cost: { input: 0, output: 0, cacheRead: 0, cacheWrite: 0, total: 0 } };
interface Packet { status: string; records: { evidenceId?: string; file: string; sha256: string; lines: [number, number]; text: string }[] }
interface Case { id: string; slices: [file: string, first: number, last: number][]; obligations: string[] }

async function verifyDependencyDecision() {
	const dir = await mkdtemp(join(tmpdir(), "ru-dependencies-"));
	try {
		const sources = {
			"pass.log": "A@1 PASS\n",
			"withdrawal.log": "VOID\n",
			"association-a.json": '{"call":"void-3","subject":"A@1"}\n',
			"association-b.json": '{"call":"void-3","subject":"B@1"}\n',
			"blind.log": "Unreleased peer verdict\n",
		};
		const records = new Map<string, { file: string; sha256: string; lines: [number, number] }>();
		for (const [file, text] of Object.entries(sources)) {
			await writeFile(join(dir, file), text);
			records.set(file, { file, lines: [1, 1], sha256: createHash("sha256").update(text).digest("hex") });
		}
		const manifestPath = join(dir, "workset.json");
		const outcomes = [];
		const masked = [];
		for (const group of ["a", "b"]) {
			const manifest = {
				schema: 2, reserveTokens: 64, maxPacketBytes: 4096,
				evidence: {
					claim: { ...records.get("pass.log"), requires: ["notice", "binding"] },
					notice: { ...records.get("withdrawal.log"), requires: ["binding", "separate-receipt"] },
					"separate-receipt": records.get("withdrawal.log"),
					binding: records.get(`association-${group}.json`),
					"blind-peer": records.get("blind.log"),
				},
				packets: { decision: ["claim"] },
			};
			await writeFile(manifestPath, JSON.stringify(manifest));
			const workset = await openWorkset(manifestPath);
			const open = await workset.render("decision", { tokens: 1000, contextWindow: 8192 });
			assert.equal(open.status, "ready");
			const { records: rows }: Packet = JSON.parse(open.text);
			assert.deepEqual(rows.map(row => row.evidenceId), ["binding", "separate-receipt", "notice", "claim"]);
			assert.equal(rows[1].sha256, rows[2].sha256); // Equal body does not merge distinct receipts.
			masked.push(rows.filter(row => row.evidenceId !== "binding").map(row => row.text));
			const ordered = new Map([...rows].reverse().map(row => [row.evidenceId, row.text] as const));
			const binding = JSON.parse(String(ordered.get("binding")));
			assert.equal(binding.call, "void-3");
			outcomes.push(ordered.get("claim") === "A@1 PASS\n" &&
				!(ordered.get("notice") === "VOID\n" && binding.subject === "A@1"));
			const narrow = await workset.render("decision", { tokens: 8000, contextWindow: 8192 });
			assert.equal(narrow.status, "over_budget");
			assert.ok(!Object.hasOwn(JSON.parse(narrow.text), "records"));
			const unknown = JSON.parse((await workset.render("decision", { tokens: 0, contextWindow: Infinity })).text);
			assert.equal(unknown.headroom, "unknown");
			assert.equal(unknown.budgetBytes, manifest.maxPacketBytes);
			assert.equal((await workset.render("blind-peer")).status, "unknown_packet");
			await writeFile(join(dir, `association-${group}.json`), "Stale ownership receipt\n");
			const stale = await workset.render("decision");
			assert.equal(stale.status, "unavailable");
			assert.ok(!Object.hasOwn(JSON.parse(stale.text), "records"));
			manifest.evidence.claim.requires.push("claim");
			await writeFile(manifestPath, JSON.stringify(manifest));
			await assert.rejects(openWorkset(manifestPath), /Cyclic evidence dependencies/);
		}
		assert.deepEqual(outcomes, [false, true]);
		assert.deepEqual(masked[0], masked[1]);
		return { decisions: outcomes, indistinguishableWithoutBinding: true, preservesEqualBodiesAsSeparateReceipts: true };
	} finally {
		await rm(dir, { recursive: true, force: true });
	}
}

async function verifyStaleCopies(fixture: string, slices: Case["slices"]) {
	const dir = await mkdtemp(join(tmpdir(), "ru-stale-copies-"));
	try {
		const copies = [];
		for (const [index, [source, first, last]] of slices.entries()) {
			const bytes = await readFile(join(fixture, source));
			const file = `slice-${index}.txt`;
			await writeFile(join(dir, file), bytes, { flag: "wx" });
			copies.push({ file, lines: [first, last], sha256: createHash("sha256").update(bytes).digest("hex") });
		}
		const manifest = join(dir, "manifest.json");
		await writeFile(manifest, JSON.stringify({ schema: 1, maxPacketBytes: 65536, reserveTokens: 0, packets: { probe: copies } }));
		const workset = await openWorkset(manifest);
		assert.equal((await workset.render("probe")).status, "ready");
		await writeFile(join(dir, copies.at(-1)!.file), "\nstale\n", { flag: "a" });
		const refused = await workset.render("probe");
		assert.equal(refused.status, "unavailable");
		assert.ok(!Object.hasOwn(JSON.parse(refused.text), "records"));
	} finally {
		await rm(dir, { recursive: true, force: true });
	}
}

export default function (pi: ExtensionAPI) {
	pi.on("session_start", async (_event, ctx) => {
		let step = "native-tool";
		try {
			const model = ctx.model;
			assert.ok(model?.api === "openai-responses");
			assert.equal(pi.getThinkingLevel(), "max");
			const active = AgentRegistry.global().get(ctx.agent.id)?.session?.agent.state.tools;
			const native = active?.find(tool => tool.name === "clm_packet");
			const read = active?.find(tool => tool.name === "read");
			assert.ok(native && read, "Both real OMP tools must be active");
			const manifest = process.env.OMP_CLM_MANIFEST!;
			const fixture = dirname(manifest);
			const cases: Case[] = JSON.parse(await readFile(join(fixture, "oracle.json"), "utf8"));
			const workset = await openWorkset(manifest);
			const catalog = JSON.parse((await workset.render()).text);
			assert.equal(catalog.status, "catalog");
			assert.ok(cases.every(c => catalog.packets.includes(c.id)));
			const definitions = [native, read].map(tool => ({ name: tool.name, description: tool.description, parameters: tool.parameters }));
			const options = { reasoning: "max" as const, sessionId: "offline-context-fixture" };
			const head: Context = { systemPrompt: ["Scientific validity requires exact evidence with separate versions."],
				tools: definitions, messages: [{ role: "user", content: "Inspect the evidence and do not conflate versions or inference costs.", timestamp: 1 }] };
			const ranges: Message[] = [...head.messages];
			const narrow: Message[] = [...head.messages];
			const prepared = (messages: Message[]) => buildParams(model, { ...head, messages }, options, undefined).params;
			let prefix = describe(prepared(narrow)).current;
			let rangePrefix = prefix;
			const steps = [];
			for (const [idx, c] of cases.entries()) {
				step = c.id;
				const callId = `call_stage${idx}|fc_stage${idx}`;
				const nativeResult = await native.execute(callId, { id: c.id }, undefined, undefined);
				const text = nativeResult.content.map(part => part.type === "text" ? part.text : "").join("");
				const packet: Packet = JSON.parse(text);
				assert.equal(packet.status, "ready");
				const names = [...new Set(c.slices.map(([name]) => name))];
				const originals = new Map(await Promise.all(names.map(async file => {
					const bytes = await readFile(join(fixture, file));
					return [file, { lines: bytes.toString("utf8").match(/[^\n]*\n|[^\n]+$/g) ?? [],
						sha256: createHash("sha256").update(bytes).digest("hex") }] as const;
				})));
				assert.equal(packet.records.length, c.slices.length);
				const selections = new Map<string, { selectors: string[]; text: string[] }>();
				for (const [index, [file, first, last]] of c.slices.entries()) {
					const original = originals.get(file)!;
					const body = original.lines.slice(first - 1, last).join("");
					assert.deepEqual(packet.records[index], { file, lines: [first, last], text: body, sha256: original.sha256 });
					const group = selections.get(file) ?? { selectors: [], text: [] };
					group.selectors.push(`${first}-${last}`);
					// The v19.2.0 native raw renderer keeps each selected part's terminator.
					group.text.push(body.replaceAll("\r\n", "\n"));
					selections.set(file, group);
				}
				const selectors = [...selections].map(([file, group]) => `${file}:${group.selectors.join(",")}:raw`);
				const args = { path: selectors.join(";") };
				const exactResult = await read.execute(callId, args, undefined, undefined);
				const exactText = exactResult.content.map(part => part.type === "text" ? part.text : "").join("\n");
				const expectedRanges = [...selections.values()].map(group => group.text.join("")).join("\n\n");
				const notice = selectors.length > 1 ? `Note: interpreted as ${selectors.length} paths: ${selectors.join(", ")}\n\n` : "";
				assert.equal(exactText.replaceAll("\r\n", "\n"), notice + expectedRanges, "The grouped native read must deliver every frozen line");
				const bodies = packet.records.map(record => record.text);
				for (const fact of c.obligations) {
					assert.ok(exactText.includes(fact), "Native range evidence missing");
					assert.ok(bodies.some(body => body.includes(fact)), "Candidate evidence missing");
				}
				if (c.id === "rank-control") {
					for (const [file, expected] of [["independent.log", 0.5], ["collinear.log", 0]] as const) {
						const body = packet.records.find(record => record.file === file)?.text;
						const match = body?.match(/^METRIC shared_rank1_mse=(\d+(?:\.\d+)?)\r?$/m);
						assert.ok(match, "Missing exact numerical observation");
						assert.equal(Number(match[1]), expected);
					}
				}
				if (c.id === "matrix-revision") {
					const rows = new Map(packet.records.map(record => [record.file, JSON.parse(record.text)]));
					const a = rows.get("row-a.json"), oldB = rows.get("row-b-v1.json"), newB = rows.get("row-b-v2.json");
					assert.deepEqual([a.agent, oldB.agent, newB.agent], ["mechanism", "falsifier", "falsifier"]);
					assert.ok(newB.version > oldB.version);
					assert.equal(1 - a.value * oldB.value, 0);
					assert.equal(1 - a.value * newB.value, 2);
				}
				const action: Message = { role: "assistant", api: model.api, provider: model.provider, model: model.id,
					content: [{ type: "toolCall", id: callId, name: native.name, arguments: { id: c.id } }],
					usage, timestamp: idx + 10, stopReason: "toolUse" };
				const result: Message = { role: "toolResult", toolCallId: callId, toolName: native.name, isError: false,
					timestamp: idx + 11, content: [{ type: "text", text }] };
				ranges.push({ ...action, content: [{ type: "toolCall", id: callId, name: read.name, arguments: args }] },
					{ ...result, toolName: read.name, content: exactResult.content });
				narrow.push(action, result);
				const packetWire = prepared(narrow);
				const rangeWire = prepared(ranges);
				const comparison = describe(packetWire, prefix);
				const rangeComparison = describe(rangeWire, rangePrefix);
				for (const wire of [packetWire, rangeWire]) {
					assert.ok(Array.isArray(wire.input));
					const outputs = wire.input.filter(item => item.type === "function_call_output");
					assert.equal(outputs.length, idx + 1);
					assert.equal(outputs.at(-1)?.call_id, callId.split("|")[0]);
				}
				assert.ok(comparison.summary.appendedOnly && rangeComparison.summary.appendedOnly);
				prefix = comparison.current;
				rangePrefix = rangeComparison.current;
				steps.push({ id: c.id, obligations: c.obligations.length, nativeReadBytes: Buffer.byteLength(exactText),
					packetBytes: Buffer.byteLength(text), nativeReadPreparedBytes: Buffer.byteLength(JSON.stringify(rangeWire)),
					packetPreparedBytes: Buffer.byteLength(JSON.stringify(packetWire)), stablePriorItems: comparison.summary.stablePreparedItems });
			}
			step = "middle-rewrite-and-pressure";
			const rewritten = [...narrow];
			const old = rewritten[2];
			assert.equal(old.role, "toolResult");
			rewritten[2] = { ...old, content: [{ type: "text", text: "Prior evidence rewritten after transmission." }] };
			assert.equal(describe(prepared(rewritten), prefix).summary.firstChange, "function_call_output");
			const blocked = await workset.render(cases[0].id, { tokens: 96_000, contextWindow: 96_000 });
			assert.equal(blocked.status, "over_budget");
			assert.ok(!Object.hasOwn(JSON.parse(blocked.text), "records"));
			step = "stale-source-atomicity";
			await verifyStaleCopies(fixture, cases[0].slices);
			step = "dependency-decision";
			const dependency = await verifyDependencyDecision();
			process.stdout.write(`RU_CLM ${JSON.stringify({ ok: true, steps, dependency, middleRewriteInvalidatedPrefix: true,
				pressureRefusedAtomically: true, hashDriftRefusedAtomically: true, providerCalls: 0 })}\n`);
		} catch (error) {
			process.stdout.write(`RU_CLM ${JSON.stringify({ ok: false, step, message: error instanceof Error ? error.message.split("\n")[0] : "unknown" })}\n`);
		}
	});
}
