// Run through `research_ultra.py doctor`: no user prompt and no provider request.
import assert from "node:assert/strict";
import { readFile, realpath } from "node:fs/promises";
import { join, resolve } from "node:path";
import { AgentRegistry } from "@oh-my-pi/pi-coding-agent";
import type { ExtensionAPI } from "@oh-my-pi/pi-coding-agent";
import { getAgentDir, getStatsDbPath } from "@oh-my-pi/pi-utils";
import { lookup } from "@oh-my-pi/pi-coding-agent/config/registry";
import { resolveAdvisorRoleSelection, resolveAgentModelSelection, resolveModelRoleValue } from "@oh-my-pi/pi-coding-agent/config/model-resolver";
import { getActiveSkills } from "@oh-my-pi/pi-coding-agent/extensibility/skills";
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
				"compaction.supersedeReads": false, "compaction.dropUseless": false,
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
			const skills = getActiveSkills();
			for (const name of ["research-ultra", "research-harness"]) {
				const skill = skills.find(candidate => candidate.name === name);
				assert.ok(skill, name);
				assert.equal(await realpath(skill.filePath), await realpath(join(getAgentDir(), "skills", name, "SKILL.md")));
				assert.ok((await readFile(skill.filePath)).length > 0);
			}
			step = "skill-resources";
			const guides: string[] = JSON.parse(process.env.OMP_RU_GUIDES ?? "[]");
			const base = skills.find(skill => skill.name === "research-ultra")!.baseDir;
			assert.equal(resolve(base), resolve(process.env.OMP_RU_GUIDE_ROOT ?? base));
			for (const guide of guides) {
				const path = resolve(base, guide);
				assert.equal(await realpath(path), path);
				assert.ok((await readFile(path)).length > 0, guide);
			}
			assert.ok(pi.getAllTools().some(tool => tool.name === "recall"));
			assert.ok(!pi.getAllTools().some(tool => tool.name === "clm_packet"));
			process.stdout.write(`RU_RELEASE ${JSON.stringify({ ok: true, profile: "isolated", maxRoles: roles.length,
				advisor: "astra:max", skills: 2, guideResources: guides.length, candidateEnabled: false, inference: false })}\n`);
		} catch {
			process.stdout.write(`RU_RELEASE ${JSON.stringify({ ok: false, step })}\n`);
		}
	});
}
