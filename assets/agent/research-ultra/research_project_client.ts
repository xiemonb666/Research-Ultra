import type { ExtensionContext } from "@oh-my-pi/pi-coding-agent";
import { access, lstat, realpath } from "node:fs/promises";
import { dirname, isAbsolute, join, relative, sep } from "node:path";
import type { TaskSnapshot } from "./control_center_tasks";

export interface ProjectActor {
	session: string;
	root: string;
	native: string;
	depth: number;
	role: string;
	parent?: string;
}

export interface ProjectDriver {
	root: string;
	launchCwd?: string;
	python: string;
	driver: string;
	knowledge?: string;
}

export function projectDriver(allowCenter = false): ProjectDriver | undefined {
	const env = process.env;
	const root = env.OMP_RU_PROJECT_ROOT ?? (allowCenter ? env.OMP_RU_CENTER_ROOT : undefined);
	const python = env.OMP_RU_TASK_PYTHON, driver = env.OMP_RU_TASK_DRIVER;
	if (!root || !python || !driver || ![root, python, driver].every(isAbsolute)) return;
	return { root, launchCwd: env.OMP_RU_PROJECT_CWD, python, driver, knowledge: env.OMP_RU_KNOWLEDGE_DB };
}

async function checkoutBoundary(path: string) {
	const stat = async (candidate: string) => {
		try { return await lstat(candidate); }
		catch (error) { if ((error as NodeJS.ErrnoException).code === "ENOENT") return undefined; throw error; }
	};
	const git = await stat(join(path, ".git"));
	return git?.isDirectory() || git?.isFile() || (await stat(join(path, ".ru-tasks", "state.sqlite")))?.isFile() === true;
}

export async function inProject(project: Pick<ProjectDriver, "root" | "launchCwd">, ctx: Pick<ExtensionContext, "cwd">) {
	const cwd = await realpath(ctx.cwd);
	const subdir = relative(project.root, cwd);
	if (!subdir) return true;
	if (isAbsolute(subdir) || subdir === ".." || subdir.startsWith(`..${sep}`)) return false;
	for (let path = cwd; relative(project.root, path); path = dirname(path)) {
		if (await checkoutBoundary(path)) return false;
	}
	return (project.launchCwd !== undefined && relative(cwd, project.launchCwd) === "") || await checkoutBoundary(project.root);
}

const DEFINE_REJECTION = "Research Ultra: define rejected: ";
class DefineRejected extends Error {}

async function drive<T>(project: ProjectDriver, command: readonly string[], input?: string, signal?: AbortSignal, define = false): Promise<T> {
	const bounded = AbortSignal.timeout(15000);
	const child = Bun.spawn([project.python, "-B", project.driver, "--project", project.root, ...command], {
		cwd: project.root, stdin: input === undefined ? "ignore" : new Blob([input]), stdout: "pipe", stderr: "pipe",
		env: { PATH: process.env.PATH, SYSTEMROOT: process.env.SYSTEMROOT, HOME: process.env.HOME,
			USERPROFILE: process.env.USERPROFILE, TEMP: process.env.TEMP, TMP: process.env.TMP, PYTHONIOENCODING: "utf-8",
			OMP_RU_KNOWLEDGE_DB: project.knowledge, OMP_RU_NETWORK_DB: process.env.OMP_RU_NETWORK_DB,
			OMP_RU_ASSETS_DB: process.env.OMP_RU_ASSETS_DB, OMP_RU_ASSETS_NETWORK: process.env.OMP_RU_ASSETS_NETWORK },
		signal: signal ? AbortSignal.any([signal, bounded]) : bounded,
	});
	const [code, output, diagnostic] = await Promise.all([child.exited, new Response(child.stdout).text(), new Response(child.stderr).text()]);
	if (code !== 0) {
		const message = diagnostic.trim();
		if (define && code === 2 && !output && message.startsWith(DEFINE_REJECTION)) {
			throw new DefineRejected(`${message.slice(DEFINE_REJECTION.length)}. No part of the batch was committed. Correct the indicated issue and resubmit data.tasks.`);
		}
		throw new Error(message.slice(0, 260) || (define ? "Project command did not complete." : "Project command did not complete. Inspect the ledger before resubmitting."));
	}
	return JSON.parse(output) as T;
}

export function projectRequest<T>(project: ProjectDriver, origin: ProjectActor, action: string, data: object, signal?: AbortSignal) {
	const request = JSON.stringify({ origin, action, data });
	const define = action === "define";
	if (Buffer.byteLength(request) > 65536) {
		throw new Error(define ? "data.tasks exceeds the 64 KiB request limit. No part of the batch was committed. Shorten the declaration, keeping any same-batch prerequisites, and resubmit." : "Project arguments exceed 64 KiB.");
	}
	const result = drive<T>(project, ["collaborate"], request, signal, define);
	return define ? result.catch(error => {
		if (error instanceof DefineRejected || signal?.aborted) throw error;
		const detail = error instanceof Error ? error.message : "Project command did not complete.";
		throw new Error(`Define outcome unconfirmed. Check each task ID with research_lookup board before resubmitting. ${detail}`);
	}) : result;
}

export async function projectTodos(project: ProjectDriver, signal?: AbortSignal): Promise<TaskSnapshot | undefined> {
	try {
		await access(join(project.root, ".ru-tasks", "state.sqlite"));
	} catch (error) {
		if ((error as NodeJS.ErrnoException).code === "ENOENT") return;
		throw error;
	}
	return drive<TaskSnapshot>(project, ["todo"], undefined, signal);
}

export function projectGoal<T>(project: ProjectDriver, operation: "view" | "create" | "patch", data: object, signal?: AbortSignal) {
	return drive<T>(project, ["goal", operation], JSON.stringify(data), signal);
}

export function projectBehavior<T>(project: ProjectDriver, operation: string, data: object, signal?: AbortSignal) {
	return drive<T>(project, ["behavior", operation], JSON.stringify(data), signal);
}
