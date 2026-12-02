import type { ExtensionAPI, ExtensionContext } from "@oh-my-pi/pi-coding-agent";
import { expect, spyOn, test } from "bun:test";
import { copyFileSync, mkdirSync, mkdtempSync, readFileSync, realpathSync, renameSync, rmSync, writeFileSync } from "node:fs";
import { tmpdir } from "node:os";
import { join, resolve } from "node:path";
import { installAssets } from "../assets/agent/research-ultra/research_assets_runtime";
import { installResearchInstructions } from "../assets/agent/research-ultra/research_instructions";

const ASSETS = resolve(import.meta.dir, "../assets/agent/research-ultra");
const OVERLAY = "research-ultra:current-principles:v1";
const stale = { role: "custom", customType: OVERLAY, content: "stale policy", display: false, timestamp: 0 };

type Message = typeof stale;
type Hook = (event: { messages: Message[] }, ctx: ExtensionContext) => Promise<{ messages: Message[] } | undefined>;
type Payload = { input: { role: string; content: { type: string; text: string }[] }[]; instructions?: string };

test("RPG overlay caches verified emptiness and invalidates on scoped commits, time and replacement", async () => {
	const base = realpathSync(mkdtempSync(join(tmpdir(), "ru-policy-context-")));
	const catalog = join(base, "catalog.sqlite"), registry = join(base, "network.sqlite");
	const checkout = join(base, "beta"), calls = join(base, "native-reads"), clock = join(base, "clock");
	const python = process.env.OMP_RU_TASK_PYTHON ?? Bun.which("python");
	if (!python) throw new Error("Research Ultra's configured Python is required for this fixture.");
	const originalCatalog = process.env.OMP_RU_ASSETS_DB, originalRegistry = process.env.OMP_RU_ASSETS_NETWORK;
	const now = spyOn(Date, "now").mockReturnValue(100_000);
	const fixture = `
from pathlib import Path
import sys
sys.path.insert(0, ${JSON.stringify(ASSETS)})
import research_principles
from research_assets import Assets
from research_network import Network
base = Path(${JSON.stringify(base)})
catalog, registry = base / 'catalog.sqlite', base / 'network.sqlite'
research_principles.wall = lambda: float((base / 'clock').read_text())
def origin(project):
    session = f'{project}-session'
    return {'session': session, 'root': session, 'native': 'Main', 'role': 'main', 'depth': 0}
`;
	const setup = (script: string) => {
		const result = Bun.spawnSync([python, "-B", "-c", fixture + script], { cwd: base, stdout: "pipe", stderr: "pipe" });
		if (result.exitCode !== 0) throw new Error(new TextDecoder().decode(result.stderr));
	};
	const nativeReads = () => readFileSync(calls, "utf8").trim().split("\n").length;
	let handler: Hook | undefined;
	let prepare: ((event: { payload: Payload }, ctx: ExtensionContext) => Payload | undefined) | undefined;
	const optional = () => ({ optional() {} });
	const api = {
		on(name: string, fn: Hook | NonNullable<typeof prepare>) {
			if (name === "context") handler = fn as Hook;
			if (name === "before_provider_request") prepare = fn as NonNullable<typeof prepare>;
		},
		registerTool() {},
		zod: { object() {}, record: optional, string: optional, unknown() {} },
	} as unknown as ExtensionAPI;
	let leaf = "opening";
	const ctx = { cwd: checkout, model: { provider: "pixel", api: "openai-responses", id: "gpt-6.2-sol" }, sessionManager: {
		getSessionId: () => "beta-session", getLeafId: () => leaf, getSessionFile: () => undefined,
	} } as unknown as ExtensionContext;
	const render = async (messages: Message[] = []) => (await handler!({ messages }, ctx))?.messages ?? messages;
	const payloadOf = (messages: Message[]): Payload => ({ input: messages.map(message => ({ role: "user",
		content: [{ type: "input_text", text: message.content }] })) });
	const send = (payload: Payload) => prepare!({ payload }, ctx) ?? payload;
	try {
		process.env.OMP_RU_ASSETS_DB = catalog;
		process.env.OMP_RU_ASSETS_NETWORK = registry;
		mkdirSync(checkout);
		mkdirSync(join(base, "alpha"));
		writeFileSync(clock, "100");
		writeFileSync(join(base, "research_assets.py"), `${fixture}
with (base / 'native-reads').open('a', encoding='ascii') as count:
    count.write('read\\n')
from research_assets import main
code = main()
assert not {'research_graph', 'research_graph_evidence', 'research_asset_migration'} & sys.modules.keys()
raise SystemExit(code)
`);
		setup(`
for name in ('alpha', 'beta'):
    with Network(registry, base / name, create=True) as network:
        network.enroll(name)
        network.touch(*network.identity(origin(name)), {})
with Assets(catalog, registry, base / 'alpha', create=True, operator=True):
    pass
`);
		const projectInstruction = installResearchInstructions(api, (_ctx, text) => text);
		installAssets(api, { root: checkout, driver: join(base, "tasks.py"), python }, () => ({
			session: "beta-session", root: "beta-session", native: "Main", role: "main", depth: 0,
		}), projectInstruction);
		expect(await render()).toEqual([]);
		expect(nativeReads()).toBe(1);
		setup(`
with Network(registry, base / 'beta') as network:
    network.touch(*network.identity(origin('beta')), {'status': 'running'})
`);
		expect(await render([stale])).toEqual([]);
		expect(nativeReads()).toBe(1);

		setup(`
with Network(registry, base / 'alpha') as network:
    network.grant('alpha', 'beta', {'governance'})
with Assets(catalog, registry, base / 'alpha', operator=True) as store:
    for item, fields in (
        ('timed-rule', {'scope': 'global', 'starts_at': 105, 'expires_at': 110, 'effect': {'key': 'data.control', 'value': False}}),
        ('scoped-rule', {'scope': 'project', 'projects': ['beta'], 'effect': {'key': 'data.control', 'value': True}}),
    ):
        draft = store.execute('rpg', 'propose', {'id': item, 'expected': 0, 'level': 'HARD',
            'title': item, 'summary': f'Keep {item}', 'body': 'Fixture rule.', **fields})
        store.execute('rpg', 'approve', {'id': item, 'expected': draft['head'], 'version': draft['version'], 'reason': 'Fixture approval.'})
`);
		const scoped = send(payloadOf(await render([stale])));
		expect(scoped.instructions).toContain("scoped-rule@2");
		expect(scoped.instructions).not.toContain("timed-rule");
		expect(nativeReads()).toBe(2);
		const changingBranch = render([stale]);
		leaf = "different-branch";
		expect(await changingBranch).toEqual([]);

		now.mockReturnValue(105_000);
		writeFileSync(clock, "105");
		const conflict = payloadOf(await render());
		expect(send(conflict).instructions).toContain("blocks new governed decisions");
		expect(send(conflict).instructions).toContain("timed-rule@2");
		expect(nativeReads()).toBe(3);
		setup(`
with Network(registry, base / 'alpha') as network:
    network.grant('alpha', 'beta', set(), revoke=True)
`);
		expect(send(conflict)).toEqual({ input: [] });
		const afterRevocation = payloadOf(await render([stale]));
		const revoked = send(afterRevocation);
		expect(revoked.instructions).toContain("timed-rule@2");
		expect(revoked.instructions).not.toContain("scoped-rule");
		expect(revoked.instructions).not.toContain("conflict");
		expect(nativeReads()).toBe(4);

		now.mockReturnValue(110_000);
		writeFileSync(clock, "110");
		expect(send(afterRevocation)).toEqual({ input: [] });
		expect(await render([stale])).toEqual([]);
		expect(nativeReads()).toBe(5);
		const saved = join(base, "preserved.sqlite");
		renameSync(catalog, saved);
		copyFileSync(saved, catalog);
		expect(await render()).toEqual([]);
		expect(nativeReads()).toBe(6);
		rmSync(catalog);
		const unavailable = send(payloadOf(await render([stale])));
		expect(unavailable.instructions).toContain("could not verify current RPG principles");
	} finally {
		if (originalCatalog === undefined) delete process.env.OMP_RU_ASSETS_DB;
		else process.env.OMP_RU_ASSETS_DB = originalCatalog;
		if (originalRegistry === undefined) delete process.env.OMP_RU_ASSETS_NETWORK;
		else process.env.OMP_RU_ASSETS_NETWORK = originalRegistry;
		now.mockRestore();
		rmSync(base, { force: true, recursive: true });
	}
}, 12_000);
