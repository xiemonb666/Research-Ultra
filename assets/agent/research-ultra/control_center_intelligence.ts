import type { Source } from "./control_center_data";
import { term, tr } from "./control_center_i18n";
import { DAY, type EventKind, type Observation } from "./control_center_observation";
import type { ResearchEvidence } from "./control_center_research";
import type { LinkedProjects, ProjectScope } from "./control_center_scope";
import { block, observedRows, sourceState } from "./control_center_sections";
import type { Page, Section } from "./control_center_view";

const missing = "—";
const levels = ["considered", "invoked", "executed", "integrity", "decision", "verified", "benefit"] as const;
const engines: readonly [string, readonly EventKind[]][] = [
	["Agent collaboration", ["agent", "task", "communication"]], ["Harness²", ["harness"]], ["RU-SKB", ["knowledge"]],
	["CLM and context", ["context"]], ["Long-term memory", ["memory"]], ["Scientific Discovery", ["science"]],
	["Advisor", ["advisor"]],
];

function researchAction(event: Observation): event is Observation & { level: NonNullable<Observation["level"]> } {
	if (!event.level || event.kind === "model" || event.kind === "job") return false;
	if (event.kind === "agent") {
		if (event.source === "registry" || event.source === "ledger") return event.agent === "subagent";
		return event.level === "invoked" || event.state === "dispatch recorded";
	}
	if (event.kind === "task") {
		return event.source === "ledger" && event.task !== undefined && event.state.startsWith("research_task_");
	}
	return true;
}

export function taskResearchSections(research: ResearchEvidence | undefined, selected: string | undefined): Section[] {
	const task = selected ? research?.tasks.find(row => row.id === selected) : research?.tasks.find(row => row.kind === "research-agent");
	if (!task || task.kind !== "research-agent") return [];
	const review = task.reviews.map(row => `${term(row.kind)}${row.revision === undefined ? "" : ` #${row.revision}`}`).join(" · ");
	return [block(tr("Shared Todo details"), [
		tr`${task.id} · ${term(task.kind)} · owner ${task.owner ?? missing} · fence ${task.fence ?? missing}`,
		tr`State ${term(task.state)} · parent ${task.parent ?? missing}`,
		...(task.revision !== undefined ? [tr`Revision ${task.revision}`] : []),
		...(task.assignee ? [tr`Offered agent: ${task.assignee}`] : []),
		task.work !== null ? { text: task.work, raw: true } : tr(task.workTruncated ? "Reading full task text…" : "Work text unavailable for this task."),
		...Object.entries(task.spec ?? {}).flatMap(([key, value]) => [term(key), { text: value, raw: true }]),
		tr`Dependencies ${task.deps.map(dep => `${dep.task} (${term(dep.require)})`).join(" · ") || missing}`,
		tr`Pinned evidence ${task.evidence.map(ref => `${ref.id}@${ref.version}${ref.shared ? ` → ${ref.shared.id}@${ref.shared.version}` : ""}`).join(" · ") || missing}`,
		tr`Review marks ${review || missing}`,
	]), block(tr("Exact task history"), [
		...observedRows(task.history, 14),
		...(task.historyCapped ? [tr("Bounded capture · some records aged out")] : []),
	])];
}

function projectTeam(research: ResearchEvidence) {
	const names = new Map(research.members.map(member => [member.id, member.name]));
	return block(tr("Research actors and task branches"), [
		tr`Maximum recorded project depth ${research.team.maxDepth ?? missing} · branch edges ${research.team.maxDepth === undefined ? missing : research.team.branches.length}`,
		...research.members.slice(0, 32).map(member =>
			tr`${"  ".repeat(Math.min(member.depth, 6))}${member.name} · depth ${member.depth} · ${term(member.role)}`
			+ `${member.parent ? ` ← ${names.get(member.parent) ?? member.parent}` : ""}${member.task ? ` · ${member.task}` : ""}`
			+ (member.outcomes.length ? ` · ${member.outcomes.map(row => `${row.task} [${term(row.state)}]`).join(" · ")}` : "")),
	]);
}

function pageEvidence(page: Page, research: ResearchEvidence | undefined, events: readonly Observation[]): Section[] {
	if (page === "Team") return [...(research?.members.length ? [projectTeam(research)] : []), block(tr("Mailbox lifecycle"), [
		tr("Direct routes identify sender and recipient. A delivered mailbox item is distinct from an observed read."),
		...observedRows(events.filter(event => event.kind === "communication" || event.kind === "agent"), 14),
	])];
	if (page === "Harness") return [...(research?.harness ?? []).slice(0, 8).map(episode => block(tr`Harness² episode ${episode.id}`, [
		tr`${term(episode.state)} · family ${episode.family} · cue ${episode.cue}`,
		...(episode.parent ? [tr`Previous round ${episode.parent}`] : []),
		...(episode.source ? [tr`Experience source ${episode.source}`] : []),
		...episode.arms.map(arm => `${term(arm.lane)} · ${arm.task} · ${term(arm.state)} · ${arm.component}`),
		...(episode.transfer ? [tr`Transfer registration ${episode.transfer.source} · ledger event ${episode.transfer.event}`] : []),
	])), block(tr("Journal effects and recorded decisions"), observedRows(events.filter(event => event.kind === "harness"), 14))];
	if (page === "Memory") return [block(tr("Task evidence and knowledge transfer"), [
		...(research?.knowledge ?? []).slice(0, 12).map(link => `${link.id}@${link.version} ← ${link.item}@${link.sourceVersion} · ${link.tasks.map(task => `${task.id} [${term(task.state)}]`).join(" · ") || missing}`),
		...observedRows(events.filter(event => event.kind === "knowledge" || event.kind === "memory"), 18),
	])];
	if (page === "Project") return [...(research?.questions ?? []).slice(0, 6).map(question => block(tr`Current experimental hypotheses · ${question.id}`, [
		...(question.parent ? [tr`Earlier question ${question.parent}`] : []),
		...(question.prompt ? [question.prompt] : []),
		...question.hypotheses.slice(0, 12).flatMap(h => [h.id, ...[h.mechanism, h.conditions, h.falsifier].filter((text): text is string => Boolean(text))]),
	])), block(tr("Experimental decisions and reviews"), [
		...(research?.experiments ?? []).slice(0, 12).map(exp => `${exp.question} → ${exp.id} → ${exp.task} · ${term(exp.state)} · ${term(exp.assessment)}`
			+ (exp.design ? ` · ${tr`Shared design preregistered ${exp.design.id}@${exp.design.version}`}` : "")),
		...observedRows(events.filter(event => event.kind === "science"), 14),
	])];
	if (page === "Context") return [block(tr("Journal effects and recorded decisions"), observedRows(events.filter(event => event.kind === "context"), 16))];
	return [];
}

export interface IntelligenceSources {
	scope?: Source<ProjectScope>;
	research?: Source<ResearchEvidence>;
	linked?: Source<LinkedProjects>;
	native: string;
	journal: string;
	nativeJournals?: number;
	capped: boolean;
	concurrent?: number;
	enabled: readonly (boolean | undefined)[];
	applicable: readonly (boolean | undefined)[];
}

export function intelligenceSections(page: Page, sources: IntelligenceSources, events: readonly Observation[], now: number): Section[] {
	const research = sources.research?.state === "ready" ? sources.research.value : undefined;
	if (page !== "Intelligence") return pageEvidence(page, research, events);
	const scope = sources.scope?.state === "ready" ? sources.scope.value : undefined;
	const linked = sources.linked?.state === "ready" ? sources.linked.value : undefined;
	const counts = new Map<EventKind, Map<string, number>>();
	const daily = Array(7).fill(0) as number[];
	const end = Math.floor(now / DAY);
	for (const event of events) {
		if (!researchAction(event)) continue;
		let byLevel = counts.get(event.kind);
		if (!byLevel) counts.set(event.kind, byLevel = new Map());
		byLevel.set(event.level, (byLevel.get(event.level) ?? 0) + 1);
		const day = Math.floor(event.at / DAY) - end + 6;
		if (Number.isInteger(day) && day >= 0 && day < 7) daily[day]++;
	}
	const activity = block(tr("Scientific activity"), engines.map(([name, kinds], index) => {
		const stages = levels.map(level => [...kinds].reduce((sum, kind) => sum + (counts.get(kind)?.get(level) ?? 0), 0));
		const policy = [tr("Installed"), sources.enabled[index] === true ? tr("Enabled") : sources.enabled[index] === false ? tr("Disabled") : undefined,
			sources.applicable[index] === true ? tr("Applicable") : undefined].filter(Boolean).join(" · ");
		const witness = levels.flatMap((level, i) => stages[i] ? [tr`${term(level)} ${stages[i]}`] : []).join(" · ");
		return `${tr(name)} · ${policy} · ${witness || tr("Unobserved")}`;
	}));
	const origins = events.filter(event => event.kind === "task" || event.kind === "agent");
	return [activity, block(tr("Project scope"), [
		scope ? tr`${scope.id} · ${tr(scope.origin === "checkout" ? "Enclosing checkout" : scope.origin === "launcher" ? "Bound directory" : "Session directory")}` : tr("Project scope unavailable."),
		tr`Journal ${sources.journal} · native tree ${sources.native} · research ledger ${term(sourceState(sources.research))}`,
		...(sources.nativeJournals !== undefined ? [tr`${sources.nativeJournals} native journals sampled`] : []),
		...(linked ? [tr`Authorized project scopes ${linked.projects.length} · unavailable ${linked.unavailable}`] : []),
		...(sources.capped ? [tr("Bounded capture · some records aged out")] : []),
		tr("Only recorded stages are counted. Missing attribution and earlier records remain unknown."),
		tr("Panel observations add no model requests or prompt tokens."),
	]), ...(research?.members.length ? [projectTeam(research)] : []), block(tr("Native OMP and RU task origins"), [
		tr`Concurrent agents in the native registry ${sources.concurrent ?? missing}`,
		...observedRows(origins, 10),
	]), block(tr("7 UTC days · sampled actions"), [daily.map(value => value || missing).join("  /  "),
		tr("Follow t to Timeline. Filter by actor, task, origin or evidence stage.")]),
		block(tr("Recent observed actions"), observedRows(events.filter(researchAction), 16))];
}
