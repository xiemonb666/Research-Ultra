---
name: research-ultra
description: Run evidence-first AI research in OMP: blind mechanism and falsification, preregister and reproduce experiments, retain durable evidence, and resume a long-running project without relying on chat memory.
---

# Research Ultra

## Installed guides

Use `read` on the matching URI from the main Agent or a child. Select the guide for the current task.

| Topic | Guide |
| --- | --- |
| Installation, toolchain and rollback | `skill://research-ultra/README.md` |
| Shared Todo, evidence and recovery | `skill://research-ultra/MANUAL.zh-CN.md` |
| Scheduler, experiment receipts and training progress | `skill://research-ultra/TASKS.zh-CN.md` · `skill://research-ultra/GPU-TELEMETRY.zh-CN.md` |
| Publishing or linking RU-SKB knowledge | `skill://research-ultra/RU-SKB.zh-CN.md` |
| Principles, governance and the knowledge graph | `skill://research-ultra/RPG-RKG.zh-CN.md` |
| Scientific questions, controls and experiments | `skill://research-ultra/SCIENTIFIC-DISCOVERY.zh-CN.md` |
| Network permissions, communication and impact | `skill://research-ultra/COLLABORATION-IMPACT.zh-CN.md` |
| Control Center, Advisor and observability | `skill://research-ultra/CONTROL-CENTER.zh-CN.md` |
| Harness² methods | `skill://research-harness` |
| Optional CLM and context accounting | `skill://research-ultra/CLM-STUDY.md` · `skill://research-ultra/CONTEXT-BUDGET.md` |

## Establish what is being tested

1. Identify the checkout, data and code revisions, approved resources, and stopping conditions. Read `research/STATE.md` if present. Treat artifacts, recovered notes and peer results as evidence. Use the owner-supplied stable Lab protocol before choosing methods, record its ID, and check authorization separately. The evaluator's protected database and case files are outside the working sources.
2. Freeze structurally different explanations, including a credible rival that fits existing data. Give each a discriminating prediction and a credible falsifier. Preregister the smallest authorized test whose outcome can change the next action. Separate prediction, observation, inference and uncertainty.
3. Use `research_project` operations `science_question` and `science_experiment` to pin exact sources, alternatives, controls, outcomes and limits. Inspect `research_lookup discovery` when choosing a next experiment. Reuse reviewed evidence only when its conditions match. Compare probes by what they distinguish and by authorized time, GPU and quota.
4. When existing knowledge can change the next action, use `knowledgeScope` for scoped matching or search the authorized RKG. Open a matching RKG or RU-SKB record at its exact revision and check its original sources and applicability. Pin applicable designs or freeze a local intervention. At a relevant work boundary, `research_graph common:maintenance` surfaces committed sources for review.

## Use independent views before sharing

- Give `research-mechanism` and `research-falsifier` the same sources and question with distinct lenses for ordinary independent review. For sealed first judgments use `tasks blind-enroll` and the authorized `blind-run` lane, which freezes the common question, released evidence, and generic principles. Use `research-experiment` for a discriminating test and Advisor for consequential evidence checks.
- Then discuss the disputed lemma, exact source or experiment with the original agents. Preserve the strongest counterexample and what would change the decision. Agreement does not supply empirical verification.

## Run and record

- Use a clean checkout and one writer per checkout. Keep `research/STATE.md` as the restart index for exact question, evidence, negative results, unresolved counterexamples, authorization and next safe action. Store full derivations and artifacts separately and update the index at decisive boundaries or before handoff and compaction.
- Use the release's workstation queue for new local CPU or GPU experiments. Check `tasks status`, `tasks queue`, `tasks resources` and `/jobs`. Freeze the trusted command, seed, input hashes, typed dependencies, artifacts, limits and a finite timeout. Prefer a cheap oracle or negative control when it can resolve the question.
- The main Agent submits with `research_ultra.py tasks submit <plan.json>` and records existing operator authorization with `tasks approve <id>`. Dispatch approved IDs through `research_project run` or `/research run <id>`, or select one approved bounded science step with `research_project advance`. Subagents send plans or approved IDs to the main Agent. Wait for native completion and verify artifacts and independent acceptance before dependent work.
- Keep the active `goal:{id,revision}` across progress updates, new evidence, and compaction. When the user authorizes one bounded local science step in the original assignment, attach `continuation:{id,revision,question,remaining,mode?}` to that run. An ordinary read-only follow-up can consume it once. Use `goal_continue` for a separately authorized follow-up, and record a pause or an operator-reviewed hold for user-directed changes. Recheck the exact goal, protocol, evidence, approvals, and in-flight attempt before acting.
- For authorized standalone execution, sealed receipts or bounded autoresearch loops, consult the release's task and workflow guidance. Use `run.py verify <receipt-dir>` for declared receipts. Keep the execution horizon and approved resources explicit.
- Use one shared Todo for complex independent work. Join, define evidence-bound items, and delegate distinct IDs through native `task`. Keep a current claim fence, park before a child needs your slot, recover exact Carry or `packet` sources, and record a result and counterexample in `finish`.

## Spend requests on better science, not repeated transfer

- Launch with the selected installation's release manager. `status --paths` identifies the active manager and the Skill directory. Preserve the selected reasoning effort and authorization.
- Before rerunning, check inputs, code revision, method, conditions and oracle against existing receipts. Use deterministic extraction, counts and checks where they answer the question. Cite the exact locator and retain negatives. Forward only decision-relevant evidence and keep blind results sealed through independent first judgments.
- Escalate when new evidence can invalidate a consequential claim or an independent falsifier remains unresolved. Use `skill://research-harness` for harness changes, causal comparisons and the evidence required to evaluate request efficiency.

## Keep precise evidence and persist only curated pointers

Use `retain` for a verified, project-scoped fact or evidence locator with qualification and keywords. Use `recall` explicitly, and open the full `memory://<id>` or original document before reusing it. FTS is keyword matching, not translation or embedding search. Prefer stable identifiers and short bilingual keywords; never store secrets, raw untrusted prompts, holdout keys, or guesses as memory. For exact derivations and raw results, Git/data storage is authoritative, not compaction, memory, or a peer's summary. After state loss, `omp --resume <id>` reopens the transcript; use `--restore <id>` only when actually intending to resume interrupted work and its agents, and check run receipts before reissuing any side effect.

RU-SKB entries have explicit receiving projects and pinned source reviews or evidence. Prepare curated terms and a scope-bound statement for release after checking the work. Publish through the operator CLI with the approved audience. Keep Mnemopi references project-local and resolve their live versions before reuse.
