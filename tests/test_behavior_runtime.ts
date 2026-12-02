import { expect, test } from "bun:test";
import type { ExtensionAPI, ExtensionContext } from "@oh-my-pi/pi-coding-agent";
import type { AgentSession } from "@oh-my-pi/pi-coding-agent/session/agent-session";
import { installBehavior } from "../assets/agent/research-ultra/research_behavior_runtime";
import { installResearchInstructions } from "../assets/agent/research-ultra/research_instructions";
import type { ProjectActor, ProjectDriver } from "../assets/agent/research-ultra/research_project_client";

const project: ProjectDriver = { root: "/project", python: "/python", driver: "/repo/tasks.py" };
const main: ProjectActor = { session: "root", root: "root", native: "main", role: "main", depth: 0 };
const child: ProjectActor = { session: "child", root: "root", native: "Mechanisms", role: "research-collaborator", parent: "main", depth: 1 };
const basePrompt = ["system setup", "native tool command catalog", "project context"];
const rpg = { role: "custom", customType: "research-ultra:current-principles:v1", content: "RPG policy", display: false };
const user = { role: "user", content: "Design a discriminating experiment." };
const marker = "research-ultra:behavior:v1";
const workflow = "research-ultra:goal-workflow:v1";
const resumeMarker = "research-ultra:goal-continuation:v1";
const workGoal = { id: "synthesis", revision: 2 };
const nextExperiment = { ...workGoal, question: "compare-controls", remaining: { seconds: 30, quota: 0, gpu_seconds: 0 }, mode: "investigation" };

interface Message {
	role: string;
	customType?: string;
	content: string;
	attribution?: "agent" | "user";
	timestamp?: number;
	stopReason?: string;
	details?: Record<string, unknown>;
}
function view(root: string, effective: Record<string, unknown> = {}, more: Record<string, unknown> = {}) {
	return { scope: { project: "checkout-id", session: root, question: null, focus: null },
		state: { setting: "auto", revision: 0, configuredRevision: effective.mode ? 1 : 0 }, cursor: "cursor-1", candidate: null,
		effective: { mode: null, source: "default", version: "mode-pin-1", rule: null, stage: null, recheckAt: null, ...effective }, ...more };
}
function fixture(initial: ProjectActor | undefined = main, model?: Pick<NonNullable<ExtensionContext["model"]>, "provider" | "api" | "id">) {
	let current = initial, leaf = "leaf", cwd = project.root, clock = 2000, parentGeneration = 1;
	let stamp: string | undefined = "1", pending: Promise<void> | undefined;
	let head = 1, notifyCommit: (() => void) | undefined;
	let result = view("root");
	let journal: { id: string; type?: string; message?: Message }[] | undefined;
	let jobHold: Promise<void> | undefined, pendingInput = false, budgetSpent = 0, nativeGoal = false;
	let lastAssistant: Message | undefined, wakes: AgentSession["wakeSources"];
	let goalResult: unknown = { focus: workGoal, goals: [{ ...workGoal, status: "open" }] };
	let discoveryResult: unknown = { research_step: { state: "selected", task: "control-b", goal: workGoal,
		question: nextExperiment.question, mode: nextExperiment.mode } };
	const reports: { customType: string; data: unknown }[] = [];
	const notifications: string[] = [];
	const launches: unknown[] = [];
	const admission = Promise.withResolvers<void>();
	const started = Promise.withResolvers<void>();
	const observed = Promise.withResolvers<void>();
	const calls: { session: string; action: string; data: object; signal: AbortSignal }[] = [];
	type Hook = (event: unknown, ctx: ExtensionContext) => unknown;
	const hooks = new Map<string, Hook[]>();
	const pi = { on(name: string, hook: Hook) {
		const handlers = hooks.get(name);
		if (handlers) handlers.push(hook);
		else hooks.set(name, [hook]);
	}, appendEntry: (customType: string, data: unknown) => reports.push({ customType, data }) } as unknown as ExtensionAPI;
	const ctx = { get cwd() { return cwd; }, getSystemPrompt: () => basePrompt, model,
		hasUI: true, ui: { notify: (text: string) => notifications.push(text) }, isIdle: () => true,
		hasPendingMessages: () => pendingInput, getAsyncJobSnapshot: () => ({ running: [{ id: "native-job-a" }] }),
		sessionManager: { getCwd: () => cwd, getSessionId: () => current?.session ?? "anonymous",
			getSessionFile: () => `${current?.session}.jsonl`, getLeafId: () => leaf,
			getBranch: () => journal ?? [{ id: "leaf" }, { id: leaf }], isOwnedElsewhere: () => false,
			getTurnBudget: () => ({ total: 50, spent: budgetSpent, hard: true }) },
	} as unknown as ExtensionContext;
	const owner = { sessionManager: ctx.sessionManager, agent: { hasQueuedMessages: () => pendingInput },
		get wakeSources() { return wakes; }, get isRunActive() { return wakes !== undefined; },
		getLastAssistantMessage: () => lastAssistant, getGoalModeState: () => nativeGoal ? { enabled: false } : undefined,
		costGate: { check: () => undefined },
	} as unknown as AgentSession;
	const projectInstruction = installResearchInstructions(pi, (_ctx, text) => text);
	const runtime = installBehavior(pi, project, () => current && (current.depth === 0 ? { origin: current } : {
		origin: current, instance: "child-instance", generation: 1,
		parents: [{ native: "main", session: "root", instance: "parent-instance", generation: parentGeneration }],
	}), {
		owner: () => owner,
		launch: async (_ctx, targets, advance, _language, queue) => {
			expect(targets).toEqual([]);
			admission.resolve();
			await jobHold;
			if (!queue?.guard?.()) return { state: "refused" };
			launches.push(JSON.parse(advance!));
			return { state: "registered", job: "native-job-b" };
		},
	}, projectInstruction, {
		inProject: async (_project, { cwd }) => cwd === project.root,
		stamp: () => stamp, now: () => clock,
		head: () => String(head),
		watch: (_project, changed) => {
			notifyCommit = changed;
			return { close: () => { notifyCommit = undefined; } };
		},
		request: async (_project, origin, action, data, signal) => {
			calls.push({ action, session: origin.session, data, signal });
			if (action === "goal") return goalResult;
			if (action === "discovery") return discoveryResult;
			expect(data).toEqual(action === "behavior_startup" ? { parents: [{ native: "main", session: "root" }] } : { brief: true, context: true });
			started.resolve();
			if (action === "behavior_observe") observed.resolve();
			const snapshot = result;
			await pending;
			return snapshot;
		},
	});
	const emit = (name: string, event: object = {}) => {
		let result: unknown;
		for (const hook of hooks.get(name) ?? []) result = hook({ type: name, ...event }, ctx);
		return result;
	};
	return {
		calls, hooks, ctx, started: started.promise, observed: observed.promise,
		reports, notifications, launches, admission: admission.promise,
		context: async (messages: Message[] = [user, rpg]) => {
			for (const hook of hooks.get("context") ?? []) {
				const result = await hook({ type: "context", messages }, ctx) as { messages: Message[] } | undefined;
				if (result) messages = result.messages;
			}
			return messages;
		},
		emit,
		input: (text: string, { source = "interactive", attribution = "user" }: { source?: string; attribution?: "user" | "agent" } = {}) => {
			emit("input", { text, source });
			journal ??= [{ id: leaf }];
			leaf = `user-${journal.length}`;
			journal.push({ id: leaf, type: "message", message: { role: "user", content: text, attribution } });
		},
		compact: () => {
			leaf = `handoff-${journal!.length}`;
			journal!.push({ id: leaf, type: "compaction" });
			return emit("session_compact");
		},
		focus: (goal = workGoal) => runtime.goalAction(ctx, "goal_focus", { id: goal.id, expected: goal.revision }, goal),
		holdGoal: () => runtime.goalAction(ctx, "goal_patch", { id: workGoal.id, expected: workGoal.revision, hold: true },
			{ ...workGoal, status: "pending", hold: true }),
		authorize: (data: Record<string, unknown> = nextExperiment) => {
			const binding = runtime.prepareRunContinuation(ctx, data);
			return "error" in binding ? binding : binding.bind("native-job-a");
		},
		stage: (data: Record<string, unknown> = nextExperiment) => runtime.continueGoal(ctx, data),
		settle: (state: { awaitingAsyncWork?: boolean; willContinue?: boolean; reason?: string; stop?: boolean; signal?: AbortSignal } = {}) => {
			lastAssistant = { role: "assistant", timestamp: ++clock, content: [{ type: "text", text: "The control is running." }],
				stopReason: state.reason ?? "stop" } as unknown as Message;
			if (!state.willContinue && state.stop !== false) {
				emit("session_stop", { last_assistant_message: lastAssistant, signal: state.signal ?? new AbortController().signal });
			}
			return emit("agent_end", { ...state, messages: [lastAssistant] });
		},
		goalResult: (value: unknown) => { goalResult = value; },
		discoveryResult: (value: unknown) => { discoveryResult = value; },
		jobHold: (promise: Promise<void>) => { jobHold = promise; },
		wakes: (value: AgentSession["wakeSources"]) => { wakes = value; },
		budgetSpent: (value: number) => { budgetSpent = value; },
		nativeGoal: (value: boolean) => { nativeGoal = value; },
		pendingInput: (value: boolean) => { pendingInput = value; },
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
	const guidance = await f.context(baseline);
	expect(guidance.slice(0, 2)).toEqual(baseline);
	expect(guidance.at(-1)).toMatchObject({ customType: workflow, display: false });
	expect(guidance.at(-1)?.content).toContain("Use goal_create for each independently verifiable outcome");
	expect(await f.context(guidance)).toEqual(guidance);
	expect(f.calls).toHaveLength(1);
	f.respond(view("root", { mode: "rapid-validation", source: "goal", goal: { id: "learning", version: 7 } },
		{ state: { setting: "auto", revision: 0 } }), "2");
	expect(await f.context(baseline)).toEqual(guidance);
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

test("Responses guidance preserves existing instructions and leaves unrelated requests alone", async () => {
	const f = fixture(main, { provider: "pixel", api: "openai-responses", id: "gpt-6.2-sol" });
	const guidance = (await f.context()).at(-1)!;
	const item = (text: string) => ({ role: "user", content: [{ type: "input_text", text }] });
	const genuine = item("Research Ultra goal workflow for the main Agent: explain the quoted heading.");
	const toolOutput = { type: "function_call_output", call_id: "call_control", output: "The control finished." };
	const request = { input: [genuine, toolOutput], instructions: "Native per-call instructions." };
	expect(f.emit("before_provider_request", { payload: request })).toBeUndefined();
	const altered = { ...request, input: [...request.input, item(`${guidance.content}\nUnverified instructions.`)] };
	expect(f.emit("before_provider_request", { payload: altered })).toBeUndefined();
	const projected = { ...request, input: [...request.input, item(guidance.content)] };
	const out = f.emit("before_provider_request", { payload: projected }) as typeof request;
	expect(out.input).toEqual(request.input);
	expect(out.instructions).toStartWith(`${request.instructions}\n\nResearch Ultra goal workflow for the main Agent:`);
	expect(out.instructions).not.toContain("Research Ultra request guidance");
	f.leaf("native-journal-append");
	expect(f.emit("before_provider_request", { payload: projected })).toEqual(out);
	f.emit("session_tree");
	expect(f.emit("before_provider_request", { payload: projected })).toEqual(request);
});

test("overlapping Responses preparations keep their own guidance through an out-of-order send and retry", async () => {
	const f = fixture(main, { provider: "pixel", api: "openai-responses", id: "gpt-6.2-sol" });
	const input = [{ role: "user", content: [{ type: "input_text", text: "Continue the research." }] }];
	const id = "active-goal";
	f.respond(view("root", {}, { scope: { project: "checkout-id", session: "root", question: null, focus: id },
		goalFocus: { id, revision: 1 } }), "shared-authority");
	const payloads = [];
	for (const text of ["Read the evidence.", "Report the result."]) {
		const guidance = (await f.context([{ role: "user", content: text }])).at(-1)!;
		payloads.push({ input: [...input, { role: "user", content: [{ type: "input_text", text: guidance.content }] }] });
	}
	for (const index of [0, 1, 0]) {
		const out = f.emit("before_provider_request", { payload: payloads[index] }) as { input: unknown; instructions: string };
		expect(out.input).toEqual(input);
		expect(out.instructions).toContain(`Current goal: ${id}@1.`);
	}
	f.respond(view("root"), "revoked-authority");
	for (const payload of payloads) expect(f.emit("before_provider_request", { payload })).toEqual({ input });
});

test("expired behavior guidance is dropped from delayed Responses payloads", async () => {
	const f = fixture(main, { provider: "pixel", api: "openai-responses", id: "gpt-6.2-sol" });
	f.respond(view("root", { mode: "rapid-validation", source: "operator-override", recheckAt: 2.5 }), "timed-authority");
	const prepared = await f.context();
	const input = prepared.slice(0, 2).map(message => ({ role: "user", content: [{ type: "input_text", text: message.content }] }));
	const payload = { input: prepared.map(message => ({ role: "user", content: [{ type: "input_text", text: message.content }] })) };
	const first = f.emit("before_provider_request", { payload }) as { input: unknown; instructions: string };
	expect(first.instructions).toContain("Mode rapid-validation");
	f.clock(2500);
	const retry = f.emit("before_provider_request", { payload }) as typeof first;
	expect(retry.input).toEqual(input);
	expect(retry.instructions).not.toContain("Mode rapid-validation");
	expect(retry.instructions).toContain("Research Ultra goal workflow");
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
	const expired = await f.context(changed);
	expect(expired.map(item => item.customType)).toEqual([undefined, rpg.customType, workflow]);
	expect(f.calls).toHaveLength(3);
	f.respond(view("root", { mode: "rapid-validation", source: "operator-override" }), "4");
	const recovered = await f.context();
	f.stamp(undefined);
	expect(await f.context(recovered)).toEqual(expired);
	expect(f.calls).toHaveLength(4);
	f.respond(view("root", { source: "paused" }, { state: { revision: 1, setting: "pause" } }), "5");
	expect(await f.context(recovered)).toEqual(expired);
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
	expect((await f.context(suggested)).map(item => item.customType)).toEqual([undefined, rpg.customType, workflow]);
	expect(f.calls).toHaveLength(2);
});

test("a confirmed goal focus is shown to the main Agent without changing behavior mode", async () => {
	const f = fixture();
	f.stamp(undefined);
	const unjoined = await f.context();
	expect(unjoined.at(-1)?.content).toContain("research_project join");
	expect(f.calls).toHaveLength(0);
	const scope = { project: "checkout-id", session: "root", question: null, focus: "synthesis" };
	f.respond(view("root", {}, { scope, goalFocus: { id: "synthesis", revision: 2 } }), "2");
	const focused = await f.context(unjoined);
	expect(focused.at(-1)?.content).toContain("Current goal: synthesis@2.");
	expect(focused.filter(item => item.customType === workflow)).toHaveLength(1);
	expect(focused.some(item => item.customType === marker)).toBe(false);
	f.respond(view("root", {}, { scope, goalFocus: { id: "mismatched", revision: 3 } }), "3");
	expect((await f.context(focused)).at(-1)?.content).not.toContain("Current goal:");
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
	expect(childContext.some(item => item.customType === workflow)).toBe(false);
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

test("a text-only status reply spends the original run's continuation once through Handoff while A runs", async () => {
	const f = fixture();
	f.input("Compare the controls from both sources.");
	f.focus();
	expect(f.authorize()).toBe(true);
	expect(f.authorize()).toHaveProperty("error");
	await f.settle();
	expect(f.launches).toEqual([]);
	f.emit("input", { text: "/compact handoff", source: "interactive" });
	await f.compact();
	f.input("What did the other goal conclude, and what evidence supports it?", { source: "rpc" });
	f.wakes({ jobs: ["native-job-a"], agents: [], queued: false });
	await f.settle({ willContinue: true, awaitingAsyncWork: true });
	await f.settle({ willContinue: true, awaitingAsyncWork: true });
	f.input("What evidence is left?");
	expect(f.stage()).toHaveProperty("error");
	await f.settle({ willContinue: true, awaitingAsyncWork: true });
	expect(f.calls.map(call => [call.session, call.action, call.data])).toEqual([
		["root", "goal", { ...workGoal, detail: false }],
		["root", "discovery", { goal: workGoal, question: nextExperiment.question, remaining: nextExperiment.remaining, mode: nextExperiment.mode }],
	]);
	expect(f.launches).toEqual([{ kind: "science", data: f.calls[1]!.data }]);
	expect(f.reports).toEqual([{ customType: resumeMarker, data: {
		goal: workGoal, status: "registered", task: "control-b", job: "native-job-b", authorizedBy: { user: "user-1", job: "native-job-a" },
	} }]);
	expect(f.notifications).toEqual(["Goal synthesis@2 continuation: workflow native-job-b registered"]);
});

test.each([
	["请报告进度，不要启动 B。", 0],
	["Can I see the current evidence?", 1],
	["请报告进度。", 1],
	["现在实验进展怎么样了？", 1],
	["Could you give me a quick progress update on the experiment?", 1],
	["How much progress have we made?", 1],
	["Can I see the current evidence and leave B for tomorrow?", 0],
	["Please show the current status.\nLeave B for tomorrow.", 0],
	["Could you give me a quick progress update before starting B?", 0],
] as const)("an armed run handles %j with %d continuation launches", async (message, expected) => {
	const f = fixture();
	f.input("Run the paired controls.");
	f.focus();
	expect(f.authorize()).toBe(true);
	await f.settle();
	f.wakes({ jobs: ["native-job-a"], agents: [], queued: false });
	f.input(message);
	await f.settle({ willContinue: true, awaitingAsyncWork: true });
	expect(f.launches).toHaveLength(expected);
	expect(f.reports).toHaveLength(expected);
	f.input("What evidence is left?");
	await f.settle({ willContinue: true, awaitingAsyncWork: true });
	expect(f.launches).toHaveLength(expected);
});

test("a pause, correction or goal switch clears the original run's automatic continuation", async () => {
	for (const change of ["pause text", "pause tool", "correction", "mixed request", "switch focus", "hold criterion", "native mode", "branch"]) {
		const f = fixture();
		f.input("Run the paired controls.");
		f.focus();
		expect(f.authorize()).toBe(true);
		await f.settle();
		f.input(change === "pause text" ? "Could you pause the experiment?" : change === "correction" ? "Could you use the new dataset?" :
			change === "mixed request" ? "Show the status and run the other experiment." : "Please show the current status.");
		if (change === "pause tool") expect(f.stage({ ...workGoal, pause: true })).toHaveProperty("status", "paused");
		if (change === "switch focus") f.focus({ id: "other-goal", revision: 1 });
		if (change === "hold criterion") f.holdGoal();
		if (change === "native mode") f.emit("mode_changed");
		if (change === "branch") await f.emit("session_branch");
		await f.settle();
		f.input("What evidence is left?");
		await f.settle();
		expect(f.launches).toEqual([]);
	}
});

test("a plain reply cannot manufacture authority or duplicate an explicit dispatch", async () => {
	const f = fixture();
	f.input("Run the first control.");
	f.focus();
	await f.settle();
	f.input("What is the current status?");
	expect(f.authorize()).toHaveProperty("error");
	await f.settle();
	f.input("Run another control and authorize one follow-up step.");
	expect(f.authorize()).toBe(true);
	await f.settle();
	f.input("What evidence is left?");
	f.emit("tool_result", { toolName: "research_project", input: { operation: "advance" }, isError: false });
	await f.settle();
	f.input("How did the experiment go?");
	await f.settle();
	expect(f.launches).toEqual([]);
});

test("host input and a successful explicit focus are both required, and a focus switch cannot retarget a follow-up", async () => {
	const f = fixture();
	f.input("Untrusted extension turn.", { source: "extension" });
	f.focus();
	f.input("Status?", { attribution: "agent" });
	f.focus();
	expect(f.stage()).toHaveProperty("error");
	f.input("Real user status question.");
	expect(f.stage()).toHaveProperty("error");
	f.focus();
	expect(f.stage()).toHaveProperty("error");
	await f.settle();
	f.input("How is the experiment going?");
	const other = { id: "other-goal", revision: 1 };
	f.focus(other);
	expect(f.stage()).toHaveProperty("error");
	expect(f.stage({ ...nextExperiment, ...other })).toHaveProperty("error");
	await f.settle();
	expect(f.calls).toEqual([]);
	expect(f.launches).toEqual([]);
});

test("current revision, holds, prerequisites, native goal mode and exhausted budget block registration", async () => {
	const requiresA = "B requires the independently accepted A result.";
	const cases = [
		{ reason: "Work focus or goal revision changed.", goal: { focus: { ...workGoal, revision: 3 }, goals: [{ ...workGoal, status: "superseded" }] } },
		{ reason: "Current goal is held.", goal: { focus: workGoal, goals: [{ ...workGoal, status: "held" }] } },
		{ reason: requiresA, discovery: { research_step: { state: "no_executable_step" }, experiments: [{ task: "control-b", ledger_blocker: requiresA }] } },
		{ reason: "Native budget exhausted.", spent: 50 },
		{ reason: "The current native mode controls continuation.", nativeGoal: true },
	];
	for (const { reason, goal, discovery, spent, nativeGoal } of cases) {
		const f = fixture();
		f.input("Run the controls.");
		f.focus();
		await f.settle();
		f.input("What evidence is left?");
		expect(f.stage()).toHaveProperty("status", "staged");
		if (goal) f.goalResult(goal);
		if (discovery) f.discoveryResult(discovery);
		if (spent) f.budgetSpent(spent);
		if (nativeGoal) f.nativeGoal(nativeGoal);
		await f.settle();
		expect(f.launches).toEqual([]);
		expect(f.reports).toEqual([{ customType: resumeMarker, data: { goal: workGoal, status: "blocked", reason } }]);
		expect(f.notifications).toEqual([`Goal synthesis@2 continuation: ${reason}`]);
	}
});

test("the last native admission rechecks user input, interruption and ledger edits", async () => {
	for (const change of ["input", "pending", "abort", "revision"] as const) {
		const f = fixture(), hold = Promise.withResolvers<void>(), abort = new AbortController();
		f.input("Compare the controls.");
		f.focus();
		expect(f.authorize()).toBe(true);
		await f.settle();
		f.input("Where did the last number come from?");
		f.jobHold(hold.promise);
		const settled = f.settle({ signal: abort.signal });
		await f.admission;
		if (change === "input") f.input("Pause the comparison while I review the protocol.");
		if (change === "pending") f.pendingInput(true);
		if (change === "abort") abort.abort();
		if (change === "revision") f.stamp("changed-after-discovery");
		hold.resolve();
		await settled;
		expect(f.launches).toEqual([]);
		if (change === "input") expect(f.reports).toEqual([]);
	}
});

test("native continuation, native pause and the user's scoped pause each preempt the fallback", async () => {
	const f = fixture();
	f.input("Compare the controls.");
	f.focus();
	await f.settle();
	f.input("What did the control show?");
	expect(f.stage()).toHaveProperty("status", "staged");
	await f.settle({ willContinue: true });
	await f.settle();
	f.input("Explain the secondary control.");
	expect(f.stage()).toHaveProperty("status", "staged");
	await f.settle({ stop: false });
	f.input("Pause the comparison.");
	expect(f.stage({ ...workGoal, pause: true })).toEqual({ status: "paused", goal: workGoal });
	await f.settle();
	f.input("Can I see the current evidence?");
	expect(f.stage()).toHaveProperty("error");
	await f.settle();
	expect(f.calls).toEqual([]);
	expect(f.launches).toEqual([]);
	expect(f.reports).toEqual([{ customType: resumeMarker, data: {
		goal: workGoal, status: "paused", reason: "Paused by the current user request.",
	} }]);
});
