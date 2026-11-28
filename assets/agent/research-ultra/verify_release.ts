// Run through `research_ultra.py doctor`: no user prompt and no provider request.
import assert from "node:assert/strict";
import { resolve } from "node:path";
import { AgentRegistry } from "@oh-my-pi/pi-coding-agent";
import type { ExtensionAPI } from "@oh-my-pi/pi-coding-agent";
import { getAgentDir, getStatsDbPath } from "@oh-my-pi/pi-utils";
import { lookup } from "@oh-my-pi/pi-coding-agent/config/registry";
import { resolveAdvisorRoleSelection, resolveAgentModelSelection, resolveModelRoleValue } from "@oh-my-pi/pi-coding-agent/config/model-resolver";
import { loadSkills } from "@oh-my-pi/pi-coding-agent/extensibility/skills";
import { discoverAgents } from "@oh-my-pi/pi-coding-agent/task/discovery";

export default function (pi: ExtensionAPI) {
	pi.on("session_start", async (_event, ctx) => {
		let step = "profile";
		try {
			assert.equal(getAgentDir(), process.env.PI_CODING_AGENT_DIR);
			assert.ok(process.env.OMP_RESEARCH_STATS_DB);
			assert.equal(resolve(getStatsDbPath()), resolve(process.env.OMP_RESEARCH_STATS_DB));
			const session = AgentRegistry.global().get(ctx.agent.id)?.session;
			assert.ok(session);
			const settings = session.settings;
			step = "stable-settings";
			for (const [id, expected] of Object.entries({
				"composer.predictions": false, "compaction.methodOrder": ["handoff", "soft"],
				"compaction.keepRecentTokens": 48000, "provider.appendOnlyContext": "on", "providers.cacheWarming": "off",
				"mnemopi.scoping": "per-project", "mnemopi.autoRecall": false, "mnemopi.autoRetain": false,
				"mnemopi.llmMode": "none", "task.isolation.apply": false, "task.isolation.merge": "patch",
				"task.maxRecursionDepth": 3, "task.autoParallel": "off",
			})) assert.deepEqual(lookup(id)?.get(settings), expected, id);
			assert.equal(ctx.model?.provider, "pixel");
			assert.equal(ctx.model.id, "gpt-6.2-sol");
			assert.equal(pi.getThinkingLevel(), "max");
			step = "research-roles";
			const available = ctx.modelRegistry.getAvailable();
			const { agents } = await discoverAgents(ctx.cwd);
			const roles = [["research-mechanism", "sol"], ["research-falsifier", "astra"],
				["research-experiment", "sol"], ["research-methods", "astra"], ["research-collaborator", "sol"], ["research-challenger", "astra"]] as const;
			for (const [name, model] of roles) {
				const spec = agents.find(agent => agent.name === name);
				assert.ok(spec, name);
				const selection = resolveAgentModelSelection({ agentModel: spec.model, settings });
				const route = resolveModelRoleValue(selection.patterns[0], available, { settings });
				assert.equal(route.model?.provider, "pixel");
				assert.equal(route.model.id, `gpt-6.2-${model}`);
				assert.equal(route.thinkingLevel, "max");
				assert.equal(spec.advisor === true, name === "research-experiment");
			}
			step = "advisor-and-skills";
			const advisor = resolveAdvisorRoleSelection(settings, available);
			assert.equal(advisor?.model.id, "gpt-6.2-astra");
			assert.equal(advisor.thinkingLevel, "max");
			assert.equal(session.getAdvisorStatusOverview().advisors.find(a => a.name === "Research Reviewer")?.status, "running");
			const skills = (await loadSkills({ cwd: ctx.cwd })).skills.map(skill => skill.name);
			for (const name of ["research-ultra", "research-harness"]) assert.ok(skills.includes(name));
			assert.ok(pi.getAllTools().some(tool => tool.name === "recall"));
			assert.ok(!pi.getAllTools().some(tool => tool.name === "clm_packet"));
			process.stdout.write(`RU_RELEASE ${JSON.stringify({ ok: true, profile: "isolated", maxRoles: roles.length,
				advisor: "astra:max", skills: 2, candidateEnabled: false, inference: false })}\n`);
		} catch {
			process.stdout.write(`RU_RELEASE ${JSON.stringify({ ok: false, step })}\n`);
		}
	});
}
