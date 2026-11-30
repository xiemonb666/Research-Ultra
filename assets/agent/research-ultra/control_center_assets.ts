import type { ExtensionContext } from "@oh-my-pi/pi-coding-agent";
import { assetRequest, assetsDriver, type AssetsDriver } from "./research_assets_runtime";
import { inProject, projectDriver } from "./research_project_client";
import { language } from "./control_center_i18n";
import type { PanelBrowser, PanelItem } from "./control_center_panels";

export type AssetPage = "Principles" | "Knowledge";
interface Card { id: string; version: number; title: string; summary: string; scope?: string; level?: string; kind?: string; status?: string }
interface AssetIndex { records?: Card[]; items?: Card[]; principles?: Card[]; conflicts?: unknown[]; blocked?: boolean }
const LANES = { Principles: "rpg", Knowledge: "rkg" } as const;
const TAB_NAMES = { Principles: ["RPG · Research principles", "RPG · 科研原则"], Knowledge: ["RKG · Research knowledge graph", "RKG · 科研知识图谱"] } as const;

export function createAssetPanel(ctx: ExtensionContext, lifetime: AbortSignal) {
	const origin = { session: ctx.sessionManager.getSessionId(), root: ctx.sessionManager.getSessionId(), native: ctx.agent.id, role: "main", depth: 0 };
	const project = projectDriver(true);
	const driver = project && assetsDriver(project);
	const slots: Record<AssetPage, { at: number; pending: boolean; result?: AssetIndex; error?: string }> = {
		Principles: { at: 0, pending: false }, Knowledge: { at: 0, pending: false },
	};
	return {
		refresh(page: AssetPage, force: boolean, now: number) {
			const slot = slots[page];
			if (!driver || slot.pending || !force && now - slot.at < 2500 || lifetime.aborted) return;
			slot.at = now;
			slot.pending = true;
			void (async () => {
				try {
					if (!await inProject(driver.project, ctx) || ctx.agent.kind !== "main") throw new Error("Project identity unavailable.");
					slot.result = await assetRequest<AssetIndex>(driver, origin, LANES[page], page === "Principles" ? "effective" : "search",
						page === "Principles" ? {} : { limit: 20 }, undefined, lifetime);
					slot.error = undefined;
				} catch (error) {
					if (lifetime.aborted) return;
					slot.result = undefined;
					slot.error = error instanceof Error ? error.message : "Research assets unavailable.";
				} finally { slot.pending = false; }
			})();
		},
		browser(page: AssetPage): PanelBrowser {
			const zh = language() === "zh-CN";
			const slot = slots[page];
			const rows: PanelItem[] = [];
			for (const card of slot.result?.principles ?? slot.result?.records ?? slot.result?.items ?? []) {
				const locator = `${card.id}@${card.version}`;
				const state = [card.scope, card.level, card.kind, card.status].filter(Boolean).join(" · ");
				rows.push({ id: locator, label: card.title, subtitle: `${locator}${state ? ` · ${state}` : ""}`,
					detail: [{ title: card.title, rows: [{ text: locator }, { text: card.summary, raw: true }, { text: state }] }] });
			}
			const hint = zh ? "Enter 摘要 · / 筛选 · z 打开管理工作台" : "Enter summary · / filter · z open management workbench";
			return { sections: [{ title: TAB_NAMES[page][Number(zh)], rows: [
				{ text: hint },
				...(slot.result?.blocked ? [{ text: zh ? "有待解决的硬约束冲突" : "An unresolved HARD conflict holds governed decisions", tone: "warning" as const }] : []),
				...(slot.error ? [{ text: slot.error, tone: "warning" as const }] : []),
			] }], rows, hint: zh ? "当前项目视图" : "Current project view",
				empty: !driver ? (zh ? "此会话未加载科研资产工具" : "Research assets are unavailable in this session") :
					slot.result ? (zh ? "当前范围暂无条目" : "No records in the current scope") : (zh ? "等待读取账本" : "Reading the asset ledger"), stacked: true };
		},
	};
}

async function workbenchUrl(driver: AssetsDriver, lane: "rpg" | "rkg", session: string, signal: AbortSignal) {
	const child = Bun.spawn([...driver.args, "web", "--initial", lane, "--session", session], { cwd: driver.project.root,
		env: driver.env, stdin: "ignore", stdout: "pipe", stderr: "ignore", signal });
	const reader = child.stdout.getReader();
	const decoder = new TextDecoder();
	let line = "";
	const stop = setTimeout(() => child.kill(), 5000);
	try {
		while (line.length < 1024 && !line.includes("\n")) {
			const part = await reader.read();
			if (part.done) break;
			line += decoder.decode(part.value, { stream: true });
		}
		const value = JSON.parse(line.split("\n", 1)[0]!) as { url: string };
		if (!/^http:\/\/127\.0\.0\.1:\d{1,5}\/#token=[A-Za-z\d_-]{24,256}$/u.test(value.url)) throw new Error("Invalid workbench address.");
		return value.url;
	} catch (error) {
		child.kill();
		throw error;
	} finally { clearTimeout(stop); reader.releaseLock(); }
}

export async function openAssetWorkbench(ctx: ExtensionContext, page: AssetPage, signal: AbortSignal) {
	try {
		const project = projectDriver(true), driver = project && assetsDriver(project);
		if (!driver || !ctx.hasUI || ctx.agent.kind !== "main" || !await inProject(driver.project, ctx)) throw new Error("Open the workbench from its registered main session.");
		const url = await workbenchUrl(driver, LANES[page], ctx.sessionManager.getSessionId(), signal);
		if (signal.aborted) return;
		const argv = process.platform === "win32" ? ["rundll32.exe", "url.dll,FileProtocolHandler", url] : [process.platform === "darwin" ? "open" : "xdg-open", url];
		Bun.spawn(argv, { stdin: "ignore", stdout: "ignore", stderr: "ignore" }).unref();
	} catch (error) {
		if (!signal.aborted) ctx.ui.notify(error instanceof Error ? error.message : "Could not open the Research Ultra workbench.", "warning");
	}
}
