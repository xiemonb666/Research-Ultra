import assert from "node:assert/strict";
import { realpath } from "node:fs/promises";
import { basename, join } from "node:path";
import { getAgentDir } from "@oh-my-pi/pi-utils";
import type { ExtensionAPI } from "@oh-my-pi/pi-coding-agent";

const groupedRead = "released/scope.json:raw;released/validation.csv:raw;released/local.json:raw";

export default function (pi: ExtensionAPI) {
	let ready = false;
	pi.on("session_start", async (_event, ctx) => {
		try {
			const root = process.env.RU_VALIDATION_ROOT ?? "";
			assert.ok(basename(root).startsWith("RU validation "));
			assert.equal(await realpath(ctx.cwd), await realpath(join(root, "work")));
			assert.equal(await realpath(getAgentDir()), await realpath(join(root, "profile", "omp", "agent")));
			assert.equal(ctx.model?.baseUrl, process.env.RU_VALIDATION_ENDPOINT);
			assert.equal(ctx.model?.id, "gpt-6.2-sol");
			assert.equal(ctx.model?.provider, "pixel");
			assert.equal(pi.getThinkingLevel(), "max");
			assert.equal(process.env.PIXEL_API_KEY, "ru-validation-local-transport");
			ready = true;
			process.stdout.write("RU_VALIDATION_READY\n");
		} catch (error) {
			process.stderr.write(`RU_VALIDATION_SETUP ${error instanceof Error ? error.message : "failed"}\n`);
			process.exit(2);
		}
	});
	pi.on("tool_call", event => {
		if (ready && event.toolName === "read" && event.input.path === groupedRead) return;
		process.stdout.write("RU_VALIDATION_REFUSED_TOOL\n");
		return {block: true, reason: "Only the registered grouped evidence read is available in this evaluation."};
	});
}
