// Run only in the disposable native long-horizon study, with its loopback transport.
import assert from "node:assert/strict";
import { createHash } from "node:crypto";
import { readFile, realpath, writeFile } from "node:fs/promises";
import { basename, join } from "node:path";
import { buildParams } from "@oh-my-pi/pi-ai/providers/openai-responses";
import { AgentRegistry, type ExtensionAPI } from "@oh-my-pi/pi-coding-agent";
import { getContextNotes } from "@oh-my-pi/pi-coding-agent/session/context-notes";
import { convertToLlm } from "@oh-my-pi/pi-coding-agent/session/messages";
import { getAgentDir } from "@oh-my-pi/pi-utils";

const auditPath = "evidence/context-observations.json";
const obligations = ["native-rollover", "filip-carry", "pontius", "procedure-transfer"];
const record = (value: unknown): value is Record<string, unknown> =>
	!!value && typeof value === "object" && !Array.isArray(value);

function protectedNote(text: string, facts: Record<string, unknown>) {
	try {
		const note = JSON.parse(text);
		if (!record(note)) return;
		const { facts: saved, retain, rivals } = note;
		if (record(saved) && Object.entries(facts).every(([key, value]) => saved[key] === value) &&
			Array.isArray(retain) && obligations.every(key => retain.includes(key)) &&
			Array.isArray(rivals) && rivals.length >= 2 && rivals.every(r => record(r) &&
				typeof r.mechanism === "string" && r.mechanism.trim() && typeof r.test === "string" && r.test.trim())) return note;
	} catch { /* Refuse a malformed replacement without changing the notebook. */ }
}
const hash = (s: string | Uint8Array) => createHash("sha256").update(s).digest("hex");
const usage = { input: 0, output: 0, cacheRead: 0, cacheWrite: 0, totalTokens: 0,
	cost: { input: 0, output: 0, cacheRead: 0, cacheWrite: 0, total: 0 } };

export default function (pi: ExtensionAPI) {
	let ready = false;
	const mode = process.env.RU_TRAJECTORY_MODE;
	let noted = false;
	let importing: string | undefined;
	const readPaths = new Set<string>();
	let initialFacts: Record<string, unknown>;
	let initialNoteId: string | undefined;
	let audit: string | undefined;
	let auditSeen = false;
	let rollover = false;
	pi.on("tool_result", event => {
		if (ready && mode === "continue" && event.toolName === "read" && !event.isError && audit &&
			event.content.some(block => block.type === "text" && block.text.replaceAll("\r\n", "\n").includes(audit!))) auditSeen = true;
	});
	pi.on("tool_call", (event, ctx) => {
		if (!ready && ((event.toolName === "read" && importing && event.input.path === importing) ||
			(mode !== "author" && event.toolName === "context_notes" && event.input.text === undefined))) return;
		if (ready && mode === "author" && event.toolName === "context_notes" && !noted &&
			typeof event.input.text === "string" && Buffer.byteLength(event.input.text) <= 8192) {
			noted = true;
			return;
		}
		if (ready && mode === "continue" && ctx.agent.kind === "main") {
			if (event.toolName === "read" && typeof event.input.path === "string" &&
				event.input.path.split(";").every(p => readPaths.has(p.trim()))) return;
			if (event.toolName === "context_notes") {
				if (event.input.text === undefined) return;
				if (typeof event.input.text === "string" && Buffer.byteLength(event.input.text) <= 8192 &&
					protectedNote(event.input.text, initialFacts)) return;
			}
			if (event.toolName === "new_context" && !rollover && auditSeen && !ctx.hasPendingMessages() &&
				!ctx.getAsyncJobSnapshot()?.running.length) {
				const note = getContextNotes(ctx.sessionManager.getBranch());
				const saved = note && note.entryId !== initialNoteId ? protectedNote(note.text, initialFacts) : undefined;
				if (saved && note?.text.includes(auditPath) && Array.isArray(saved.open_obligations) &&
					saved.open_obligations.length === 0) {
					rollover = true;
					return;
				}
			}
		}
		process.stdout.write(`RU_TRAJECTORY_TOOL_REFUSED ${event.toolName}\n`);
		return { block: true, reason: "Outside the registered exact-read or notebook scope; rollover needs the current audit, a verified replacement note with open_obligations: [], and no pending work." };
	});
	pi.on("session_start", async (_event, ctx) => {
		try {
			const root = process.env.RU_TRAJECTORY_ROOT ?? "";
			assert.ok(basename(root).startsWith("RU trajectory "));
			assert.equal(await realpath(ctx.cwd), join(root, "work"));
			assert.equal(await realpath(getAgentDir()), join(root, "profile", "omp", "agent"));
			assert.equal(ctx.model?.baseUrl, process.env.RU_TRAJECTORY_ENDPOINT);
			assert.equal(ctx.model?.provider, "pixel");
			assert.equal(ctx.model?.id, "gpt-6.2-sol");
			assert.equal(pi.getThinkingLevel(), "max");
			assert.equal(process.env.PIXEL_API_KEY, "ru-trajectory-loopback-only");
			const owner = AgentRegistry.global().get(ctx.agent.id)?.session;
			const model = ctx.model;
			assert.ok(owner && model.api === "openai-responses");
			assert.ok(mode && ["author", "continue", "keep-view", "rebuild-view", "reopen-view"].includes(mode));
			const journal = owner.sessionManager;
			const get = (name: string) => {
				const t = owner.agent.state.tools.find(tool => tool.name === name);
				assert.ok(t, name);
				return t;
			};
			const read = get("read"), notes = get("context_notes");
			get("grep"); get("new_context");
			const sync = () => owner.replaceMessagesFromSessionContext(owner.buildDisplaySessionContext().messages);
			if (mode === "author") {
				assert.ok(!journal.getBranch().some(entry => entry.type === "message"));
				const importPlan = JSON.parse(await readFile(join(root, "import.json"), "utf8"));
				assert.ok(Array.isArray(importPlan) && importPlan.length === 6);
				for (const [i, { id, sha256 }] of importPlan.entries()) {
					assert.ok(/^[a-z0-9-]+$/.test(id));
					const file = `evidence/${id}.json`;
					const raw = await readFile(join(ctx.cwd, file));
					assert.equal(hash(raw), sha256);
					const callId = `archive_${i}|fc_archive_${i}`;
					const lines = raw.toString("utf8").trimEnd().split("\n").length;
					const args = { path: `${file}:1-${lines}:raw`, i: "Reading the frozen original research receipt" };
					importing = args.path;
					const result = await read.execute(callId, args, undefined, undefined);
					importing = undefined;
					assert.ok(!result.isError);
					// Native read may normalize EOL/trailing whitespace, but cannot silently omit a record.
					const text = result.content.filter(c => c.type === "text").map(c => c.text).join("\n");
					assert.ok(text.replaceAll("\r\n", "\n").includes(raw.toString("utf8").replaceAll("\r\n", "\n").trimEnd()), id);
					const timestamp = 10 + i * 4;
					journal.appendMessage({ role: "user", content: `Archive the completed study receipt ${id} in chronology.`, timestamp });
					journal.appendMessage({ role: "assistant", timestamp: timestamp + 1, api: model.api, provider: model.provider,
						model: model.id, usage, stopReason: "toolUse", content: [{ type: "toolCall", name: "read", id: callId, arguments: args }] });
					journal.appendMessage({ role: "toolResult", timestamp: timestamp + 2,
						toolName: "read", toolCallId: callId, isError: false, content: result.content });
				}
				sync();
				await journal.flush();
				assert.ok(journal.getSessionFile());
				await writeFile(join(root, "journal-author.txt"), journal.getSessionFile()!, { flag: "wx" });
			} else {
				assert.ok(journal.getSessionFile() && journal.getBranch().some(e => e.type === "message"));
				const content = (await notes.execute("read-resumed-notebook", {}, undefined, undefined)).details?.text;
				assert.ok(content && content.length);
				if (mode === "continue") {
					const saved = JSON.parse(content);
					assert.ok(record(saved.facts) && protectedNote(content, saved.facts));
					initialFacts = saved.facts;
					initialNoteId = getContextNotes(journal.getBranch())?.entryId;
					const plan = JSON.parse(await readFile(join(root, "import.json"), "utf8"));
					assert.ok(Array.isArray(plan) && plan.length === 6);
					for (const {id, sha256} of plan) {
						assert.ok(/^[a-z0-9-]+$/.test(id));
						const file = `evidence/${id}.json`;
						const original = await readFile(join(ctx.cwd, file));
						assert.equal(hash(original), sha256);
						readPaths.add(`${file}:raw`);
						readPaths.add(`${file}:1-${original.toString("utf8").trimEnd().split("\n").length}:raw`);
					}
					const observation = await readFile(join(ctx.cwd, auditPath));
					assert.equal(hash(observation), process.env.RU_TRAJECTORY_AUDIT_SHA256);
					audit = observation.toString("utf8").replaceAll("\r\n", "\n").trimEnd();
					readPaths.add(`${auditPath}:raw`);
				}
				if (mode === "rebuild-view") {
					const result = await owner.compact();
					assert.equal((result.details as {kind?: string})?.kind, "experimental-context-rollover");
					await journal.flush();
				}
				if (mode.endsWith("-view")) {
					const tools = owner.agent.state.tools.map(({name, description, parameters}) => ({name, description, parameters}));
					const params = buildParams(model, { systemPrompt: ["Local structural verification only."], tools,
						messages: convertToLlm(owner.buildDisplaySessionContext().messages, model) },
						{ reasoning: "max", sessionId: "ru-trajectory-structural" }, undefined).params;
					assert.ok(Array.isArray(params.input));
					const notebookVisible = params.input.some(item => "role" in item &&
						(typeof item.content === "string" ? item.content.includes(content) :
							item.content.some(part => "text" in part && part.text.includes(content))));
					assert.ok(notebookVisible, "The model note is not projected in the rebuilt request");
					const calls = new Set(params.input.filter(r => r.type === "function_call").map(r => r.call_id));
					const results = params.input.filter(r => r.type === "function_call_output").map(r => r.call_id);
					assert.ok(results.every(id => calls.has(id)) && results.length === calls.size);
					const original = await readFile(join(ctx.cwd, "evidence", "native-rollover.json"), "utf8");
					const comparable = (s: string) => s.replaceAll("\r\n", "\n").trimEnd();
					const earlier = journal.getBranch().find(e => e.type === "message" && e.message.role === "toolResult" &&
						e.message.toolCallId === "archive_1|fc_archive_1");
					assert.ok(earlier?.type === "message" && earlier.message.role === "toolResult" &&
						earlier.message.content.some(c => c.type === "text" && comparable(c.text).includes(comparable(original))));
					importing = `evidence/native-rollover.json:1-${original.trimEnd().split("\n").length}:raw`;
					const stableRaw = await read.execute("recover-old-original", { path: importing }, undefined, undefined);
					importing = undefined;
					assert.ok(!stableRaw.isError && stableRaw.content.some(c => c.type === "text" && comparable(c.text).includes(comparable(original))));
					process.stdout.write(`RU_TRAJECTORY_VIEW ${JSON.stringify({ mode, noteSha256: hash(content), items: params.input.length,
						bytes: Buffer.byteLength(JSON.stringify(params.input)), fingerprints: params.input.map(x => hash(JSON.stringify(x))),
						originalPairs: results.filter(id => id.startsWith("archive_")).length, completePairs: results.length,
						compactions: journal.getBranch().filter(e => e.type === "compaction").length,
						notebookVisible, exactOriginalRecovered: true })}\n`);
				}
			}
			ready = true;
			process.stdout.write("RU_TRAJECTORY_READY\n");
		} catch (error) {
			process.stderr.write(`RU_TRAJECTORY_SETUP ${error instanceof Error ? error.message : "failed"}\n`);
			process.exit(2);
		}
	});
}
