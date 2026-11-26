import { AsyncJobManager } from "@oh-my-pi/pi-coding-agent/async";
import type { ExtensionContext } from "@oh-my-pi/pi-coding-agent";
import { createHash } from "node:crypto";
import { isAbsolute } from "node:path";

/** An explicit operator wave: use the native owner/delivery path, without a model-authored job widget. */
export function launchWave(ctx: ExtensionContext, targets: string[]) {
	const python = process.env.OMP_RU_TASK_PYTHON;
	const driver = process.env.OMP_RU_TASK_DRIVER;
	const manager = AsyncJobManager.instance();
	if (!python || !driver || !isAbsolute(python) || !isAbsolute(driver) || !manager || !ctx.getAsyncJobSnapshot()) {
		ctx.ui.notify("Local workflow execution is unavailable in this session; use the release's tasks CLI.", "warning");
		return;
	}
	if (targets.length > 16 || !targets.every(t => /^[a-z0-9][a-z0-9_-]{0,71}$/.test(t))) {
		ctx.ui.notify("Use /research run [approved-task-id …]", "warning");
		return;
	}
	const id = `ru-wave-${createHash("sha256").update(ctx.cwd).digest("hex").slice(0, 12)}`;
	const existing = manager.getJob(id);
	if (existing?.status === "running") {
		ctx.ui.notify("An owning native workflow is already active; inspect Work or /jobs.", "info");
		return;
	}
	const ownerId = ctx.agent.id;
	try {
		const name = manager.register("bash", "Research Ultra authorized workflow", async ({ signal, jobId }) => {
			const argv = [python, "-B", driver, "run", ...targets.flatMap(t => ["--until", t])];
			const child = Bun.spawn(argv, { cwd: ctx.cwd, env: { ...process.env, OMP_RU_NATIVE_JOB: jobId },
				stdin: "ignore", stdout: "pipe", stderr: "pipe", signal });
			const [code, out, err] = await Promise.all([child.exited, new Response(child.stdout).text(), new Response(child.stderr).text()]);
			const text = `Research Ultra workflow ${jobId} (scheduler exit ${code})\n${(out || err).trim().slice(0, 8000)}`;
			if (code !== 0) throw new Error(text);
			return text;
		}, { ownerId, id });
		ctx.ui.notify(`Workflow ${name} registered with OMP. Check Work for progress; OMP will deliver completion.`, "info");
	} catch {
		ctx.ui.notify("Native workflow registration failed; no new wave was accepted.", "warning");
	}
}
