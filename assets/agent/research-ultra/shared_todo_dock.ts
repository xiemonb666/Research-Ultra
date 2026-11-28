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
import { EMPTY_PLAN, parseBranchPlan, planHud, PLAN_ENTRY, SHARED_TASK_ID, unifiedPlan, type BranchPlan } from "./shared_todo_plan";
import type { TodoView } from "./control_center_todo";
import { inProject, projectDriver } from "./research_project_client";
import { readTodoMarkdown, runSharedTodo, todoCheckout, todoMutationText, type NativeTodoArgs } from "./shared_todo_native";

// OMP 19.2 exposes its slot and native controller through the bundled module.
// The public todo backend is outbound and fires on replay. It must not write this ledger.
const modes = new WeakMap<object, InteractiveMode>();
const commands = new WeakMap<InteractiveMode, (args: string) => Promise<boolean>>();
let installed = false;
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
	const manager = ctx.sessionManager;
	const mode = modes.get(manager);
	if (!mode) return;
	const model = mode.hud.todo;
	const managerId = manager.getSessionId();
	const branch = signal(EMPTY_PLAN);
	let leaf: string | null | undefined;
	function refresh() {
		const next = manager.getLeafId();
		if (leaf === next) return;
		const priorLeaf = leaf;
		leaf = next;
		for (let cursor = next; cursor;) {
			if (cursor === priorLeaf) return;
			const entry = manager.getEntry(cursor);
			if (!entry || entry.type === "reset_boundary") break;
			if (entry.type === "custom") {
				const data = entry.customType === PLAN_ENTRY ? entry.data : entry.customType === USER_TODO_EDIT_CUSTOM_TYPE
					? (entry.data as { researchPlan?: unknown } | undefined)?.researchPlan : undefined;
				const placement = parseBranchPlan(data);
				if (placement) { branch.set(placement); return; }
			}
			cursor = entry.parentId;
		}
		branch.set(EMPTY_PLAN);
	}
	const selectedBranch = computed(() => {
		const saved = branch();
		return saved.checkout === options.checkout() ? saved : EMPTY_PLAN;
	});
	const shared = computed(() => {
		const view = options.shared(), plan = selectedBranch();
		return Boolean(view?.nodes.size || plan.root || plan.placements.length);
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

	async function record(plan: BranchPlan, phases?: TodoPhase[]) {
		const leafId = manager.getLeafId();
		const checkout = options.checkout();
		try {
			if (manager.getSessionFile() && !manager.isSessionOnDisk()) await manager.ensureOnDisk();
			if (manager.getSessionId() !== managerId || manager.getLeafId() !== leafId || checkout !== options.checkout()) {
				notify("会话分支已变化，请重新选择。", "The session branch changed. Select the task again.", "warning");
				return false;
			}
			const saved = { ...plan, checkout };
			if (phases) {
				// One journal entry holds the removal and the exact binding.
				manager.appendCustomEntry(USER_TODO_EDIT_CUSTOM_TYPE, { phases, researchPlan: saved });
				mode.session.setTodoPhases(phases);
				mode.setTodos(phases);
			} else manager.appendCustomEntry(PLAN_ENTRY, saved);
			branch.set(saved);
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
		const [verb, id, phaseText, itemText] = input.split(/\s+/, 4);
		const rest = input.slice(verb?.length ?? 0).trim();
		if (!input || verb === "history" || verb === "show" || verb === "detail") {
			if (!shared() && !input) return false;
			options.open(id, verb === "history");
			return true;
		}
		if (verb === "focus") {
			if (id !== "auto" && (!id || !SHARED_TASK_ID.test(id) || !options.shared()?.nodes.has(id))) {
				notify("用法 /todo focus <共享任务 ID|auto>", "Usage: /todo focus <shared task ID|auto>", "warning");
				return true;
			}
			if (await record({ ...selectedBranch(), root: id === "auto" ? undefined : id })) notify(`已选择科研计划 ${id}`, `Selected plan ${id}`);
			return true;
		}
		if (verb === "bind" || verb === "unbind") {
			if (!id || !SHARED_TASK_ID.test(id) || (verb === "bind" && !options.shared()?.nodes.has(id))) {
				notify("请指定真实共享任务 ID。", "Select an existing shared task ID.", "warning");
				return true;
			}
			const placements = selectedBranch().placements.filter(row => row.task !== id);
			if (verb === "unbind") { await record({ ...selectedBranch(), placements }); return true; }
			const phases = model.phases();
			const phaseIndex = phaseText === undefined ? undefined : Number(phaseText) - 1;
			const phase = phaseIndex === undefined ? undefined : phases[phaseIndex];
			const itemIndex = itemText === undefined ? undefined : Number(itemText) - 1;
			if (phaseText !== undefined && (!phase || phases.filter(row => row.name === phase.name).length !== 1) ||
				itemText !== undefined && (!phase || itemIndex === undefined || !phase.tasks[itemIndex])) {
				notify("用法 /todo bind <共享任务 ID> [阶段序号] [项目序号]（从 1 开始）", "Usage: /todo bind <shared task ID> [phase number] [item number], starting at 1", "warning");
				return true;
			}
			placements.push({ task: id, phase: phase?.name });
			const next = phase && itemIndex !== undefined ? phases.map((row, index) => index === phaseIndex
				? { ...row, tasks: row.tasks.filter((_, j) => j !== itemIndex) } : row) : undefined;
			if (await record({ ...selectedBranch(), placements }, next)) notify(`已绑定共享任务 ${id}`, `Bound shared task ${id}`);
			return true;
		}
		const project = projectDriver();
		try {
			if (verb === "export" || verb === "copy") {
				const reader = project ?? projectDriver(true);
				if (!reader || todoCheckout(reader.root) !== options.checkout()) return false;
				const text = await readTodoMarkdown(reader, ctx, selectedBranch(), managerId, options.signal);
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
			if (!project || !await inProject(project, ctx) || todoCheckout(project.root) !== options.checkout()) return false;
			let operation: NativeTodoArgs | undefined;
			if (verb === "append") {
				const tokens = rest.match(/"(?:\\.|[^"\\])*"|(?:\\.|[^"\s\\])+/gu)?.map(token => token.replace(/^"|"$/g, "").replace(/\\(.)/g, "$1")) ?? [];
				if (tokens.length === 0) throw new Error("Usage: /todo append [phase] <task>.");
				const phase = tokens.length > 1 ? tokens.shift() : undefined;
				operation = { op: "append", phase, items: [tokens.join(" ")] };
			} else if (id && (id.startsWith("@") || options.shared()?.nodes.has(id))) {
				const text = rest.slice(id.length).trim();
				if (verb === "start" || verb === "claim") operation = { op: "start", task: id };
				else if (verb === "done" || verb === "finish") operation = { op: "done", task: id, result: text };
				else if (verb === "drop") operation = { op: "drop", task: id, reason: text };
				else if (verb === "release" || verb === "rm") operation = { op: verb, task: id };
			}
			if (operation) {
				const branch = selectedBranch();
				const leaf = manager.getLeafId();
				const result = await runSharedTodo(project, ctx, { session: managerId, root: managerId, native: ctx.agent.id, depth: 0, role: "main" },
					branch, `native-${randomUUID()}`, operation, options.signal, true);
				if (!result) return false;
				if (result.plan && branch.root !== result.plan && manager.getLeafId() === leaf) await record({ ...branch, root: result.plan });
				ctx.ui.notify(todoMutationText(result), "info");
				return true;
			}
		} catch (error) {
			ctx.ui.notify(error instanceof Error ? error.message : "Todo operation failed.", "warning");
			return true;
		}
		return false;
	});
	refresh();
	return {
		refresh,
		plan: layout,
		dispose() { commands.delete(mode); restoreWindow(); slot.set(() => original); },
	};
}
