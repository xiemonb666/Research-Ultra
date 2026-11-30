import type { ExtensionContext } from "@oh-my-pi/pi-coding-agent";
import { assetRequest, assetsDriver, type AssetsDriver } from "./research_assets_runtime";
import { inProject, projectDriver } from "./research_project_client";
import { language } from "./control_center_i18n";
import type { PanelBrowser, PanelItem } from "./control_center_panels";

export type AssetPage = "Principles" | "Knowledge";
interface Card { id: string; version: number; title: string; summary: string; scope?: string; level?: string; kind?: string; status?: string }
interface AssetIndex {
	records?: Card[];
	principles?: Card[];
	blocked?: boolean;
	context?: { project: string; session: string };
	conflicts?: unknown[];
	project_label?: string;
	effective_count?: number;
	recheck_at?: number | null;
	pending_count?: number;
}
const LANES = { Principles: "rpg", Knowledge: "rkg" } as const;
const TAB_NAMES = { Principles: ["RPG · Research principles", "RPG · 科研原则"], Knowledge: ["RKG · Research knowledge graph", "RKG · 科研知识图谱"] } as const;

export function createAssetPanel(ctx: ExtensionContext, lifetime: AbortSignal) {
	const origin = { session: ctx.sessionManager.getSessionId(), root: ctx.sessionManager.getSessionId(), native: ctx.agent.id, role: "main", depth: 0 };
	const attached = () => !lifetime.aborted && ctx.sessionManager.getSessionId() === origin.session;
	const project = projectDriver(true);
	const driver = project && assetsDriver(project);
	const slots: Record<AssetPage, { at: number; pending: boolean; result?: AssetIndex; error?: string }> = {
		Principles: { at: 0, pending: false }, Knowledge: { at: 0, pending: false },
	};
	return {
		refresh(page: AssetPage, force: boolean, now: number) {
			const slot = slots[page];
			const expires = slot.result?.recheck_at;
			const recent = now - slot.at < 2500 && (expires == null || now < expires * 1000);
			if (!driver || slot.pending || !force && recent || !attached()) return;
			slot.at = now;
			slot.pending = true;
			void (async () => {
				try {
					if (!await inProject(driver.project, ctx) || !attached() || ctx.agent.kind !== "main") throw new Error("Project identity unavailable.");
					const result = await assetRequest<AssetIndex>(driver, origin, page === "Principles" ? "common" : "rkg",
						page === "Principles" ? "principle_status" : "search", page === "Principles" ? {} : { limit: 20 }, undefined, lifetime);
					if (!attached()) return;
					slot.result = result;
					slot.error = undefined;
				} catch (error) {
					if (!attached()) return;
					slot.result = undefined;
					slot.error = error instanceof Error ? error.message : "Research assets unavailable.";
				} finally { slot.pending = false; }
			})();
		},
		browser(page: AssetPage): PanelBrowser {
			const zh = language() === "zh-CN";
			const slot = slots[page];
			const rows: PanelItem[] = [];
			const cached = attached() ? slot.result : undefined;
			const result = cached?.recheck_at != null && Date.now() >= cached.recheck_at * 1000 ? undefined : cached;
			for (const card of result?.principles ?? result?.records ?? []) {
				const locator = `${card.id}@${card.version}`;
				const state = [card.scope, card.level, card.kind, card.status].filter(Boolean).join(" · ");
				rows.push({ id: locator, label: card.title, subtitle: `${locator}${state ? ` · ${state}` : ""}`,
					detail: [{ title: card.title, rows: [{ text: locator }, { text: card.summary, raw: true }, { text: state }] }] });
			}
			const hint = zh ? "Enter 摘要 · / 筛选 · z 打开管理工作台" : "Enter summary · / filter · z open management workbench";
			const scope = result?.context && (zh ? `项目 ${result.project_label ?? result.context.project} · 会话 ${result.context.session}` :
				`Project ${result.project_label ?? result.context.project} · Session ${result.context.session}`);
			const counts = page === "Principles" && (result?.effective_count !== undefined && result.pending_count !== undefined)
				? (zh ? `已生效 ${result.effective_count} · 授权查看的待审项 ${result.pending_count}`
					: `${result.effective_count} effective · ${result.pending_count} authorized pending`) : undefined;
			const empty = !driver || !attached() || slot.error ? (zh ? "当前无法验证科研资产" : "Research assets unavailable") :
				!result ? (zh ? "等待读取账本" : "Reading the asset ledger") : page === "Knowledge" ?
					(zh ? "当前范围暂无条目" : "No records in the current scope") : result.pending_count ?
						(zh ? "当前范围有待审提案，暂无生效原则" : "Pending proposals in this scope · no effective principles") :
						(zh ? "当前范围暂无生效原则或待审提案" : "No effective principles or authorized pending proposals in this scope");
			return { sections: [{ title: TAB_NAMES[page][Number(zh)], rows: [
				{ text: hint },
				...(scope ? [{ text: scope }] : []),
				...(counts ? [{ text: counts }] : []),
				...(result?.blocked ? [{ text: zh ? "有待解决的硬约束冲突" : "An unresolved HARD conflict holds governed decisions", tone: "warning" as const }] :
					result?.conflicts?.length ? [{ text: zh ? "当前范围有原则冲突" : "Policy conflicts in the current scope", tone: "warning" as const }] : []),
				...(slot.error ? [{ text: slot.error, tone: "warning" as const }] : []),
			] }], rows, hint: zh ? "当前项目视图" : "Current project view", empty, stacked: true };
		},
	};
}

async function workbenchUrl(driver: AssetsDriver, lane: "rpg" | "rkg", session: string, signal: AbortSignal) {
	const child = Bun.spawn([...driver.args, "web", "--initial", lane, "--session", session, "--language", language()], { cwd: driver.project.root,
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
