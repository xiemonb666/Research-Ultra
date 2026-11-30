import type { ExtensionContext } from "@oh-my-pi/pi-coding-agent";
import { InteractiveMode } from "@oh-my-pi/pi-coding-agent/modes/interactive-mode";
import { USER_TODO_EDIT_CUSTOM_TYPE, resolveTodoMarkdownPath } from "@oh-my-pi/pi-coding-agent/tools/todo";
import { formatPhaseDisplayName, type TodoPhase } from "@oh-my-pi/pi-coding-agent/tools/details/todo";
import { copyToClipboard } from "@oh-my-pi/pi-coding-agent/utils/clipboard";
import { computed, signal, UiNode } from "@oh-my-pi/pi-tui";
import { truncate, visibleWidth, wrap } from "@oh-my-pi/pi-tui/text/width";
import { randomUUID } from "node:crypto";
import { writeFile } from "node:fs/promises";
import { language } from "./control_center_i18n";
import { textNode } from "./control_center_view";
import { EMPTY_PLAN, explicitTodoTarget, parseBranchPlan, placementRoot, planHud, PLAN_ENTRY, SHARED_TASK_ID, unifiedPlan,
	withTodoRoot, type BranchPlan } from "./shared_todo_plan";
import type { TodoView } from "./control_center_todo";
import { inProject, projectDriver } from "./research_project_client";
import { journalTodoPlan, readTodoMarkdown, runSharedTodo, todoCheckout, todoMutationText, type NativeTodoArgs } from "./shared_todo_native";

// OMP 19.2 exposes its slot and native controller through the bundled module.
// The public todo backend is outbound and fires on replay. It must not write this ledger.
const modes = new WeakMap<object, InteractiveMode>();
const commands = new WeakMap<InteractiveMode, (args: string) => Promise<boolean>>();
let installed = false;
const TARGET_COMMANDS: Partial<Record<string, NativeTodoArgs["op"]>> = {
	start: "start", claim: "start", done: "done", finish: "done", drop: "drop", release: "release", rm: "rm",
};
const textLayout = { measure: visibleWidth, truncate, wrap };
export function installTodoDockPort() {
	if (installed) return;
	installed = true;
	const { initHooksAndCustomTools, handleTodoCommand } = InteractiveMode.prototype;
	InteractiveMode.prototype.initHooksAndCustomTools = function (this: InteractiveMode) {
		modes.set(this.sessionManager, this);
		return initHooksAndCustomTools.call(this);
	};
	InteractiveMode.prototype.handleTodoCommand = async function (this: InteractiveMode, args: string) {
		if (await commands.get(this)?.(args)) return;
		const input = args.trim(), verb = input.split(/\s+/, 1)[0]!.toLowerCase();
		if (Object.hasOwn(TARGET_COMMANDS, verb) && explicitTodoTarget(input.slice(verb.length))) {
			this.showError(language() === "zh-CN" ? "此会话无法访问共享 Todo。" : "Shared Todo is unavailable in this session.");
			return;
		}
		return handleTodoCommand.call(this, args);
	};
}

interface Options {
	shared: () => TodoView | undefined;
	checkout: () => string;
	detailed: () => boolean;
	open: (task?: string, history?: boolean) => void;
	signal: AbortSignal;
}

export function connectTodoDock(ctx: ExtensionContext, options: Options) {
	const mode = modes.get(ctx.sessionManager);
	if (!mode) return;
	const manager = mode.sessionManager;
	const model = mode.hud.todo;
	const managerId = manager.getSessionId();
	const branch = signal(EMPTY_PLAN);
	let leaf: string | null | undefined;
	let lastCheckout: string | undefined;
	function refresh() {
		const next = manager.getLeafId(), checkout = options.checkout();
		if (leaf === next && lastCheckout === checkout) return;
		const prior = lastCheckout === checkout ? { leaf, plan: branch() } : undefined;
		leaf = next;
		lastCheckout = checkout;
		branch.set(journalTodoPlan(manager.getBranchView(), checkout, prior));
	}
	const selectedBranch = computed(() => {
		const saved = branch();
		return saved.checkout === options.checkout() ? saved : EMPTY_PLAN;
	});
	const shared = computed(() => {
		const view = options.shared(), plan = selectedBranch();
		return Boolean(view?.shared || plan.root || plan.placements.length);
	});
	const layout = computed(() => unifiedPlan(model.phases(), options.shared(), managerId, selectedBranch()));
	const priorWindow = model.window;
	const restoreWindow = () => { Object.assign(model, { window: priorWindow }); };
	Object.assign(model, { window: () => shared() ? undefined : priorWindow() });
	const slot = mode.shell.dock.slot(mode.shell.native() ? "status" : "todo");
	const original = slot.view();
	const pane = new UiNode("col", { children: () => {
		if (!shared()) return [];
		const { columns, rows } = mode.shell.size();
		return planHud(layout(), Math.max(1, columns - 2), rows, model.expanded(), options.detailed(), textLayout, formatPhaseDisplayName)
			.map(row => textNode(` ${row.text}`, row.tone));
	} });
	slot.set(() => () => mode.shell.native() ? [original, pane] : shared() ? pane : original);

	async function record(plan: BranchPlan, checkout: string, unchanged: () => boolean, phases?: TodoPhase[]) {
		try {
			if (manager.getSessionFile() && !manager.isSessionOnDisk()) await manager.ensureOnDisk();
			if (!unchanged()) {
				notify("会话分支已变化，请重新选择。", "The session branch changed. Select the task again.", "warning");
				return false;
			}
			const saved = { ...plan, checkout };
			if (!parseBranchPlan(saved)) throw new Error("Invalid branch plan");
			if (phases) {
				// One journal entry holds the removal and the exact binding.
				manager.appendCustomEntry(USER_TODO_EDIT_CUSTOM_TYPE, { phases, researchPlan: saved });
				mode.session.setTodoPhases(phases);
				mode.setTodos(phases);
			} else manager.appendCustomEntry(PLAN_ENTRY, saved);
			branch.set(saved);
			leaf = manager.getLeafId();
			lastCheckout = checkout;
			await manager.flush();
			return true;
		} catch {
			notify("计划写入会话日志失败。", "The plan could not be saved to the session journal.", "warning");
			return false;
		}
	}
	const mainView = () => mode.viewSession.sessionManager.getSessionId() === managerId;
	const notify = (zh: string, en: string, type: "info" | "warning" = "info") => ctx.ui.notify(language() === "zh-CN" ? zh : en, type);
	commands.set(mode, async args => {
		if (manager.getSessionId() !== managerId || !mainView()) return false;
		refresh();
		const input = args.trim();
		const [command, target, phaseText, itemText] = input.split(/\s+/, 4);
		const verb = command?.toLowerCase();
		const id = target?.replace(/^@/u, "");
		const rest = input.slice(verb?.length ?? 0).trim();
		const checkout = options.checkout(), leafId = manager.getLeafId(), branch = selectedBranch();
		const unchanged = () => !options.signal.aborted && manager.getSessionId() === managerId && manager.getLeafId() === leafId &&
			options.checkout() === checkout && mainView();
		if (!input || verb === "history" || verb === "show" || verb === "detail") {
			if (!shared() && !input) return false;
			options.open(id, verb === "history");
			return true;
		}
		if (verb === "focus") {
			const auto = target === "auto";
			if (!auto && (!id || !SHARED_TASK_ID.test(id) || !options.shared()?.nodes.has(id))) {
				notify("用法 /todo focus <共享任务 ID|auto>", "Usage: /todo focus <shared task ID|auto>", "warning");
				return true;
			}
			if (await record(withTodoRoot(branch, auto ? undefined : id, layout().root), checkout, unchanged)) notify(`已选择科研计划 ${id}`, `Selected plan ${id}`);
			return true;
		}
		if (verb === "bind" || verb === "unbind") {
			if (!id || !SHARED_TASK_ID.test(id) || (verb === "bind" && !options.shared()?.nodes.has(id))) {
				notify("请指定真实共享任务 ID。", "Select an existing shared task ID.", "warning");
				return true;
			}
			const current = layout().root;
			const root = current ?? (verb === "bind" ? id : undefined);
			if (!root) { notify("当前分支没有科研计划。", "This branch has no current research plan.", "warning"); return true; }
			const scoped = current ? branch : withTodoRoot(branch, root);
			const placements = scoped.placements.filter(row => row.task !== id || placementRoot(scoped, row, root) !== root);
			const planUnchanged = () => unchanged() && layout().root === current;
			if (verb === "unbind") {
				if (placements.length !== scoped.placements.length) await record({ ...scoped, placements }, checkout, planUnchanged);
				return true;
			}
			const phases = model.phases();
			const phaseIndex = phaseText === undefined ? undefined : Number(phaseText) - 1;
			const phase = phaseIndex === undefined ? undefined : phases[phaseIndex];
			const itemIndex = itemText === undefined ? undefined : Number(itemText) - 1;
			if (phaseText !== undefined && (!phase || phases.filter(row => row.name === phase.name).length !== 1) ||
				itemText !== undefined && (!phase || itemIndex === undefined || !phase.tasks[itemIndex])) {
				notify("用法 /todo bind <共享任务 ID> [阶段序号] [项目序号]（从 1 开始）", "Usage: /todo bind <shared task ID> [phase number] [item number], starting at 1", "warning");
				return true;
			}
			placements.push({ task: id, phase: phase?.name, ...(scoped.root === root ? {} : { plan: root }) });
			const next = phase && itemIndex !== undefined ? phases.map((row, index) => index === phaseIndex
				? { ...row, tasks: row.tasks.filter((_, j) => j !== itemIndex) } : row) : undefined;
			if (await record({ ...scoped, placements }, checkout, planUnchanged, next)) notify(`已绑定共享任务 ${id}`, `Bound shared task ${id}`);
			return true;
		}
		const project = projectDriver();
		try {
			if (verb === "export" || verb === "copy") {
				if (!shared()) return false;
				const reader = project ?? projectDriver(true);
				if (!reader || todoCheckout(reader.root) !== checkout) throw new Error("Shared Todo is unavailable in this checkout.");
				const root = layout().root;
				const text = await readTodoMarkdown(reader, ctx, withTodoRoot(branch, root, root), managerId, options.signal);
				if (!unchanged()) throw new Error("The session branch changed. Read the current Todo first.");
				if (!text) {
					notify("当前计划没有可导出的任务。", "No tasks in the current plan.", "warning");
					return true;
				}
				if (verb === "copy") {
					await copyToClipboard(text);
					notify("已复制当前 Todo。", "Copied the current Todo as Markdown.");
				} else {
					const target = resolveTodoMarkdownPath(rest, manager.getCwd());
					await writeFile(target, text, "utf8");
					notify(`已导出 Todo 到 ${target}`, `Wrote todos to ${target}`);
				}
				return true;
			}
			let operation: NativeTodoArgs | undefined;
			let explicit = false;
			let projected = false;
			if (verb === "append") {
				if (!project && !branch.root) return false;
				const tokens = rest.match(/"(?:\\.|[^"\\])*"|(?:\\.|[^"\s\\])+/gu)?.map(token => token.replace(/^"|"$/g, "").replace(/\\(.)/g, "$1")) ?? [];
				if (tokens.length === 0) throw new Error("Usage: /todo append [phase] <task>.");
				const phase = tokens.length > 1 ? tokens.shift() : undefined;
				operation = { op: "append", phase, items: [tokens.join(" ")] };
			} else if (verb && Object.hasOwn(TARGET_COMMANDS, verb)) {
				const match = /^(?:"([^"]+)"|'([^']+)'|`([^`]+)`|(\S+))(?:\s+([\s\S]*))?$/u.exec(rest);
				const selector = match?.[1] ?? match?.[2] ?? match?.[3] ?? match?.[4];
				explicit = explicitTodoTarget(rest);
				projected = Boolean(selector && options.shared()?.nodes.has(selector));
				if (!selector || !explicit && !SHARED_TASK_ID.test(selector)) {
					if (!explicit) return false;
					throw new Error("Use one @shared-task-id per operation.");
				}
				const op = TARGET_COMMANDS[verb]!;
				const text = match?.[5]?.trim();
				if (text && op !== "done" && op !== "drop") {
					if (!explicit) return false;
					throw new Error("Use one @shared-task-id per operation.");
				}
				if (!explicit && text && !projected) return false;
				if (!explicit && text && model.phases().some(phase => phase.tasks.some(item => item.content === rest))) {
					throw new Error(`This also names a local checklist item. Use @${selector} to select the shared task.`);
				}
				operation = { op, task: selector, result: op === "done" ? text : undefined, reason: op === "drop" ? text : undefined };
			}
			if (!operation) return false;
			const root = layout().root;
			if (!project || todoCheckout(project.root) !== checkout || !await inProject(project, ctx)) {
				if (!explicit && !projected && (operation.op !== "append" || !branch.root)) {
					if (!unchanged()) throw new Error("The session branch changed. Read the current Todo first.");
					return false;
				}
				throw new Error("Shared Todo is unavailable in this checkout.");
			}
			const scope = { branch: withTodoRoot(branch, root, root), unchanged: () => unchanged() && (operation.op !== "append" || !root || layout().root === root) };
			const result = await runSharedTodo(project, ctx, { session: managerId, root: managerId, native: ctx.agent.id, depth: 0, role: "main" },
				scope, `native-${randomUUID()}`, operation, options.signal, true);
			if (!result) {
				if (!explicit && !projected) return false;
				throw new Error("Shared task unavailable. Read the current Todo first.");
			}
			if (result.createdDefault && result.mutation.plan && unchanged()) {
				await record(withTodoRoot(branch, result.mutation.plan), checkout,
					() => unchanged() && (!layout().root || layout().root === result.mutation.plan));
			}
			ctx.ui.notify(todoMutationText(result.mutation), "info");
			return true;
		} catch (error) {
			ctx.ui.notify(error instanceof Error ? error.message : "Todo operation failed.", "warning");
			return true;
		}
	});
	refresh();
	return {
		refresh,
		plan: layout,
		dispose() { commands.delete(mode); restoreWindow(); slot.set(() => original); },
	};
}
