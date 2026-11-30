import type { Source } from "./control_center_data";
import { language, term, tr } from "./control_center_i18n";
import type { Observation } from "./control_center_observation";
import type { PanelBrowser, PanelItem } from "./control_center_panels";
import type { ResearchEvidence } from "./control_center_research";
import type { LinkedProjects, ProjectScope } from "./control_center_scope";
import { block, observedRows } from "./control_center_sections";
import type { Page, Section } from "./control_center_view";

const missing = "—";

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
		...((research?.messages.some(message => message.task === task.id)) ? [tr`Task communication · ${research.messages.filter(message => message.task === task.id).length} messages · p`] : []),
	]), block(tr("Exact task history"), [
		...observedRows(task.history, 14),
		...(task.historyCapped ? [tr("Bounded capture · some records aged out")] : []),
	])];
}

function pageEvidence(page: Page, research: ResearchEvidence | undefined, events: readonly Observation[]): Section[] {
	if (page === "Memory") return [block(tr("Task evidence and knowledge transfer"), [
		...(research?.knowledge ?? []).slice(0, 12).map(link => `${link.id}@${link.version} ← ${link.item}@${link.sourceVersion} · ${link.tasks.map(task => `${task.id} [${term(task.state)}]`).join(" · ") || missing}`),
		...observedRows(events.filter(event => event.kind === "knowledge" || event.kind === "memory"), 18),
	])];
	if (page === "Context") return [block(tr("Journal effects and recorded decisions"), observedRows(events.filter(event => event.kind === "context"), 16))];
	return [];
}

export function researchBrowser(page: "Harness" | "Project", research: ResearchEvidence, sections: Section[]): PanelBrowser {
	const rows: PanelItem[] = [];
	if (page === "Harness") {
		const ids = new Set(research.harness.map(episode => episode.id));
		for (const episode of research.harness) {
			const key = `harness:${episode.id}`;
			rows.push({ id: key, parent: episode.parent && episode.parent !== episode.id && ids.has(episode.parent) ? `harness:${episode.parent}` : undefined,
				label: episode.id, subtitle: `${term(episode.state)} · ${episode.family} · ${episode.cue}`,
				initialOpen: !episode.parent, timeline: episode.transfer ? `id:${episode.transfer.event}` : `link:${episode.id}`,
				detail: [block(tr`Harness² episode ${episode.id}`, [
					...(episode.parent ? [tr`Previous round ${episode.parent}`] : []),
					...(episode.source ? [tr`Experience source ${episode.source}`] : []),
					...(episode.transfer ? [tr`Transfer registration ${episode.transfer.source} · ledger event ${episode.transfer.event}`] : []),
					...episode.acquisitions.map(ref => `${ref.id}@${ref.version}`),
				])] });
			for (const arm of episode.arms) rows.push({ id: `${key}:${arm.lane}`, parent: key, task: arm.task,
				label: `${term(arm.lane)} · ${arm.component}`, subtitle: `${arm.task} · ${term(arm.state)}`, timeline: `task:${arm.task}`,
				detail: [block(arm.task, arm.reviews.map(review => `${term(review.kind)} · #${review.revision ?? missing}`))] });
		}
	} else {
		const questions = new Set(research.questions.map(question => question.id));
		for (const question of research.questions) {
			const key = `question:${question.id}`;
			rows.push({ id: key, parent: question.parent && question.parent !== question.id && questions.has(question.parent) ? `question:${question.parent}` : undefined,
				label: question.id, subtitle: question.prompt, initialOpen: !question.parent,
				detail: [block(question.id, [question.prompt ?? missing, question.scope ?? missing,
					...(question.parent ? [tr`Earlier question ${question.parent}`] : [])])] });
			for (const item of question.hypotheses) rows.push({ id: `${key}:hypothesis:${item.id}`, parent: key, label: item.id, subtitle: item.mechanism,
				detail: [block(item.id, [item.mechanism, item.conditions, item.falsifier].filter((text): text is string => Boolean(text)))] });
		}
		const experiments = new Map(research.experiments.map(experiment => [experiment.id, experiment]));
		for (const experiment of research.experiments) {
			const prior = experiment.parent ? experiments.get(experiment.parent) : undefined;
			const parent = prior && prior !== experiment && prior.question === experiment.question ? `experiment:${prior.id}`
				: questions.has(experiment.question) ? `question:${experiment.question}` : undefined;
			rows.push({ id: `experiment:${experiment.id}`, parent, label: experiment.id,
				subtitle: [experiment.mode && term(experiment.mode), term(experiment.state), term(experiment.assessment)].filter(Boolean).join(" · "), task: experiment.task, timeline: `task:${experiment.task}`,
				detail: [block(experiment.id, [experiment.task, term(experiment.assessment),
					...(experiment.mode ? [term(experiment.mode)] : []),
					...(experiment.design ? [tr`Shared design preregistered ${experiment.design.id}@${experiment.design.version}`] : []),
					...experiment.reviews.map(review => `${term(review.kind)} · #${review.revision ?? missing}`)])] });
		}
	}
	return { sections, rows, empty: language() === "en" ? "No scoped research records" : "当前范围内暂无科研记录",
		hint: page === "Harness" ? "Harness²" : tr("Scientific Discovery"), stacked: true };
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

export function intelligenceSections(page: Page, sources: IntelligenceSources, events: readonly Observation[], _now: number): Section[] {
	const research = sources.research?.state === "ready" ? sources.research.value : undefined;
	return pageEvidence(page, research, events);
}
