import { lstat, open, realpath, rename, unlink } from "node:fs/promises";
import { dirname } from "node:path";
import { randomUUID } from "node:crypto";
import { centerWords, eventWords, terms } from "./control_center_words";
import { metricWords } from "./control_center_words_metrics";
import { viewWords } from "./control_center_words_view";
import { todoWords } from "./control_center_words_todo";

export type Language = "zh-CN" | "en";
let locale: Language = "zh-CN";
const catalog: Record<string, string> = { ...eventWords, ...centerWords, ...metricWords, ...viewWords, ...todoWords };
const placeholders = /\{(\d+)\}/g;
const keys = new WeakMap<TemplateStringsArray, string>();
const escape = (value: string) => value.replace(/[.*+?^${}()|[\]\\]/g, "\\$&");
const patterns = Object.entries(eventWords).filter(([key]) => key.includes("{0}")).map(([key, chinese]) => ({
	prefix: key.split("{", 1)[0]!, chinese, regex: new RegExp(`^${key.split(placeholders).map((part, index) => index % 2 ? "(.*?)" : escape(part)).join("")}$`, "u"),
}));

export const language = () => locale;
export function setLanguage(value: Language) { locale = value; }
export function term(id: string): string {
	return locale === "zh-CN" ? (Object.hasOwn(terms, id) ? terms[id]! : tr(id)) : id;
}
export function tr(source: string | TemplateStringsArray, ...slots: unknown[]): string {
	if (typeof source === "string") return locale === "zh-CN" && Object.hasOwn(catalog, source) ? catalog[source]! : source;
	let key = keys.get(source);
	if (key === undefined) {
		key = source.map((part, index) => index ? `{${index - 1}}${part}` : part).join("");
		keys.set(source, key);
	}
	return (locale === "zh-CN" && Object.hasOwn(catalog, key) ? catalog[key]! : key).replace(placeholders, (_, n) => String(slots[Number(n)]));
}

/** Only for generated event labels and metadata. The renderer keeps authored text on a separate path. */
export function eventText(value: string): string {
	if (locale === "en") return value;
	if (Object.hasOwn(eventWords, value)) return eventWords[value]!;
	if (Object.hasOwn(catalog, value)) return catalog[value]!;
	for (const item of patterns) {
		// Template wording is fixed. Captured IDs, paths and authored values are kept verbatim.
		if (value.length > 1200 || !value.startsWith(item.prefix)) continue;
		const match = item.regex.exec(value);
		if (match) return item.chinese.replace(placeholders, (_, n) => match[Number(n) + 1] ?? "");
	}
	return term(value);
}

async function preferenceFile(path: string, limit: number) {
	try {
		const stat = await lstat(path);
		if (!stat.isFile() || stat.size > limit || await realpath(path) !== path) throw new Error("invalid UI preference");
		return stat.size;
	} catch (error) {
		if ((error as NodeJS.ErrnoException).code === "ENOENT") return undefined;
		throw error;
	}
}

export async function readUiPreference(path: string, limit = 128): Promise<Record<string, unknown> | undefined> {
	try {
		const size = await preferenceFile(path, limit);
		if (size === undefined) return undefined;
		const input = await open(path, "r");
		try {
			const buffer = Buffer.alloc(size + 1);
			const { bytesRead } = await input.read(buffer, 0, buffer.length, 0);
			if (bytesRead !== size) return undefined;
			const value: unknown = JSON.parse(buffer.toString("utf8", 0, bytesRead));
			return value !== null && typeof value === "object" && !Array.isArray(value) ? value as Record<string, unknown> : undefined;
		} finally { await input.close(); }
	} catch { return undefined; }
}

export async function readLanguage(path: string): Promise<Language> {
	return (await readUiPreference(path))?.locale === "en" ? "en" : "zh-CN";
}

export function saveLanguage(path: string, value: Language) {
	return saveUiPreference(path, { locale: value });
}

export async function saveUiPreference(path: string, value: Record<string, unknown>, limit = 128) {
	if (await realpath(dirname(path)) !== dirname(path)) throw new Error("redirected preference directory");
	await preferenceFile(path, limit);
	const body = JSON.stringify(value) + "\n";
	if (Buffer.byteLength(body) > limit) throw new Error("oversized UI preference");
	const temporary = `${path}.${randomUUID()}.tmp`;
	const output = await open(temporary, "wx", 0o600);
	try {
		try { await output.writeFile(body, "utf8"); }
		finally { await output.close(); }
		await rename(temporary, path);
	} catch (error) {
		await unlink(temporary).catch(() => {});
		throw error;
	}
}
