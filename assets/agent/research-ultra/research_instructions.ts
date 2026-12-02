import type { ExtensionAPI, ExtensionContext } from "@oh-my-pi/pi-coding-agent";

export type ProjectInstruction = <T extends { content: string }>(ctx: ExtensionContext, message: T, isCurrent?: () => boolean) => T;

interface ProjectedInstruction {
	session: string;
	cwd: string;
	model: string;
	leaf: string | null;
	text: string;
	isCurrent?: () => boolean;
}

const MAX_PENDING = 64;

function responsesModel(ctx: ExtensionContext) {
	const model = ctx.model;
	if (model?.provider === "pixel" && model.api === "openai-responses" &&
		(model.id === "gpt-6.2-sol" || model.id === "gpt-6.2-astra")) return model.id;
}

function onActiveBranch(manager: ExtensionContext["sessionManager"], leaf: string | null) {
	// Native request preparation can journal a date/cwd reminder after the context hooks.
	return leaf === null || manager.getLeafId() === leaf || manager.getBranch().some(entry => entry.id === leaf);
}

function record(value: unknown): Record<string, unknown> | undefined {
	return value !== null && typeof value === "object" && !Array.isArray(value) ? value as Record<string, unknown> : undefined;
}

export function installResearchInstructions(pi: ExtensionAPI, redact: (ctx: ExtensionContext, text: string) => string | undefined): ProjectInstruction {
	const pending = new WeakMap<ExtensionContext["sessionManager"], Map<string, ProjectedInstruction>>();
	const prefix = `Research Ultra request guidance ${crypto.randomUUID()}:`;
	let sequence = 0;
	const clear = (_event: unknown, ctx: ExtensionContext) => { pending.delete(ctx.sessionManager); };
	pi.on("session_switch", clear);
	pi.on("session_branch", clear);
	pi.on("session_tree", clear);
	pi.on("session_compact", clear);
	pi.on("session_clear", clear);
	pi.on("session_shutdown", clear);

	// GPT-6.2 applies instructions after input, beyond the implicit cache breakpoints.
	pi.on("before_provider_request", ({ payload }, ctx) => {
		const { sessionManager: manager } = ctx;
		const model = responsesModel(ctx);
		const projections = pending.get(manager);
		const body = record(payload);
		if (!body || !Array.isArray(body.input) || (body.instructions !== undefined && typeof body.instructions !== "string")) return;
		const removed = new Map<number, string | undefined>();
		for (let index = body.input.length - 1; index >= 0; index--) {
			const item = record(body.input[index]);
			if (item?.role !== "user" || !Array.isArray(item.content) || item.content.length !== 1) continue;
			const block = record(item.content[0]);
			if (block?.type !== "input_text" || typeof block.text !== "string" || !block.text.startsWith(prefix)) continue;
			const ticket = Number(block.text.slice(prefix.length));
			if (!Number.isSafeInteger(ticket) || ticket < 1 || ticket > sequence || block.text !== `${prefix}${ticket}`) continue;
			const projection = projections?.get(block.text);
			let text: string | undefined;
			if (projection && projection.session === manager.getSessionId() && projection.cwd === ctx.cwd &&
				projection.model === model && onActiveBranch(manager, projection.leaf)) {
				try {
					if (!projection.isCurrent || projection.isCurrent()) text = redact(ctx, projection.text);
				} catch { /* A failed authority or redaction check cannot release instruction text. */ }
			}
			if (text === undefined) projections?.delete(block.text);
			removed.set(index, text);
		}
		if (removed.size === 0) return;
		const sections = body.instructions ? [body.instructions] : [];
		const input = body.input.filter((_item, index) => {
			if (!removed.has(index)) return true;
			const text = removed.get(index);
			if (text) sections.push(text);
			return false;
		});
		return sections.length ? { ...body, input, instructions: sections.join("\n\n") } : { ...body, input };
	});

	return (ctx, message, isCurrent) => {
		const model = responsesModel(ctx);
		if (!model) return message;
		const manager = ctx.sessionManager;
		let projections = pending.get(manager);
		if (!projections) pending.set(manager, projections = new Map());
		if (projections.size >= MAX_PENDING) projections.delete(projections.keys().next().value!);
		const wire = `${prefix}${++sequence}`;
		// Even a retired or evicted ticket is removable. No instruction text enters input.
		projections.set(wire, { session: manager.getSessionId(), cwd: ctx.cwd, model, leaf: manager.getLeafId(),
			text: message.content.toWellFormed(), isCurrent });
		return { ...message, content: wire };
	};
}
