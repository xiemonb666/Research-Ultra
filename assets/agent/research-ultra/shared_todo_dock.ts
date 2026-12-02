import type { ExtensionContext } from "@oh-my-pi/pi-coding-agent";
import { InteractiveMode } from "@oh-my-pi/pi-coding-agent/modes/interactive-mode";
import { markdownToPhases, phasesToMarkdown, resolveTodoMarkdownPath } from "@oh-my-pi/pi-coding-agent/tools/todo";
import { formatPhaseDisplayName, type TodoPhase } from "@oh-my-pi/pi-coding-agent/tools/details/todo";
import { copyToClipboard } from "@oh-my-pi/pi-coding-agent/utils/clipboard";
import { computed, signal, UiNode } from "@oh-my-pi/pi-tui";
import { truncate, visibleWidth, wrap } from "@oh-my-pi/pi-tui/text/width";
import { createHash, randomUUID } from "node:crypto";
import { readFile, writeFile } from "node:fs/promises";
import { language } from "./control_center_i18n";
import { textNode } from "./control_center_view";
import { EMPTY_PLAN, parseBranchPlan, placementRoot, planHud, PLAN_ENTRY, PRIVATE_TODO_ENTRY, SHARED_TASK_ID, TODO_FOCI,
	todoFocusLabel, unifiedPlan, withTodoRoot, type BranchPlan, type TodoFocus } from "./shared_todo_plan";
import type { TodoView } from "./control_center_todo";
import { inProject, projectDriver, projectTodos } from "./research_project_client";
import { cancelTodoWrites, importLegacyTodo, journalPrivateSnapshot, journalPrivateTodo, journalTodoPlan, readTodoMarkdown,
	runSharedTodo, todoBindingError, todoCheckout, todoMutationText, updatePrivateTodo, type NativeTodoArgs } from "./shared_todo_native";

// OMP 19.2 reserves /todo ahead of extension commands and mounts it twice.
// Use its TUI dispatch seam only in the launch that disables its native tool.
const portKey = Symbol.for("research-ultra:todo-port:v1");
type Ports = { modes: WeakMap<object, InteractiveMode>;
	ports: WeakMap<InteractiveMode, { run: (args: string) => Promise<void>; dispose: () => void }>; installed: boolean };
const host = InteractiveMode.prototype as InteractiveMode & { [portKey]?: Ports };
const portState = host[portKey] ??= { modes: new WeakMap(), ports: new WeakMap(), installed: false };
const { modes, ports } = portState;
const TARGET_COMMANDS = { start: "start", claim: "start", done: "done", finish: "done", drop: "drop", release: "release",
	rm: "rm", assign: "assign" } as const;
const HELP = "Research Ultra Todo\n/todo [show|history|expand|collapse]\n/todo show mine|session|whole\n/todo focus <@id|auto>\n/todo init|append [\"phase\"] <work>\n/todo start|release <@id>\n/todo done|drop <@id> <result or reason>\n/todo assign <@id> <Agent ID|clear>\n/todo order <@id> <rank|auto>\n/todo import [<path>|--legacy [--replace]]\n/todo publish [@plan]\n/todo private [view|append|start|done|drop|rm|export|copy]\n/todo export [<path>]";
const textLayout = { measure: visibleWidth, truncate, wrap };
export function installTodoDockPort() {
	if (portState.installed || process.env.OMP_RU_EXCLUSIVE_TODO !== "1") return;
	portState.installed = true;
	const { initHooksAndCustomTools } = InteractiveMode.prototype;
	InteractiveMode.prototype.initHooksAndCustomTools = function (this: InteractiveMode) {
		modes.set(this.sessionManager, this);
		// Both terminal and native status layouts reference this window.
		Object.assign(this.hud.todo, { window: () => undefined });
		return initHooksAndCustomTools.call(this);
	};
	InteractiveMode.prototype.handleTodoCommand = async function (this: InteractiveMode, args: string) {
		const port = ports.get(this);
		if (port) await port.run(args);
		else this.showError("Research Ultra Todo is unavailable in this session. Use launch --project <directory>.");
	};
}

interface Options {
	shared: () => TodoView | undefined;
	checkout: () => string;
	detailed: () => boolean;
	open?: (task?: string, history?: boolean) => void;
	signal: AbortSignal;
	changed?: () => void;
	detached?: () => void;
}

export function connectTodoDock(ctx: ExtensionContext, options: Options) {
	const mode = modes.get(ctx.sessionManager);
	if (!mode) return;
	ports.get(mode)?.dispose();
	const manager = mode.sessionManager;
	const model = mode.hud.todo;
	const managerId = manager.getSessionId();
	const branch = signal(EMPTY_PLAN);
	const privatePhases = signal<TodoPhase[]>([]);
	const project = projectDriver();
	const outside = signal(false);
	if (project) {
		void inProject(project, ctx).then(bound => {
			if (!options.signal.aborted) outside.set(!bound);
		}, () => { if (!options.signal.aborted) outside.set(true); });
	}
	let leaf: string | null | undefined;
	let lastCheckout: string | undefined;
	function refresh() {
		const next = manager.getLeafId(), checkout = options.checkout();
		if (leaf === next && lastCheckout === checkout) return;
		const prior = lastCheckout === checkout ? { leaf, plan: branch() } : undefined;
		leaf = next;
		lastCheckout = checkout;
		const entries = manager.getBranchView();
		branch.set(journalTodoPlan(entries, checkout, prior));
		privatePhases.set(journalPrivateTodo(entries) ?? []);
	}
	const selectedBranch = computed(() => {
		if (outside()) return EMPTY_PLAN;
		const saved = branch();
		return saved.checkout === options.checkout() ? saved : EMPTY_PLAN;
	});
	const layout = computed(() => {
		const view = options.shared();
		let actor: string | undefined;
		for (const member of view?.members.values() ?? []) {
			if (member.session === managerId && member.native === ctx.agent.id) { actor = member.id; break; }
		}
		return unifiedPlan(privatePhases(), view, managerId, selectedBranch(), actor);
	});
	const slot = mode.shell.dock.slot(mode.shell.native() ? "status" : "todo");
	const original = slot.view();
	const pane = new UiNode("col", { children: () => {
		if (outside()) return [textNode(language() === "zh-CN"
			? " 共享 Todo 当前目录未绑定 · launch --project <目录>"
			: " Shared Todo outside bound checkout · launch --project <dir>", "warning")];
		if (mode.viewSession.sessionManager.getSessionId() !== managerId) return [];
		const { columns, rows } = mode.shell.size();
		return planHud(layout(), Math.max(1, columns - 2), rows, model.expanded(), options.detailed(), textLayout, formatPhaseDisplayName)
			.map(row => textNode(` ${row.text}`, row.tone));
	} });
	slot.set(() => () => mode.shell.native() ? [original, pane] : pane);

	async function record(plan: BranchPlan | undefined, checkout: string, unchanged: () => boolean, phases?: TodoPhase[], source?: object) {
		if (manager.getSessionFile() && !manager.isSessionOnDisk()) await manager.ensureOnDisk();
		if (!unchanged()) throw new Error("The session branch changed. Select the task again.");
		const saved = plan && { ...plan, checkout };
		if (saved && !parseBranchPlan(saved)) throw new Error("Invalid branch plan");
		if (saved && (saved.root !== branch().root || saved.placements !== branch().placements)) cancelTodoWrites(managerId);
		if (phases) {
			manager.appendCustomEntry(PRIVATE_TODO_ENTRY, { phases, researchPlan: saved,
				source: source ?? journalPrivateSnapshot(manager.getBranch())?.origin });
			privatePhases.set(phases);
		} else manager.appendCustomEntry(PLAN_ENTRY, saved);
		if (saved) branch.set(saved);
		leaf = manager.getLeafId();
		lastCheckout = checkout;
		await manager.flush();
	}
	const mainView = () => mode.viewSession.sessionManager.getSessionId() === managerId;
	const notify = (zh: string, en: string, type: "info" | "warning" = "info") => ctx.ui.notify(language() === "zh-CN" ? zh : en, type);
	const run = async (args: string) => {
		try {
			if (manager.getSessionId() !== managerId || !mainView()) throw new Error("Return to the main session to open Research Ultra Todo.");
			refresh();
			const input = args.trim();
			const [command, target, phaseText, itemText] = input.split(/\s+/, 4);
			const verb = command?.toLowerCase();
			const id = target?.replace(/^@/u, "");
			const rest = input.slice(verb?.length ?? 0).trim();
			const checkout = options.checkout(), leafId = manager.getLeafId(), cwd = ctx.cwd;
			const unchanged = () => !options.signal.aborted && ctx.cwd === cwd && manager.getSessionId() === managerId && manager.getLeafId() === leafId &&
				options.checkout() === checkout && mainView();
			const requireCurrent = () => {
				if (!unchanged()) throw new Error("The session branch changed. Read the current Todo first.");
			};
			if (verb === "expand" || verb === "collapse") { model.expanded.set(verb === "expand"); return; }
			if (verb === "help" || verb === "?") { mode.showStatus(HELP); return; }
			if (verb === "import") {
				let phases: TodoPhase[], source: object;
				if (rest === "--legacy" || rest === "--legacy --replace") {
					const legacy = importLegacyTodo(manager.getBranch(), managerId, rest.endsWith("--replace"));
					if (!legacy.imported) { ctx.ui.notify("The legacy checklist was already imported.", "info"); return; }
					phases = legacy.phases;
					source = legacy.origin;
				} else {
					const path = resolveTodoMarkdownPath(rest, manager.getCwd());
					const contents = await readFile(path);
					const parsed = markdownToPhases(contents.toString("utf8"));
					if (parsed.errors.length) throw new Error(parsed.errors[0]);
					phases = parsed.phases;
					source = { kind: "file", path, sha256: createHash("sha256").update(contents).digest("hex") };
				}
				const count = phases.reduce((total, phase) => total + phase.tasks.length, 0);
				if (!count) throw new Error("No checklist items to import.");
				await record(undefined, checkout, unchanged, phases, source);
				ctx.ui.notify(`Imported ${phases.length} phase(s), ${count} task(s) into the private checklist.`, "info");
				return;
			}
			if (verb === "private") {
				const action = target?.toLowerCase() ?? "view";
				const text = target === undefined ? "" : rest.slice(target.length).trim();
				const phases = privatePhases();
				if (action === "view") { mode.showStatus(phases.length ? phasesToMarkdown(phases).trimEnd() : "Private Todo is empty. Use /todo private append or /todo import."); return; }
				if (action === "export" || action === "copy") {
					if (!phases.length) throw new Error("Private Todo is empty.");
					const markdown = phasesToMarkdown(phases);
					if (action === "copy") { await copyToClipboard(markdown); ctx.ui.notify("Copied the private checklist.", "info"); }
					else {
						const path = resolveTodoMarkdownPath(text, manager.getCwd());
						await writeFile(path, markdown, "utf8");
						ctx.ui.notify(`Wrote private checklist to ${path}`, "info");
					}
					return;
				}
				if (action !== "append" && action !== "start" && action !== "done" && action !== "drop" && action !== "rm") throw new Error(HELP);
				if (!text) throw new Error("Supply the private checklist item's exact text.");
				const task = text.replace(/^(["'`])([\s\S]+)\1$/u, "$2");
				const next = updatePrivateTodo(phases, action === "append" ? { op: action, items: [task] } : { op: action, task });
				await record(undefined, checkout, unchanged, next);
				ctx.ui.notify(action === "start" ? `Started: ${task}` : action === "done" ? `Marked completed: ${task}` : "Private checklist updated.", "info");
				return;
			}
			if (!project || todoCheckout(project.root) !== checkout || !await inProject(project, ctx).catch(() => false)) {
				outside.set(true);
				throw new Error(todoBindingError(project));
			}
			outside.set(false);
			requireCurrent();
			const branch = selectedBranch();
			const root = layout().root;
			if (verb === "show" && typeof target === "string" && TODO_FOCI.includes(target as TodoFocus)) {
				const focus = target as TodoFocus;
				if (rest !== target) throw new Error(HELP);
				if (focus !== (branch.focus ?? "whole")) await record({ ...branch, focus }, checkout, unchanged);
				ctx.ui.notify(`Todo · ${todoFocusLabel(focus)}`, "info");
				return;
			}
			if (!input || verb === "history" || verb === "show" || verb === "detail") {
				if (options.open) options.open(id, verb === "history");
				else {
					const markdown = await readTodoMarkdown(project, branch, managerId, options.signal, ctx.agent.id);
					requireCurrent();
					mode.showStatus(markdown.trimEnd() || "Todo list is empty.");
				}
				return;
			}
			if (verb === "focus") {
				const auto = target === "auto";
				if (!auto) {
					if (!id || !SHARED_TASK_ID.test(id)) throw new Error("Usage: /todo focus <shared task ID|auto>");
					const snapshot = await projectTodos(project, options.signal);
					requireCurrent();
					if (!snapshot?.tasks.some(task => task.id === id)) throw new Error("The selected Todo plan does not exist in this project.");
				}
				await record(withTodoRoot(branch, auto ? undefined : id, root), checkout, unchanged);
				notify(`已选择科研计划 ${id}`, `Selected plan ${id}`);
				return;
			}
			if (verb === "bind" || verb === "unbind") {
				if (!id || !SHARED_TASK_ID.test(id) || (verb === "bind" && !options.shared()?.nodes.has(id))) throw new Error("Select an existing shared task ID.");
				const selected = root ?? (verb === "bind" ? id : undefined);
				if (!selected) throw new Error("This branch has no current research plan.");
				const scoped = root ? branch : withTodoRoot(branch, selected);
				const placements = scoped.placements.filter(row => row.task !== id || placementRoot(scoped, row, selected) !== selected);
				const planUnchanged = () => unchanged() && layout().root === root;
				if (verb === "unbind") {
					if (placements.length !== scoped.placements.length) await record({ ...scoped, placements }, checkout, planUnchanged);
					return;
				}
				const phases = privatePhases();
				const phaseIndex = phaseText === undefined ? undefined : Number(phaseText) - 1;
				const phase = phaseIndex === undefined ? undefined : phases[phaseIndex];
				const itemIndex = itemText === undefined ? undefined : Number(itemText) - 1;
				if (phaseText !== undefined && (!phase || phases.filter(row => row.name === phase.name).length !== 1) ||
					itemText !== undefined && (!phase || itemIndex === undefined || !phase.tasks[itemIndex])) {
					throw new Error("Usage: /todo bind <shared task ID> [phase number] [item number], starting at 1");
				}
				placements.push({ task: id, phase: phase?.name, ...(scoped.root === selected ? {} : { plan: selected }) });
				const next = phase && itemIndex !== undefined ? phases.map((row, index) => index === phaseIndex
					? { ...row, tasks: row.tasks.filter((_, j) => j !== itemIndex) } : row) : undefined;
				await record({ ...scoped, placements }, checkout, planUnchanged, next);
				notify(`已绑定共享任务 ${id}`, `Bound shared task ${id}`);
				return;
			}
			if (verb === "export" || verb === "copy") {
				const text = await readTodoMarkdown(project, withTodoRoot(branch, root, root), managerId, options.signal, ctx.agent.id);
				requireCurrent();
				if (!text) throw new Error("No shared tasks in the current plan. Use /todo private export for the private checklist.");
				if (verb === "copy") {
					await copyToClipboard(text);
					notify("已复制当前 Todo。", "Copied the current Todo as Markdown.");
				} else {
					const path = resolveTodoMarkdownPath(rest, manager.getCwd());
					await writeFile(path, text, "utf8");
					notify(`已导出 Todo 到 ${path}`, `Wrote todos to ${path}`);
				}
				return;
			}
			let operation: NativeTodoArgs;
			if (verb === "init" || verb === "append") {
				if (!rest) throw new Error(`Usage: /todo ${verb} ["phase"] <work>.`);
				const quoted = /^"([^"\r\n]+)"(?:\s+([\s\S]+))?$/u.exec(rest);
				const phase = quoted?.[2] ? quoted[1] : undefined;
				const work = (quoted?.[2] ?? quoted?.[1] ?? rest).replace(/^"([\s\S]+)"$/u, "$1");
				operation = { op: verb, phase, items: [work] };
			} else if (verb === "publish") {
				if (rest && (rest !== target || !id || !SHARED_TASK_ID.test(id))) throw new Error("Usage: /todo publish [@plan]");
				operation = { op: "publish", plan: target };
			} else if (verb === "order") {
				const position = phaseText === "auto" ? null : Number(phaseText);
				if (!id || !SHARED_TASK_ID.test(id) || itemText !== undefined || !phaseText ||
					(position !== null && (!/^[1-9][0-9]*$/u.test(phaseText) || !Number.isSafeInteger(position)))) {
					throw new Error("Usage: /todo order <@task> <positive integer rank|auto>");
				}
				operation = { op: "order", task: target, position };
			} else if (verb && Object.hasOwn(TARGET_COMMANDS, verb)) {
				const op = TARGET_COMMANDS[verb as keyof typeof TARGET_COMMANDS];
				const text = target === undefined ? undefined : rest.slice(target.length).trim() || undefined;
				if (!id || !SHARED_TASK_ID.test(id) || text && op !== "done" && op !== "drop" && op !== "assign") {
					throw new Error("Select one @task ID. Use /todo private for private checklist items.");
				}
				operation = { op, task: target, result: op === "done" ? text : undefined, reason: op === "drop" ? text : undefined,
					to: op === "assign" ? (text === "clear" ? null : text) : undefined };
			} else throw new Error(HELP);
			const scope = { branch: withTodoRoot(branch, root, root), unchanged: () => unchanged() && (operation.op !== "append" || !root || layout().root === root) };
			const { mutation, createdDefault } = await runSharedTodo(project, ctx,
				{ session: managerId, root: managerId, native: ctx.agent.id, depth: 0, role: "main" }, scope, `native-${randomUUID()}`, operation, options.signal, true);
			if ((operation.op === "init" || operation.op === "publish" && operation.plan === undefined || createdDefault) && mutation.plan && unchanged() && mutation.plan !== branch.root) {
				await record(withTodoRoot(branch, mutation.plan), checkout, unchanged);
			}
			ctx.ui.notify(todoMutationText(mutation), "info");
			options.changed?.();
		} catch (error) {
			ctx.ui.notify(error instanceof Error ? error.message : "Todo operation failed.", "warning");
		}
	};
	const port = { run, dispose() {
		if (ports.get(mode) !== port) return;
		ports.delete(mode);
		slot.set(() => original);
		options.detached?.();
	} };
	ports.set(mode, port);
	refresh();
	return {
		refresh,
		plan: layout,
		cycleFocus() {
			refresh();
			const next = TODO_FOCI[(TODO_FOCI.indexOf(selectedBranch().focus ?? "whole") + 1) % TODO_FOCI.length];
			return run(`show ${next}`);
		},
		dispose: port.dispose,
	};
}

