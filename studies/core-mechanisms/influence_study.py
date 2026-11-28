"""Execute independent model recipes and review the resulting public OLS artifacts."""

import argparse
from fractions import Fraction
import json
from pathlib import Path
import shutil
import sys

from influence_worker import STABLE, compile_score

ROOT = Path(__file__).resolve().parents[2]
PUBLIC = ROOT / "studies/online-context"
sys.path[:0] = [str(ROOT / "assets/agent/research-ultra"), str(PUBLIC)]
from evidence import fit as refit
from harness_trials import Trials
from research_project import Project
from scientific_discovery import AXES, Discovery
from task_protocol import Store, attest, fingerprint, json_text, require, sha256
from tasks import Scheduler, host_authority

BUDGET = {"seconds": 10, "quota": 0, "gpu_seconds": 0}
LIMITS = {"cpu": 2, "ram_mib": 256}
RECIPE_WORKER = Path(__file__).with_name("influence_worker.py")
LANES = ("reference", "invariant", "domain", "composition")


def emit(path, payload):
    with path.open("x", encoding="ascii", newline="\n") as stream:
        stream.write(json_text(payload) + "\n")


def proposal(path, role):
    data = json.loads(path.read_bytes())
    require(data["role"] == role and data["receipt"]["status"] == "completed", "the independent proposal is incomplete")
    require(data["runtime"]["effort_requested"] == "max" and data["runtime"]["model_provider"] == "pixel",
            "expected a completed Pixel MAX proposal")
    answer = json.loads(data["answer"])
    keys = {"prediction", "falsifier"}
    require(all(isinstance(answer.get(k), str) and 0 < len(answer[k]) <= 1000 for k in keys),
            "record a prediction and an independent falsifier")
    if role == "sol":
        require(answer.keys() == keys | {"expr"}, "unexpected ranking recipe fields")
        compile_score(answer["expr"])
        require(answer["expr"] != STABLE, "the proposal must change the ranking")
    else:
        require(answer.keys() == keys | {"kernel", "min_distinct_x", "min_rows", "check_leverage"}, "unexpected kernel recipe fields")
        require(answer["kernel"] == "leverage" and type(answer["min_distinct_x"]) is int and answer["min_distinct_x"] == 3
                and type(answer["min_rows"]) is int and answer["min_rows"] == 4 and answer["check_leverage"] is True,
                "the kernel must use exact leverage with both rank and residual degrees of freedom guards")
    return answer


def published_rows(source):
    lines = source.read_text(encoding="ascii").splitlines()
    header = next(i for i, line in enumerate(lines) if line.startswith("Data: y x"))
    return [[i, *line.split()[:2]] for i, line in enumerate(lines[header + 1:], start=1)]


def oracle(rows):
    """Independent full enumeration using the published exact refit implementation."""
    points = [(Fraction(y), Fraction(x)) for _, y, x in rows]

    def fit(sample):
        response, predictor = zip(*sample, strict=True)
        columns = ([Fraction(1)] * len(predictor), predictor, tuple(x*x for x in predictor))
        return tuple(refit(response, columns[:width])[1] for width in (2, 3))

    deletions = {}
    for i, (row, _, _) in enumerate(rows):
        retained = points[:i] + points[i+1:]
        if len(retained) >= 4 and len({x for _, x in retained}) >= 3:
            deletions[row] = fit(retained)
    return (fit(points) if deletions else None), deletions


def verdict(observed, full, deleted, *, kernel):
    if not deleted:
        require(observed == {"row": None, "factorizations": 0}, "rank-loss or degrees-of-freedom control dispatched an ineligible row")
        return {"row": None, "outcome": "no-row", "regret": None, "factorizations": 0}
    row = observed["row"]
    require(type(row) is int and row in deleted and tuple(map(Fraction, observed["full"])) == full
            and tuple(map(Fraction, observed["deleted"])) == deleted[row], "actual row or exact SSE failed independent refits")
    require(observed["factorizations"] == (4 if kernel == "direct" else 2), "factorization count differs from frozen recipe")
    full_gain = full[0] - full[1]
    contributions = {i: full_gain - (a-b) for i, (a, b) in deleted.items()}
    best = max(contributions, key=lambda i: (contributions[i], -i))
    return {"outcome": "best" if row == best else "other", "row": row, "best": best,
            "regret": str(contributions[best] - contributions[row]), "regret_approx": float(contributions[best] - contributions[row]),
            "factorizations": observed["factorizations"]}

def execute(root, proposals):
    sol, astra = proposals
    results = {}
    for family in ("filip", "longley", "rank-control"):
        workspace = root / family
        workspace.mkdir()
        if family == "rank-control":
            rows = [[1, "0", "0"], [2, "2", "0"], [3, "3", "1"], [4, "5", "1"], [5, "7", "2"]]
        else:
            source = PUBLIC / (family + ".txt")
            rows = published_rows(source)
        # Reverse delivery order on the second public acquisition, keeping source row IDs.
        if family == "longley":
            rows.reverse()
        data = workspace / "rows.json"
        emit(data, rows)
        full, deleted = oracle(rows)
        emit(root / f"{family}-oracle.json", {"input_sha256": sha256(data), "full": full and list(map(str, full)),
             "deletions": {i: list(map(str, sse)) for i, sse in deleted.items()}})
        shutil.copyfile(RECIPE_WORKER, workspace / RECIPE_WORKER.name)
        commands, recipes = [], {}
        for lane in LANES:
            expr = sol["expr"] if lane in ("domain", "composition") else STABLE
            kernel = astra["kernel"] if lane in ("invariant", "composition") else "direct"
            recipes[lane] = {"expr": expr, "kernel": kernel}
            name = f"{lane}.json"
            emit(workspace / name, recipes[lane])
            commands.append({"id": lane, "argv": [sys.executable, "-IB", RECIPE_WORKER.name, data.name, name, f"{lane}.out"],
                             "timeout": 5, "resources": {"cpu": 1, "ram_mib": 128}, "artifacts": [f"{lane}.out"],
                             "inputs": {file: sha256(workspace / file) for file in (RECIPE_WORKER.name, data.name, name)},
                             "deps": [{"task": l, "require": "acceptance"} for l in ("invariant", "domain")] if lane == "composition" else []})
        with Store(workspace, create=True) as store:
            store.submit({"schema": 1, "limits": LIMITS, "tasks": commands})
            with store.tx():
                evidence = Project(store, setup=True).evidence
                evidence.publish({"id": "rows", "expected": 0, "path": data.name, "sha256": sha256(data), "lines": [1, 1],
                                  "subject": "nested polynomial OLS rows", "unit": "response and predictor", "acquisition": family, "category": "observation"})
                trials, science = Trials(store), Discovery(store)
                refs = [["rows", 1]]
                trials.admit({"id": "audit", "family": family, "cue": "ols-influence", "context": "nested degree one and two",
                              "reference": "reference", "component": "stable", "acquisitions": refs})
                science.question({"id": "influence", "question": "Does marginal residual ordering identify the maximally influential eligible row?",
                                  "scope": "squared response, fixed nested column spaces and source row identities",
                                  "hypotheses": [{"id": "marginal", "mechanism": "marginal ordering is sufficient", "conditions": "exact arithmetic",
                                                  "falsifier": "independent enumeration finds a better eligible row"},
                                                 {"id": "conditioned", "mechanism": "leverage can change the first row", "conditions": "heterogeneous leverage",
                                                  "falsifier": "rank-aware ordering does not match independent exact refits"}]})
                protocols = {}
                for lane in LANES:
                    unchanged_ranking = lane in ("reference", "invariant")
                    protocols[lane] = science.experiment({"id": lane, "question": "influence", "task": lane, "evidence": refs,
                       "intervention": f"execute and review {lane} with frozen row IDs", "stop": "once per registered recipe", "upper": BUDGET,
                       "controls": {"positive": "exact nested SSE from independent refits", "negative": "leave rank or residual degrees of freedom unchanged"},
                       "outcomes": ["best", "other", "no-row"], "predictions": {
                           "marginal": ["best", "no-row"], "conditioned": ["best", "other", "no-row"] if unchanged_ranking else ["best", "no-row"]}})["protocol"]

            def run(*names):
                store.approve(names)
                with host_authority() as marker:
                    result = Scheduler(store, marker, "critical", 0, list(names)).run()
                require(result["targets"] == dict.fromkeys(names, "succeeded"), f"incomplete worker wave: {result['targets']}")

            def review(lane):
                artifact = f"{lane}.out"
                seen = json.loads((workspace / artifact).read_bytes())
                checked = verdict(seen, full, deleted, kernel=recipes[lane]["kernel"])
                if lane == "invariant":
                    require(checked["row"] == arms["reference"]["row"], "kernel-only change selected a different row")
                if lane in ("domain", "composition"):
                    require(checked["outcome"] in ("best", "no-row"), "the proposed ordering missed the oracle row")
                event, = store.db.execute("SELECT seq FROM events WHERE task=? AND name='spawned'", (lane,)).fetchall()
                proof = f"{lane}.proof"
                emit(workspace / proof, {"protocol": protocols[lane], "outcome": checked["outcome"], "evidence": refs,
                     "note": f"Independent refit and row identity verified, candidate regret {checked['regret_approx'] if 'regret_approx' in checked else 'unavailable'}",
                     "checks": {axis: {"passed": True, "witness": artifact, "observation": "Exact refits and row-ID oracle checked"} for axis in AXES}})
                attest(store, lane, "acceptance", proof)
                arms[lane] = {**checked, "spawn": event[0], "artifact_sha256": sha256(workspace / artifact)}

            arms = {}
            run("reference")
            review("reference")
            rationale = {"invariant": astra["prediction"], "domain": sol["prediction"], "composition": "Combine the exact ordering and leverage-based audit."}
            for group in (("invariant", "domain"), ("composition",)):
                with store.tx():
                    for lane in group:
                        trials.stage({"episode": "audit", "lane": lane, "task": lane, "component": lane,
                                      "rationale": rationale[lane]})
                run(*group)
                for lane in group:
                    review(lane)
            result = trials.inspect("audit")
            require(result["state"] == "both_reference_and_composition_accepted", "the composition review is incomplete")
            frontier = science.status({"question": "influence", "remaining": BUDGET})["frontier"]
            require(frontier is not None, "reviewed science outcomes are missing")
            results[family] = {"input_sha256": sha256(data), "oracle_sha256": sha256(root / f"{family}-oracle.json"),
                               "arms": arms, "remaining_hypotheses": frontier["remaining_hypotheses"],
                               "ineligible_rows": sorted({row[0] for row in rows} - deleted.keys()),
                               "composition_support": result["arms"]["composition"]["supported_by"]}
    return results


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("sol", type=Path)
    parser.add_argument("astra", type=Path)
    args = parser.parse_args()
    proposals = [proposal(path, role) for path, role in ((args.sol, "sol"), (args.astra, "astra"))]
    root = args.output.resolve()
    root.mkdir()
    emit(root / "bindings.json", {"worker_sha256": sha256(RECIPE_WORKER), "grader_sha256": sha256(Path(__file__)),
         "oracle_code_sha256": sha256(PUBLIC / "evidence.py"), "sol_receipt_sha256": sha256(args.sol),
         "astra_receipt_sha256": sha256(args.astra), "recipes_sha256": fingerprint(proposals)})
    outcomes = execute(root, proposals)
    emit(root / "summary.json", outcomes)
    for family, report in outcomes.items():
        print(json_text({"family": family, "rows": {key: value["row"] for key, value in report["arms"].items()},
                         "regret": [value.get("regret_approx") for value in report["arms"].values()],
                         "factorizations": [value["factorizations"] for value in report["arms"].values()]}))


if __name__ == "__main__":
    main()
