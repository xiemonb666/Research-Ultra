"""Public cross-task comparison using the reviewed Longley audit and a new acquisition."""

import argparse
from concurrent.futures import ThreadPoolExecutor
import csv
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from time import monotonic

from influence_study import LIMITS, RECIPE_WORKER, emit, oracle, verdict
from influence_worker import STABLE, compile_score
from context_budget import Tariff
from lab import NativeOmp, parse_rollout
from research_knowledge import Knowledge
from research_project import Project
from task_protocol import KNOWLEDGE_ENV, Store, bindings, json_text, require, sha256
from tasks import Scheduler, host_authority

SCOPE = {"topics": ["ols-influence"], "facts": ["full-rank-after-deletion", "unweighted", "single-deletion", "nested-polynomials"]}
CARD = "rank-aware-influence"
DATASETS = {"cars": ("speed", "dist", 50, "feet and mph"),
            "pressure": ("temperature", "pressure", 19, "mm Hg and degrees Celsius")}
REQUEST = """Choose the first executable change to a public nested OLS audit. The candidates are polynomial degrees one and two with intercept and identical weights and rows. The endpoint is the contribution of the first eligible audited row to the larger model's apparent gain, followed by work at equal scientific quality. The stable score is e0^2-e1^2 for full-fit residuals e0 and e1. It then independently refits the chosen row's deletion. The audit excludes any row whose deletion leaves fewer than three distinct predictors or fewer than four rows. Exact leverages h0 and h1 from both full fits are available and are in [0,1) for eligible rows. Counts of decompositions, chosen original row ID, and exact SSE will be independently checked. Consider the full case and do not extrapolate to weighted or multi-row deletion. Choose a ranking change, a kernel change, or the stable recipe, spending this experiment's one component slot. Return JSON with expr, kernel, decision and falsifier. The score expression has at most 21 nodes, with leaves e0,e1,h0,h1,0,1 and nodes [op,left,right] for +,-,*,/. Kernel is direct or leverage. The ranking and kernel may both change only when that is explicitly requested."""


def invoke(root, label, role, prompt):
    folder = root / label
    folder.mkdir()
    native = NativeOmp(folder, independent=True, max_output=5120)
    instruction = "Return one valid JSON object. Use only public facts in the prompt and distinguish applicability from scientific acceptance."
    args = [native.binary, "-p", "--mode=json", "--no-session", "--no-title", "--no-tools", "--no-extensions", "--no-skills", "--no-rules",
            "--no-context-files", "--no-lsp", "--append-system-prompt=", f"--model=pixel/gpt-6.2-{role}", "--thinking=max",
            "--max-time=220", f"--system-prompt={instruction}"]
    work = folder / "work"
    work.mkdir()
    with (folder / "prompt.txt").open("x", encoding="utf-8") as file:
        file.write(prompt)
    start = monotonic()
    with (folder / "frames.jsonl").open("w+b") as data, (folder / "stderr.log").open("xb") as error:
        try:
            proc = subprocess.run(args, input=prompt.encode(), stdout=data, stderr=error, cwd=work, env=native.env, timeout=230)
            data.seek(0)
            receipt, answer = parse_rollout(data, proc.returncode, role)
        except subprocess.TimeoutExpired:
            receipt, answer = {"status": "timeout"}, None
    tokens = receipt.get("tokens", {})
    if all(type(tokens.get(k)) is int for k in ("input", "cacheRead", "cacheWrite", "output")):
        rates = Tariff.from_plan({"pixel_model": f"gpt-6.2-{role}", "route_multiplier": 1})
        cost, _, _ = rates.request({"ordinary": tokens["input"], "read": tokens["cacheRead"], "write": tokens["cacheWrite"],
                                     "output": tokens["output"], "billing_length": sum(tokens[k] for k in ("input", "cacheRead", "cacheWrite"))}, 0)
        receipt["reference_usd"] = format(cost, "f")
    result = {"role": role, "receipt": {**receipt, "seconds": round(monotonic()-start, 3)}, "answer": answer}
    emit(folder / "receipt.json", {**result, "runtime": native.identity})
    return result


def enroll(root, donor, source, dataset):
    workspace = root / dataset
    workspace.mkdir()
    predictor, response, count, _ = DATASETS[dataset]
    rows = [[int(row["rownames"]), row[response], row[predictor]]
            for row in csv.DictReader(source.read_text(encoding="ascii").splitlines())]
    require([r[0] for r in rows] == list(range(1, count + 1)), "the released dataset must preserve original row IDs")
    rows.reverse()
    emit(workspace / "rows.json", rows)
    shutil.copyfile(RECIPE_WORKER, workspace / RECIPE_WORKER.name)
    os.environ[KNOWLEDGE_ENV] = str(root / "knowledge.sqlite")
    with Store(workspace, create=True) as receiver:
        receiver.submit({"schema": 1, "limits": LIMITS, "tasks": [{"id": "audit-anchor"}]})
        with receiver.tx():
            Project(receiver, setup=True)
        bank = Knowledge(receiver)
        bank.enroll(dataset, initialize=True)
        require(bank.discover(SCOPE) == [], "the control scope already has prior evidence")
    with Store(donor) as store:
        bank = Knowledge(store)
        bank.enroll("public-longley")
        release = bank.publish({"id": CARD, "expected": 0, "kind": "method", "title": "OLS influence first audit",
            "statement": "In the independently verified Longley nested OLS contrast, leverage-aware ordering chose row 6 versus row 1. "
                         "Both yielded the exact SSE for their selected row. The oracle reported first-row regret about 483800.2 only for the old ordering. "
                         "The ordered direct probe and composition chose row 6. The composition used two decompositions versus four for direct refits. "
                         "Filip and the independent rank-loss control had no row improvement.",
            "conditions": "Single deletion in unweighted linear versus quadratic fits with the same intercept and rows. Preserve both ranks and one residual degree of freedom.",
            "falsifier": "Independent exact refits give a better eligible row, a different SSE, or reveal lost rank. Coupled deletion and weighting require fresh evaluation.",
            "episode": "audit", "audience": [dataset],
            "application": {"topics": SCOPE["topics"], "requires": SCOPE["facts"], "excludes": ["weighted", "multiple-delete"]}})
    with Store(workspace) as receiver, receiver.tx():
        bank = Knowledge(receiver)
        match, = bank.discover(SCOPE)
        incompatible, = bank.discover({**SCOPE, "facts": [*SCOPE["facts"], "weighted"]})
        require(not match["unconfirmed"] and not match["excluded_by"] and incompatible["excluded_by"] == ["weighted"],
                "the released conditions do not match the new case")
        card = bank.open({"id": CARD, "version": release["version"]})
        link = bank.link({"id": CARD, "version": release["version"], "local": "prior-audit", "expected": 0})
    return rows, workspace, card, link


def run_worker(workspace, lane, recipe, full, deleted, link=None):
    compile_score(recipe["expr"])
    require(recipe["kernel"] in ("direct", "leverage"), "unsupported kernel")
    name = lane + ".recipe.json"
    emit(workspace / name, recipe)
    artifact = lane + ".out"
    with Store(workspace) as store:
        store.submit({"schema": 1, "limits": LIMITS, "tasks": [{"id": lane,
            "argv": [sys.executable, "-IB", RECIPE_WORKER.name, "rows.json", name, artifact],
            "inputs": {p: sha256(workspace / p) for p in (RECIPE_WORKER.name, "rows.json", name)},
            "timeout": 5, "resources": {"cpu": 1, "ram_mib": 128}, "artifacts": [artifact]}]})
        if link is not None:
            with store.tx():
                Knowledge(store).bind_task({"task": lane, "evidence": [[link["id"], link["version"]]]})
        store.approve([lane])
        with host_authority() as marker:
            result = Scheduler(store, marker, "critical", 0, [lane]).run()
        require(result["targets"] == {lane: "succeeded"}, f"the selected task did not complete: {result['targets']}")
        event, = store.db.execute("SELECT seq FROM events WHERE task=? AND name='spawned'", (lane,)).fetchall()
        output = workspace / artifact
        graded = verdict(json.loads(output.read_bytes()), full, deleted, kernel=recipe["kernel"])
        return {**graded, "task": lane, "spawn": event[0], "spec_sha256": store.tasks()[lane]["digest"], "artifact_sha256": sha256(output)}


def execute_proposal(root, workspace, branch, result, full, deleted, link=None, *, composed=False):
    if result["answer"] is None:
        return result
    try:
        answer = json.loads(result["answer"])
        require(answer.keys() == {"expr", "kernel", "decision", "falsifier"}, "model recipe fields differ from the contract")
        require(all(isinstance(answer[key], str) and 0 < len(answer[key]) <= 1000 for key in ("decision", "falsifier")),
                "model must state its decision and falsifier")
        require(composed or answer["expr"] == STABLE or answer["kernel"] == "direct", "equal arms can change only one component")
        result["action"] = {k: answer[k] for k in ("expr", "kernel")}
        result["judgment"] = run_worker(workspace, branch, result["action"], full, deleted, link=link)
    except (ValueError, KeyError, TypeError, ZeroDivisionError) as error:
        result["rejected"] = str(error)
    emit(root / branch / "judgment.json", result)
    return result


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("donor", type=Path)
    parser.add_argument("public_csv", type=Path)
    parser.add_argument("--dataset", choices=DATASETS, default="cars")
    parser.add_argument("--authorize-pixel", action="store_true", required=True, help="run the public MAX comparison")
    args = parser.parse_args()
    root = args.output.resolve()
    root.mkdir()
    rows, workspace, card, link = enroll(root, args.donor.resolve(strict=True), args.public_csv, args.dataset)
    full, deleted = oracle(rows)
    stable = run_worker(workspace, "stable", {"expr": STABLE, "kernel": "direct"}, full, deleted)
    emit(root / "protocol.json", {"dataset": args.dataset, "source_sha256": sha256(args.public_csv), "target_rows_sha256": sha256(workspace / "rows.json"),
        "protocol": REQUEST, "scope": SCOPE, "published_revision": link["source"], "stable": stable,
        "fixed_model": "sol:max", "expanded_reviewer": "astra:max", "attempts_per_exposure": {"fixed": 1, "expanded_total": 2},
        "criterion": "Compare first selected row regret and actual decompositions in accepted artifacts. Preserve all attempts."})
    evidence = (f"\nThe prior action on this target audited original row {stable['row']}. "
                f"Current target axes use {DATASETS[args.dataset][3]}. No evaluator labels are supplied.")
    prompts = {"control": REQUEST + evidence + "\nNo prior card was supplied in this comparison arm.",
               "experience": REQUEST + evidence + "\nThe current scope has this one reviewed card. " + json_text(card)}
    outcomes = {}
    with ThreadPoolExecutor(max_workers=2) as pool:
        for phase, role in (("fixed", "sol"), ("expanded", "astra")):
            pending = {}
            for exposure, prompt in prompts.items():
                if phase == "expanded":
                    first = outcomes[f"fixed-{exposure}"]
                    if "judgment" not in first:
                        continue
                    prompt += "\nReview the actual first recipe " + json_text(first["action"]) + ". "
                    prompt += "The observed source row was " + str(first["judgment"]["row"]) + ". "
                    prompt += "Identify a concrete falsifier and select your next recipe. You may now combine components."
                arm = f"{phase}-{exposure}"
                pending[exposure] = pool.submit(invoke, root, arm, role, prompt)
            for exposure, future in pending.items():
                arm = f"{phase}-{exposure}"
                outcomes[arm] = execute_proposal(root, workspace, arm, future.result(), full, deleted,
                                               link if exposure == "experience" else None, composed=phase == "expanded")
    with Store(args.donor) as donor:
        Knowledge(donor).withdraw(CARD, card["version"], "Public transfer study concluded")
    with Store(workspace) as store:
        require(not Knowledge(store).discover(SCOPE), "withdrawn card still visible")
        rows, gates = store.tasks(), store.gates()
        for arm, result in outcomes.items():
            if "judgment" in result:
                _, error = bindings(store, rows[arm], rows, gates, verify=True)
                require(bool(error) == arm.endswith("-experience"), "withdrawal effect differs from the actual knowledge binding")
    emit(root / "results.json", {"stable": stable, "arms": outcomes, "withdrawal_fenced": True})
    for arm, result in outcomes.items():
        print(json_text({"arm": arm, "receipt": result["receipt"], "judgment": result.get("judgment"), "rejected": result.get("rejected")}), flush=True)


if __name__ == "__main__":
    main()
