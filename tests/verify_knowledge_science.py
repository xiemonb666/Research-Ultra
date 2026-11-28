"""Equal-budget transfer of a diagnostic from NIST Longley to NIST Filip, without a model route."""

import json
import os
from fractions import Fraction
from pathlib import Path
import shutil
import sys
from tempfile import TemporaryDirectory
from time import perf_counter_ns, process_time_ns

ROOT = Path(__file__).resolve().parents[1]
PUBLIC = ROOT / "studies/online-context"
ROWS = (0, 40, 81)


def refits(y, x, fit):
    columns = tuple(zip(*x, strict=True))
    _, initial = fit(y, columns)
    removed = {}
    for i in ROWS:
        _, removed[i] = fit(y[:i] + y[i + 1:], tuple(col[:i] + col[i + 1:] for col in columns))
    return initial, removed


def leverage_update(y, x, rows=ROWS):
    columns = tuple(zip(*x, strict=True))
    width = len(columns)
    system = [[sum(a * b for a, b in zip(col, other, strict=True)) for other in columns]
              + [sum(a * b for a, b in zip(col, y, strict=True))]
              + [Fraction(j == k) for k in range(width)] for j, col in enumerate(columns)]
    for j in range(width):
        pivot = system[j][j]
        assert pivot > 0, "full column rank required"
        system[j] = [v / pivot for v in system[j]]
        for i in range(width):
            if i != j:
                multiple = system[i][j]
                system[i] = [a - multiple * b for a, b in zip(system[i], system[j], strict=True)]
    beta = [row[width] for row in system]
    residual = [value - sum(a * b for a, b in zip(row, beta, strict=True)) for row, value in zip(x, y, strict=True)]
    initial = sum(e * e for e in residual)
    precision = [row[width + 1:] for row in system]
    removed = {}
    for i in rows:
        row = x[i]
        h = sum(a * sum(b * c for b, c in zip(coefficients, row, strict=True))
                for a, coefficients in zip(row, precision, strict=True))
        assert 0 <= h < 1
        removed[i] = initial - residual[i] ** 2 / (1 - h)
    return initial, removed


def choose_method(predictors, width, rows, has_relevant_prior):
    # For a Vandermonde design, rank is min(width, number of distinct x values).
    counts = {}
    for value in predictors:
        counts[value] = counts.get(value, 0) + 1
    if has_relevant_prior and all(len(counts) - (counts[predictors[i]] == 1) >= width for i in rows):
        return "leverage-update"
    return "direct-refit"


def rank_loss_control(fit):
    # The last deletion drops the rank. Fit the same column space by using the
    # single identifiable constant when the retained x values are identical.
    x = (Fraction(0), Fraction(0), Fraction(1))
    y = tuple(map(Fraction, (0, 2, 3)))
    design = tuple((Fraction(1), point) for point in x)
    decisions, outcomes = [], []
    for experience in (False, True):
        method = choose_method(x, 2, (2,), experience)
        decisions.append(method)
        if method == "leverage-update":
            _, actual = leverage_update(y, design, (2,))
            outcomes.append(actual[2])
        else:
            _, actual = fit(y[:2], ([Fraction(1)] * 2,))
            outcomes.append(actual)
    assert outcomes == [2, 2], outcomes
    _, baseline = leverage_update(y, design, (0, 1))
    assert baseline == {0: 0, 1: 0}, baseline
    try:
        leverage_update(y, design, (2,))
    except AssertionError:
        pass
    else:
        raise AssertionError("an unguarded leverage update survived rank loss")
    return {"chosen_operations": decisions, "deleted_row": 3, "rank_before_after": [2, 1], "sse": str(outcomes[0])}


def workload(mode):
    if mode not in ("direct-refit", "leverage-update"):
        raise ValueError("unknown diagnostic method")
    from public_evaluator import fit
    lines = Path("filip.txt").read_text(encoding="ascii").splitlines()
    y, x = zip(*(tuple(map(Fraction, line.split())) for line in lines[lines.index("Data: y x") + 1:] if line), strict=True)
    assert len(y) == 82
    design = tuple(tuple((value + 6) ** degree for degree in range(11)) for value in x)
    started = process_time_ns()
    full, deleted = leverage_update(y, design) if mode == "leverage-update" else refits(y, design, fit)
    cpu_ms = (process_time_ns() - started) / 1e6
    Path("result.json").write_text(json.dumps({"full_sse": str(full), "removed_sse": {i + 1: str(v) for i, v in deleted.items()},
                                              "cpu_ms": cpu_ms}), encoding="ascii")


def verify(directory):
    sys.path.insert(0, str(ROOT / "assets/agent/research-ultra"))
    import research_knowledge
    from research_project import Project
    from task_protocol import Store, attest, json_text, sha256
    from tasks import Scheduler
    from runpy import run_path

    assert not sys.flags.optimize
    prior = ROOT / "studies/native-rollover"
    receipt = json.loads((prior / "RESULTS.json").read_bytes())
    evaluator = run_path(str(prior / "evidence.py"), run_name="longley_oracle")
    oracle = directory / "independent"
    oracle.mkdir()
    evaluator["prepare"](oracle)
    expected = json.loads((oracle / "oracle.json").read_bytes())
    assert all(evaluator["grade"](arm["answer"], expected)["accepted"] for arm in receipt["arms"].values())
    assert not evaluator["grade"]({**receipt["arms"]["append"]["answer"], "omitted_year": 1961}, expected)["accepted"]

    os.environ["OMP_RU_KNOWLEDGE_DB"] = str(directory / "knowledge.sqlite")
    donor, baseline, target = [directory / name for name in ("longley", "project-only", "shared-knowledge")]
    limits = {"cpu": 1, "ram_mib": 128}
    for name, folder in (("longley", donor), ("project-only", baseline), ("shared-knowledge", target)):
        folder.mkdir()
        with Store(folder, create=True) as store:
            store.submit({"schema": 1, "limits": limits, "tasks": [{"id": "registered"}]})
            with store.tx():
                Project(store, setup=True)
            research_knowledge.Knowledge(store).enroll(name)
    source = donor / "regraded.json"
    source.write_text(json_text(expected), encoding="ascii")
    with Store(donor) as store:
        with store.tx():
            Project(store).evidence.publish({"id": "loo", "expected": 0, "subject": "OLS deletion diagnostic", "category": "result",
                "unit": "response squared", "acquisition": "nist-longley", "path": source.name, "sha256": sha256(source), "lines": [1, 1]})
        started = perf_counter_ns()
        shared = research_knowledge.Knowledge(store).publish({"id": "ols-deletion", "expected": 0, "kind": "diagnostic",
            "title": "OLS deletion by leverage update", "statement": "For a full-rank unweighted OLS fit, SSE minus e_i^2/(1-h_ii) equals the SSE after removing observation i.",
            "conditions": "full-rank unweighted OLS, fixed response and column space, leverage below one",
            "falsifier": "Compare with direct rational refits or exhibit leverage equal to one.", "evidence": [["loo", 1]],
            "citation": "https://www.itl.nist.gov/div898/strd/lls/data/Longley.shtml", "audience": ["shared-knowledge"]})
        publish_ms = (perf_counter_ns() - started) / 1e6
    predictors = tuple(Fraction(line.split()[1]) for line in (PUBLIC / "filip.txt").read_text(encoding="ascii")
                       .split("Data: y x", 1)[1].splitlines() if line.strip())
    independent_fit = run_path(str(PUBLIC / "evidence.py"), run_name="filip_oracle")["fit"]
    boundary = rank_loss_control(independent_fit)
    improver = sha256(Path(__file__))

    rows, results = {}, {}
    for folder in (baseline, target):
        for path, name in ((PUBLIC / "filip.txt", "filip.txt"), (PUBLIC / "evidence.py", "public_evaluator.py"),
                           (Path(__file__), "diagnostic.py")):
            shutil.copyfile(path, folder / name)
        with Store(folder) as store:
            bank = research_knowledge.Knowledge(store)
            started = perf_counter_ns()
            hits = bank.search({"query": "deletion leverage", "kind": "diagnostic"})["matches"]
            linked = None
            if hits:
                item, = hits
                card = bank.open({"id": item["id"], "version": item["version"]})
                assert card["digest"] == shared["digest"]
                with store.tx():
                    linked = bank.link({"id": item["id"], "version": item["version"], "local": "source-diagnostic", "expected": 0})
            lookup_ms = (perf_counter_ns() - started) / 1e6
            assert bool(linked) == (folder == target)
            method = choose_method(predictors, 11, ROWS, bool(linked))
            spec = {"id": "filip-deletion", "argv": [sys.executable, "-B", "diagnostic.py", "--worker", method],
                    "timeout": 5, "resources": limits, "artifacts": ["result.json"],
                    "inputs": {name: sha256(folder / name) for name in ("diagnostic.py", "filip.txt", "public_evaluator.py")}}
            store.submit({"schema": 1, "limits": limits, "tasks": [spec]})
            if linked:
                with store.tx():
                    bank.bind_task({"task": spec["id"], "evidence": [[linked["id"], linked["version"]]]})
            store.approve([spec["id"]])
            choice = {"improver_sha256": improver, "prior": linked["source"] if linked else None,
                      "acquisition_sha256": spec["inputs"]["filip.txt"], "selected": method}
            (folder / "choice.json").write_text(json_text(choice), encoding="ascii")
            execution = Scheduler(store, directory / "owner.json", "critical", 0, [spec["id"]]).run()
            assert execution["targets"] == {spec["id"]: "succeeded"}, execution
            result = json.loads((folder / "result.json").read_bytes())
            cpu_ms = result.pop("cpu_ms")
            results[folder.name] = result
            row = store.tasks()[spec["id"]]
            spawned, = store.db.execute("SELECT seq FROM events WHERE task=? AND name='spawned'", (spec["id"],)).fetchall()
            assert row["spec"]["argv"][-1] == choice["selected"], (row["spec"], choice)
            choice.update(spec=row["digest"], spawn=spawned[0])
            rows[folder.name] = {"method": method, "workload_cpu_ms": cpu_ms, "managed_wall_ms": 1000 * execution["wall_s"],
                                 "process_usage": row["result"].get("usage"), "knowledge_lookup_and_link_ms": lookup_ms,
                                 "choice": choice}

    assert results[baseline.name] == results[target.name]
    assert rows[baseline.name]["method"] == "direct-refit" and rows[target.name]["method"] == "leverage-update", rows
    outcome = results[target.name]
    full = Fraction(outcome["full_sse"])
    assert abs(float(full) - 0.000795851382172941) < 1e-16
    diagnostics = {row: float(Fraction(sse)) for row, sse in outcome["removed_sse"].items()}
    assert len(set(diagnostics.values())) == len(ROWS) and all(0 < value < float(full) for value in diagnostics.values())
    started = perf_counter_ns()
    for folder in (baseline, target):
        proof = folder / "independent.txt"
        proof.write_text("Exact direct refits agree with the independently evaluated SSE and all three fixed row deletions.", encoding="ascii")
        with Store(folder) as store:
            attest(store, "filip-deletion", "acceptance", proof.name)
    accept_ms = (perf_counter_ns() - started) / 1e6

    with Store(donor) as store:
        research_knowledge.Knowledge(store).withdraw(shared["id"], shared["version"], "Exercise correction of the disclosed scope")
    from task_protocol import TaskError
    with Store(target) as store:
        try:
            attest(store, "filip-deletion", "acceptance", "independent.txt")
        except TaskError:
            pass
        else:
            raise AssertionError("independent attestation reused a withdrawn source")
    with Store(baseline) as store:
        attest(store, "filip-deletion", "acceptance", "independent.txt")
    print(json.dumps({"public_acquisitions": ["NIST Longley", "NIST Filip"], "controls": {"incorrect_year_rejected": True,
        "withdrawn_scope_refused": True, "unaffected_reference_verified": True}, "full_sse": float(full), "deleted_sse": diagnostics,
        "paired_cpu_limit": limits, "paired_timeout_s": 5, "accepted_before_withdrawal": [1, 1], "rows": rows,
        "publication_ms": publish_ms, "paired_attestation_ms": accept_ms, "rank_loss_control": boundary,
        "factorizations_for_filip": {"direct-refit": 1 + len(ROWS), "leverage-update": 1}, "provider_requests": 0}, indent=2))


if __name__ == "__main__":
    if sys.argv[1:2] == ["--worker"]:
        workload(sys.argv[2])
    else:
        with TemporaryDirectory(prefix="ru-skb-science-") as temp:
            verify(Path(temp).resolve())
