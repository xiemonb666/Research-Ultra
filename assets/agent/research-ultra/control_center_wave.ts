import { AsyncJobManager } from "@oh-my-pi/pi-coding-agent/async";
import type { ExtensionContext } from "@oh-my-pi/pi-coding-agent";
import { createHash } from "node:crypto";
import { inProject, projectDriver } from "./research_project_client";

/** Start a workflow using the native owner/delivery path. The scheduler checks approval before launching. */
export async function launchWave(ctx: ExtensionContext, targets: string[], advance?: string, notifyText: (source: string | TemplateStringsArray, ...slots: unknown[]) => string = (source, ...slots) =>
	typeof source === "string" ? source : source.reduce((text, part, index) => text + (index ? String(slots[index - 1]) : "") + part, ""),
	queue: { priority?: number; wait?: boolean; signal?: AbortSignal; guard?: () => boolean } = {}) {
	const binding = projectDriver(true);
	const sessionId = ctx.sessionManager.getSessionId(), cwd = ctx.sessionManager.getCwd();
	if (!binding || !await inProject(binding, ctx).catch(() => false) || queue.signal?.aborted ||
		ctx.sessionManager.getSessionId() !== sessionId || ctx.sessionManager.getCwd() !== cwd) {
		ctx.ui.notify(notifyText("Workflow project unavailable. Reopen Research Ultra with launch --project <directory>."), "warning");
		return { state: "refused" } as const;
	}
	const { root: project, python, driver } = binding;
	const manager = AsyncJobManager.instance();
	if (!manager || !ctx.getAsyncJobSnapshot()) {
		ctx.ui.notify(notifyText("Local workflow execution is unavailable in this session; use the release's tasks CLI."), "warning");
		return { state: "unavailable" } as const;
	}
	if (targets.length > 16 || !targets.every(t => /^[a-z0-9][a-z0-9_-]{0,71}$/.test(t))) {
		ctx.ui.notify(notifyText("Use /research run [approved-task-id …]"), "warning");
		return { state: "refused" } as const;
	}
	const id = `ru-wave-${createHash("sha256").update(JSON.stringify([project, sessionId, [...targets].sort(), advance])).digest("hex").slice(0, 12)}`;
	const existing = manager.getJob(id);
	if (existing?.status === "running") {
		ctx.ui.notify(notifyText("An owning native workflow is already active; inspect Work or /jobs."), "info");
		return { state: "already_running", job: id } as const;
	}
	const ownerId = ctx.agent.id;
	try {
		if (queue.guard && !queue.guard()) return { state: "refused" } as const;
		const name = manager.register("bash", "Research Ultra authorized workflow", async ({ signal, jobId }) => {
			const argv = [python, "-B", driver, "run", ...(queue.priority === undefined ? [] : ["--priority", String(queue.priority)]),
				...(queue.wait ? ["--queued"] : []), ...(advance === undefined ? targets.flatMap(t => ["--until", t]) : ["--advance", advance])];
			const child = Bun.spawn(argv, { cwd: project, env: { ...process.env, OMP_RU_NATIVE_JOB: jobId, OMP_RU_WAVE_OWNER: sessionId },
				stdin: "ignore", stdout: "pipe", stderr: "pipe", signal });
			const [code, out, err] = await Promise.all([child.exited, new Response(child.stdout).text(), new Response(child.stderr).text()]);
			const text = `Research Ultra workflow ${jobId} (scheduler exit ${code})\n${(out || err).trim().slice(0, 8000)}`;
			if (code !== 0) throw new Error(text);
			return text;
		}, { ownerId, id });
		ctx.ui.notify(notifyText`Workflow ${name} registered with OMP. Check the workstation queue for progress.`, "info");
		return { state: "registered", job: name } as const;
	} catch {
		ctx.ui.notify(notifyText("Native workflow registration failed; no new wave was accepted."), "warning");
		return { state: "unavailable" } as const;
	}
}
