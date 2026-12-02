import { lstat, realpath } from "node:fs/promises";
import { basename, dirname, isAbsolute, join, relative, resolve } from "node:path";
import type { Source } from "./control_center_data";
import { alias, taskEvents, type EventSlice } from "./control_center_observation";
import { inProject } from "./research_project_client";

export interface ProjectScope {
	root: string;
	id: string;
	origin: "directory" | "checkout" | "launcher";
}
export interface LinkedProjects extends EventSlice {
	projects: { id: string; title: string }[];
	unavailable: number;
}

async function pathInfo(path: string) {
	try { return await lstat(path); }
	catch (error) { if ((error as NodeJS.ErrnoException).code === "ENOENT") return undefined; throw error; }
}

export async function projectScope(cwd: string, launcher?: string): Promise<Source<ProjectScope>> {
	try {
		if (!isAbsolute(cwd)) return { state: "unavailable" };
		const root = await realpath(cwd);
		if (launcher && isAbsolute(launcher) && await realpath(launcher) === resolve(launcher)) {
			const named = resolve(launcher), subdir = relative(named, root);
			if (await inProject({ root: named, launchCwd: process.env.OMP_RU_PROJECT_CWD }, { cwd: root })) {
				return { state: "ready", value: { root: named, id: alias("project", named), origin: subdir ? "checkout" : "launcher" } };
			}
			return { state: "unavailable" };
		}
		let path = root;
		for (let i = 0; i < 12; i++) {
			// A leaf ledger takes precedence. Stop at the first checkout boundary even if it has no ledger.
			const marker = await pathInfo(join(path, ".git"));
			const ledger = i === 0 ? await pathInfo(join(path, ".ru-tasks", "state.sqlite")) : undefined;
			if (marker || ledger || dirname(path) === path) break;
			path = dirname(path);
		}
		const checkout = path !== root && await pathInfo(join(path, ".git")) && await realpath(path) === path;
		const selected = checkout ? path : root;
		return { state: "ready", value: { root: selected, id: alias("project", selected), origin: checkout ? "checkout" : "directory" } };
	} catch { return { state: "unavailable" }; }
}

/** Only roots explicitly selected by the operator at launch. Never open peer mail, Lab, or memory here. */
export async function linkedProjects(current: string, selection: string | undefined): Promise<Source<LinkedProjects>> {
	if (!selection) return { state: "unset" };
	try {
		if (selection.length > 8192) return { state: "unavailable" };
		const paths: unknown = JSON.parse(selection);
		if (!Array.isArray(paths) || paths.length > 8 || paths.some(path => typeof path !== "string" || !isAbsolute(path))) return { state: "unavailable" };
		const output: LinkedProjects = { projects: [], events: [], capped: false, unavailable: 0 };
		const seen = new Set([current]);
		for (const value of paths as string[]) {
			try {
				const root = await realpath(value);
				if (root !== resolve(value) || !(await lstat(root)).isDirectory()) { output.unavailable++; continue; }
				if (seen.has(root)) continue;
				seen.add(root);
				const file = join(root, ".ru-tasks", "state.sqlite");
				if (await realpath(file) !== file || !(await lstat(file)).isFile()) { output.unavailable++; continue; }
				const rows = taskEvents(file, root);
				if (rows.state !== "ready") { output.unavailable++; continue; }
				const id = alias("project", root);
				output.projects.push({ id, title: basename(root) });
				output.capped ||= rows.value.capped;
				for (const event of rows.value.events) {
					if (event.state.startsWith("blind_") || !["harness", "science", "knowledge"].includes(event.kind)) continue;
					output.events.push({ id: `${id}:${event.id}`, at: event.at, project: id, kind: event.kind,
						source: "ledger", label: event.label, state: event.state, task: event.task,
						details: event.details.filter(detail => detail.startsWith("Ledger sequence")) });
				}
			} catch { output.unavailable++; }
		}
		return { state: "ready", value: output };
	} catch { return { state: "unavailable" }; }
}
