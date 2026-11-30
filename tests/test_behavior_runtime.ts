import { expect, test } from "bun:test";
import type { ExtensionAPI, ExtensionContext } from "@oh-my-pi/pi-coding-agent";
import { installBehavior } from "../assets/agent/research-ultra/research_behavior_runtime";
import type { ProjectActor, ProjectDriver } from "../assets/agent/research-ultra/research_project_client";

const project: ProjectDriver = { root: "/project", python: "/python", driver: "/repo/tasks.py" };
const main: ProjectActor = { session: "root", root: "root", native: "main", role: "main", depth: 0 };
const child: ProjectActor = { session: "child", root: "root", native: "Mechanisms", role: "research-collaborator", parent: "main", depth: 1 };
const basePrompt = ["system setup", "native tool command catalog", "project context"];
const rpg = { role: "custom", customType: "research-ultra:current-principles:v1", content: "RPG policy", display: false };
const user = { role: "user", content: "Design a discriminating experiment." };
const marker = "research-ultra:behavior:v1";

interface Message {
	role: string;
	customType?: string;
	content: string;
	details?: Record<string, unknown>;
}
function view(root: string, effective: Record<string, unknown> = {}, more: Record<string, unknown> = {}) {
	return { scope: { project: "checkout-id", session: root, question: null, focus: null },
		state: { setting: "auto", revision: 0, configuredRevision: effective.mode ? 1 : 0 }, cursor: "cursor-1", candidate: null,
		effective: { mode: null, source: "default", version: "mode-pin-1", rule: null, stage: null, recheckAt: null, ...effective }, ...more };
}
function fixture(initial: ProjectActor | undefined = main) {
	let current = initial, leaf = "leaf", cwd = project.root, clock = 2000, parentGeneration = 1;
	let stamp: string | undefined = "1", pending: Promise<void> | undefined;
	let head = 1, notifyCommit: (() => void) | undefined;
	let result = view("root");
	const started = Promise.withResolvers<void>();
	const observed = Promise.withResolvers<void>();
	const calls: { session: string; action: string; signal: AbortSignal }[] = [];
	const hooks = new Map<string, (event: unknown, ctx: ExtensionContext) => unknown>();
	const pi = { on: (name: string, hook: (event: unknown, ctx: ExtensionContext) => unknown) => hooks.set(name, hook) } as unknown as ExtensionAPI;
	const ctx = { get cwd() { return cwd; }, getSystemPrompt: () => basePrompt,
		sessionManager: { getCwd: () => cwd, getSessionId: () => current?.session ?? "anonymous",
			getSessionFile: () => `${current?.session}.jsonl`, getLeafId: () => leaf, getBranch: () => [{ id: "leaf" }, { id: leaf }] },
	} as unknown as ExtensionContext;
	installBehavior(pi, project, () => current && (current.depth === 0 ? { origin: current } : {
		origin: current, instance: "child-instance", generation: 1,
		parents: [{ native: "main", session: "root", instance: "parent-instance", generation: parentGeneration }],
	}), {
		inProject: async (_project, { cwd }) => cwd === project.root,
		stamp: () => stamp, now: () => clock,
		head: () => String(head),
		watch: (_project, changed) => {
			notifyCommit = changed;
			return { close: () => { notifyCommit = undefined; } };
		},
		request: async (_project, origin, action, data, signal) => {
			expect(data).toEqual(action === "behavior_startup" ? { parents: [{ native: "main", session: "root" }] } : { brief: true, context: true });
			calls.push({ action, session: origin.session, signal });
			started.resolve();
			if (action === "behavior_observe") observed.resolve();
			const snapshot = result;
			await pending;
			return snapshot;
		},
	});
	return {
		calls, hooks, ctx, started: started.promise, observed: observed.promise,
		context: async (messages: Message[] = [user, rpg]) => {
			const result = await hooks.get("context")!({ type: "context", messages }, ctx) as { messages: Message[] } | undefined;
			return result?.messages ?? messages;
		},
		emit: (name: string, event: object = {}) => hooks.get(name)?.({ type: name, ...event }, ctx),
		respond: (next: typeof result, nextStamp: string) => { result = next; stamp = nextStamp; },
		clock: (now: number) => { clock = now; },
		stamp: (value: string | undefined) => { stamp = value; },
		commit: (value: number) => { head = value; notifyCommit?.(); },
		leaf: (value: string) => { leaf = value; },
		cwd: (value: string) => { cwd = value; },
		actor: (value: ProjectActor | undefined) => { current = value; },
		parentGeneration: (value: number) => { parentGeneration = value; },
		hold: (read: Promise<void>) => { pending = read; },
	};
}

test("empty and cached behavior preserve native provider context and section order", async () => {
	const f = fixture();
	const baseline = [user, rpg];
	f.emit("session_start");
	expect(f.calls).toHaveLength(0);
	expect(await f.context(baseline)).toBe(baseline);
	expect(await f.context(baseline)).toBe(baseline);
	expect(f.calls).toHaveLength(1);
	f.respond(view("root", { mode: "rapid-validation", source: "goal", goal: { id: "learning", version: 7 } },
		{ state: { setting: "auto", revision: 0 } }), "2");
	expect(await f.context(baseline)).toBe(baseline);
	f.respond(view("root", { mode: "rapid-validation", source: "rpg", rule: { id: "validate", version: 4, scope: "project" },
		stage: { id: "stage-metrics", version: 2 }, goal: { id: "learning", version: 7 }, task: { id: "probe", version: 3 } },
		{ state: { setting: "auto", revision: 0 } }), "3");
	const [prepared, continuation] = await Promise.all([f.context(baseline), f.context(baseline)]);
	expect(f.calls).toHaveLength(3);
	expect(prepared).toEqual(continuation);
	expect(prepared.slice(0, 2)).toEqual(baseline);
	expect(prepared.at(-1)).toMatchObject({ customType: marker,
		details: { schema: 1, session: "root", cursor: "cursor-1", scope: { session: "root" }, mode: "rapid-validation",
			rule: { id: "validate", version: 4, scope: "project" }, stage: { id: "stage-metrics", version: 2 },
			goal: { id: "learning", version: 7 }, task: { id: "probe", version: 3 } } });
	expect(prepared.at(-1)?.content).toContain("task probe@3");
	expect(await f.context([...prepared, prepared.at(-1)!])).toEqual(prepared);
	expect(f.ctx.getSystemPrompt()).toBe(basePrompt);
	expect(f.hooks.has("before_agent_start")).toBe(false);
	expect(f.calls).toHaveLength(3);
});

test("committed mode changes, revoked authority and time boundaries remove stale policy", async () => {
	const f = fixture();
	f.respond(view("root", { mode: "mechanism-discovery", source: "discovery", question: { id: "counterexample", version: "hash-1" } }), "2");
	const first = await f.context();
	expect(first.at(-1)?.content).toContain("question counterexample@hash-1");
	f.respond(view("root", { mode: "scientific-confirmation", version: "mode-pin-2", source: "operator-override", recheckAt: 2.5 }), "3");
	const changed = await f.context(first);
	expect(changed.at(-1)?.content).toContain("Mode scientific-confirmation");
	expect(changed.filter(item => item.customType === marker)).toHaveLength(1);
	expect(f.calls).toHaveLength(2);
	f.clock(2500);
	expect(await f.context(changed)).toEqual([user, rpg]);
	expect(f.calls).toHaveLength(3);
	f.respond(view("root", { mode: "rapid-validation", source: "operator-override" }), "4");
	const recovered = await f.context();
	f.stamp(undefined);
	expect(await f.context(recovered)).toEqual([user, rpg]);
	expect(f.calls).toHaveLength(4);
	f.respond(view("root", { source: "paused" }, { state: { revision: 1, setting: "pause" } }), "5");
	expect(await f.context(recovered)).toEqual([user, rpg]);
	expect(f.calls).toHaveLength(5);
});

test("evidence-mode expiry drops the provider advice until a new committed recommendation", async () => {
	const f = fixture();
	f.respond(view("root", { mode: "radical-exploration", source: "evidence" }, {
		candidate: { id: "offer-1", type: "structural-alternative", state: "suggested", expires: 2.5,
			reason: "arbitrary source text never belongs in provider advice" },
	}), "2");
	const suggested = await f.context();
	expect(suggested.at(-1)?.content).toContain("Advisory structural-alternative (offer-1)");
	expect(suggested.at(-1)?.content).not.toContain("arbitrary source text");
	f.clock(2500);
	expect(await f.context(suggested)).toEqual([user, rpg]);
	expect(f.calls).toHaveLength(2);
});

test("a policy-only startup sends the resolved evidence mode through its expiry without the intervention", async () => {
	const f = fixture(child);
	const evidence = { mode: "scientific-confirmation", source: "evidence", version: "evidence-pin", recheckAt: 2.5 };
	f.respond(view("root", evidence, { policyOnly: true }), "2");
	await f.emit("session_start");
	const initial = await f.context();
	expect(initial.at(-1)).toMatchObject({ customType: marker, details: { mode: "scientific-confirmation", version: "evidence-pin" } });
	expect(initial.at(-1)?.content).not.toContain("Advisory");
	f.clock(2500);
	expect(await f.context(initial)).toEqual([user, rpg]);
	f.respond(view("root", { ...evidence, recheckAt: null }), "3");
	expect(await f.context()).toEqual([user, rpg]);
});

test("a same-root child re-reads its policy and rejects foreign or unregistered replay", async () => {
	const parent = fixture(), f = fixture(child);
	parent.respond(view("root", { mode: "integration", source: "operator-strategy" }), "2");
	const parentContext = await parent.context();
	f.respond(view("root", { mode: "rapid-validation", source: "operator-override", version: "child-policy-2" }), "2");
	await f.emit("session_start");
	expect(f.calls.map(call => [call.session, call.action])).toEqual([["child", "behavior_startup"]]);
	const childContext = await f.context(parentContext);
	expect(childContext.at(-1)).toMatchObject({ customType: marker,
		details: { session: "child", scope: { session: "root" }, mode: "rapid-validation", version: "child-policy-2" } });
	expect(f.calls.map(call => call.session)).toEqual(["child"]);
	await f.emit("session_compact");
	expect(await f.context(childContext)).toEqual(childContext);
	expect(f.calls).toHaveLength(2);
	f.respond(view("foreign", { mode: "integration", source: "operator-strategy" }), "3");
	expect(await f.context(childContext)).toEqual([user, rpg]);
	f.actor(undefined);
	expect(await f.context(parentContext)).toEqual([user, rpg]);
	expect(f.calls).toHaveLength(3);
});

test("startup cannot publish a policy fetched for a replaced native parent", async () => {
	const f = fixture(child), pending = Promise.withResolvers<void>();
	f.respond(view("root", { mode: "integration", source: "operator-override" }), "2");
	f.hold(pending.promise);
	const startup = f.emit("session_start");
	await f.started;
	f.parentGeneration(2);
	f.respond(view("root"), "2");
	pending.resolve();
	await startup;
	expect(await f.context()).toEqual([user, rpg]);
	expect(f.calls).toHaveLength(2);
});

test("the current branch rechecks pending projections after a switch or compaction", async () => {
	const f = fixture(), pending = Promise.withResolvers<void>();
	f.respond(view("root", { mode: "integration", source: "operator-strategy" }), "2");
	f.hold(pending.promise);
	const context = f.context();
	await f.started;
	expect(f.calls).toHaveLength(1);
	f.leaf("forked");
	f.emit("session_tree");
	pending.resolve();
	expect(await context).toEqual([user, rpg]);
	expect(f.calls[0]?.signal.aborted).toBe(true);
	expect((await f.context()).at(-1)?.content).toContain("Mode integration");
	f.emit("session_switch");
	f.cwd("/elsewhere");
	expect(await f.context()).toEqual([user, rpg]);
	expect(f.calls).toHaveLength(2);
});

test("a child commit during parent preparation refreshes the same branch once", async () => {
	const f = fixture(), pending = Promise.withResolvers<void>();
	f.respond(view("root", { mode: "rapid-validation", source: "operator-override" }), "old");
	f.hold(pending.promise);
	const preparation = f.context();
	await f.started;
	f.leaf("child-result");
	f.respond(view("root", { mode: "mechanism-discovery", source: "operator-override" }), "new");
	pending.resolve();
	const prepared = await preparation;
	expect(f.calls).toHaveLength(2);
	expect(prepared.at(-1)?.content).toContain("Mode mechanism-discovery");
	await f.context(prepared);
	expect(f.calls).toHaveLength(2);
});

test("scheduler commits and native mutations coalesce into one off-path observation", async () => {
	const f = fixture();
	f.emit("session_start");
	f.respond(view("root", { mode: "integration", source: "operator-strategy" }), "1");
	await f.context();
	const operation = (operation: string, isError = false) => f.emit("tool_result", { toolName: "research_project", input: { operation }, isError });
	operation("claim");
	operation("science_experiment");
	operation("behavior");
	operation("finish", true);
	f.leaf("after-tool");
	f.commit(2);
	f.commit(2);
	expect(f.calls.map(call => call.action)).toEqual(["behavior"]);
	await Promise.race([f.observed, Bun.sleep(1000)]);
	expect(f.calls.map(call => call.action)).toEqual(["behavior", "behavior_observe"]);
	f.commit(2);
	await Bun.sleep(320);
	expect(f.calls).toHaveLength(2);
	f.commit(3);
	f.emit("session_clear");
	await Bun.sleep(320);
	expect(f.calls).toHaveLength(2);
});
