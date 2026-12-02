import { createHash } from "node:crypto";
import { appendFileSync, writeFileSync } from "node:fs";
import type { ExtensionAPI } from "@oh-my-pi/pi-coding-agent";
import { probeDaemon } from "@oh-my-pi/pi-coding-agent/daemon/client";
import { isPidAlive } from "@oh-my-pi/pi-utils";
import { dirname, join } from "node:path";
import { launchWave } from "../assets/agent/research-ultra/control_center_wave";

/** Test-only observer. The released control center never loads this file. */
export default function controlCenterProbe(pi: ExtensionAPI) {
	const target = process.env.OMP_RU_TEST_RECEIPT;
	if (!target) return;
	if (process.env.OMP_RU_TEST_STOP_BROKER === "1") {
		const scratch = join(dirname(target), "broker");
		if (process.env.OMP_DAEMON_DIR !== scratch) throw new Error("Wrong test broker scope");
		pi.on("session_start", async () => {
			const broker = await probeDaemon();
			if (broker) {
				const { pid } = broker.welcome.daemon;
				try { await broker.request({ op: "shutdown" }); }
				finally { broker.close(); }
				const deadline = Date.now() + 3000;
				while (Date.now() < deadline && isPidAlive(pid)) await Bun.sleep(25);
				if (isPidAlive(pid)) throw new Error("Test broker still running");
			}
			writeFileSync(`${target}.broker-stopped`, "ok\n");
		});
		return;
	}
	let turns = 0;
	let requests = 0;
	pi.on("agent_start", () => { turns++; });
	pi.on("before_provider_request", () => { requests++; });
	pi.registerCommand("ru-test-confirm", { async handler(_args, ctx) {
		const answer = await ctx.ui.confirm("Release safety confirmation", "Esc must dismiss this native prompt, not intercept the composer.");
		writeFileSync(`${target}.answer`, JSON.stringify(answer));
	} });
	pi.registerCommand("ru-test-identity", { async handler(_args, ctx) {
		writeFileSync(`${target}.identity`, JSON.stringify({ session: ctx.sessionManager.getSessionId(), native: ctx.agent.id }));
	} });
	pi.registerCommand("ru-test-foreign-wave", { async handler(_args, ctx) {
		const checkout = join(ctx.cwd, "nested-checkout");
		const result = await launchWave({ ...ctx, cwd: checkout }, ["train"]);
		writeFileSync(`${target}.foreign-wave`, JSON.stringify(result));
	} });
	pi.registerCommand("ru-test-advisor-delivery", { async handler() {
		const note = "Keep the matched control.\n保留配对对照 Δ。";
		pi.sendMessage({ customType: "advisor", display: true, attribution: "agent", content: note,
			details: { notes: [{ note, advisor: "Offline Fixture", severity: "blocker", turn: 3, turnsAgo: 1 }] } }, { triggerTurn: false });
	} });
	pi.registerCommand("ru-test-snapshot", {
		async handler(_args, ctx) {
			const hash = (value: unknown) => createHash("sha256").update(JSON.stringify(value)).digest("hex");
			const tools = pi.getAllTools().map(tool => [tool.name, hash([tool.description, tool.parameters])] as const);
			appendFileSync(target, JSON.stringify({ turns, requests, prompt: hash(ctx.getSystemPrompt()),
				branch: hash(ctx.sessionManager.getBranch()), tools }) + "\n");
		},
	});
}
