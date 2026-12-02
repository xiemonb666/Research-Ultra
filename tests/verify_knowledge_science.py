"""Equal-budget transfer of a diagnostic from NIST Longley to NIST Filip, without a model route."""

import json
import os
from fractions import Fraction
from pathlib import Path
import shutil
import sys
import subprocess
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


def reviewed_chain(donor, receiver, *, task_cli, participant, asset, receive=None):
    """Exercise one reviewed integer result through the public project and asset operations."""
    source_task, target_task, next_task = "source-squares", "apply-squares", "recheck-squares"
    rule_id, item, local = "check-cross-terms", "reviewed-squares", "released-squares"
    budget = {"seconds": 1, "quota": 0, "gpu_seconds": 0}
    scope = {"topics": ["sum-of-squares"], "facts": ["nonnegative-integers", "two-nonzero-terms"]}

    def events(project):
        return task_cli(project, "audit", "--last", "100")["events"]

    def find_event(project, name, kind):
        [event] = [row for row in events(project) if row["task"] == name and row["name"] == kind]
        return event["seq"]

    def declaration(project, name, refs=(), *, question=None):
        if question is None:
            question = name
            participant(project, "science_question", {"id": question, "question": "Do cross terms change the sum of squares?",
                "scope": "Fixed nonnegative integers", "knowledgeScope": scope, "hypotheses": [
                    {"id": "separate", "mechanism": "Independent squares", "conditions": "Keep the summands separate", "falsifier": "Cross terms appear"},
                    {"id": "pooled", "mechanism": "Square the aggregate", "conditions": "Discard summand identities", "falsifier": "Totals differ"}]})
        return participant(project, "science_experiment", {"id": name, "question": question, "task": name, "mode": "investigation",
            "mechanism": "Squaring a sum can add cross terms", "math": "Expand the square and compare exact integer totals",
            "intervention": "Compare separate squares with the pooled shortcut", "stop": "One exact check per frozen vector",
            "controls": {"positive": "(1,2) detects a cross term", "negative": "(0,2) has no cross term"},
            "outcomes": ["agree", "differ"], "predictions": {"separate": ["differ"], "pooled": ["agree"]},
            "upper": budget, "evidence": list(refs)})

    def complete(project, protocol, values, method, refs=()):
        name = protocol["experiment"]
        claim = participant(project, "claim", {"task": name, "expected": 1})
        observed = {"values": list(values), "method": method, "total": sum(n * n for n in values),
                    "pooled": sum(values) ** 2}
        participant(project, "finish", {"task": name, "fence": claim["fence"], "result": json.dumps(observed, sort_keys=True)})
        saved = participant(project, "deliverable", {"task": name})
        assert saved["independently_accepted"] is False
        actual = json.loads(saved["result"])
        # The reviewer uses repeated addition and hand-calculated control totals.
        pooled = sum(values)
        assert actual == {"values": list(values), "method": method,
                          "total": sum(sum(n for _ in range(n)) for n in values), "pooled": sum(pooled for _ in range(pooled))}, actual
        assert actual["total"] != actual["pooled"]
        assert (sum(n * n for n in (1, 2)), sum((1, 2)) ** 2) == (5, 9)
        assert (sum(n * n for n in (0, 2)), sum((0, 2)) ** 2) == (4, 4)
        note = f"Repeated addition gives {actual['total']}; the pooled result is {actual['pooled']}. Controls give 5/9 and 4/4."
        review = {"protocol": protocol["protocol"], "outcome": "differ", "note": note, "evidence": list(refs),
                  "checks": {axis: {"passed": True, "observation": note, "witness": "deliverable"} for axis in
                             ("code", "math", "mechanism", "fairness", "statistics", "conclusion")}}
        proof = project / f"{name}-review.json"
        proof.write_text(json.dumps(review), encoding="ascii")
        task_cli(project, "attest", name, "acceptance", proof.name)
        assert participant(project, "deliverable", {"task": name})["independently_accepted"] is True
        return {"task": name, "revision": 1, "completion_event": find_event(project, name, "research_task_finish"),
                "review_event": find_event(project, name, "gate_attested"), "protocol": protocol["protocol"], "value": actual["total"]}

    if receive is None:
        def receive(_phase, calls):
            return [participant(receiver, operation, {k: v for k, v in data.items() if k != "reserve"})
                    for _, operation, data in calls]

    participant(donor, "join", {})
    joined = participant(receiver, "join", {})
    bank = task_cli(donor, "knowledge-enroll", donor.name, "--initialize")
    assert task_cli(receiver, "knowledge-enroll", receiver.name)["collection"] == bank["collection"]
    initial = asset(donor, "rpg", "propose", {"id": rule_id, "expected": 0, "scope": "project", "level": "HARD",
        "title": "Expose integer cross terms", "summary": "Use matched integer controls", "body": "Retain each input and compare exact outputs."})

    def approve(row):
        return asset(donor, "rpg", "approve", {"id": rule_id, "expected": row["head"], "version": row["version"],
                     "reason": "Operator checked both controls against exact integer arithmetic."})

    old = approve(initial)
    proposal = asset(donor, "rpg", "revise", {"id": rule_id, "expected": old["head"],
                     "changes": {"summary": "Check both matched and unmatched integer controls"}})
    active = approve(proposal)
    assert (old["version"], active["version"]) == (2, 4)
    participant(donor, "define", {"tasks": [{"id": source_task, "work": "Compare separate and pooled squares on [1,2,4]."}]})
    frozen = declaration(donor, source_task)
    assert [rule_id, 4] in frozen["rpg"]["versions"] and [rule_id, 2] not in frozen["rpg"]["versions"], frozen
    source = complete(donor, frozen, (1, 2, 4), "separate-squares")
    assert source["value"] == 21

    maintenance = asset(donor, "common", "maintenance_catch_up", {}, agent=True)
    assert maintenance["cursor"] >= source["review_event"]
    pending = asset(donor, "common", "maintenance", {}, agent=True)["items"]
    [draft_event] = [row for row in pending if row["event"] == source["completion_event"]]
    draft = asset(donor, "rkg", "get", {"id": draft_event["draft"], "version": 1}, agent=True)
    assert (draft["visibility"], draft["status"], draft["validation"]) == ("private", "draft", "unverified"), draft
    assert source["protocol"] in draft["body"] and f"#{source['completion_event']}" in draft["body"]
    assert "unavailable" in asset(receiver, "rkg", "get", {"id": draft["id"], "version": 1}, expected=2)
    review_source = {"kind": "review", "id": source_task, "version": 1, "gate": "acceptance", "review": source["review_event"]}
    proof = asset(donor, "rkg", "evidence:append", {"expected": 0, "source": review_source}, key="retain-source-review", agent=True)
    witness = asset(donor, "rkg", "evidence:open", {"id": proof["id"], "version": proof["version"]}, agent=True)
    assert witness["verification"]["review"] == "accepted"
    assert all(witness["source"][field] == value for field, value in review_source.items())
    revised = asset(donor, "rkg", "revise", {"id": draft["id"], "expected": 1, "body": "With [1,2,4], totals were 21 and 49.",
                    "applicability": "Nonnegative integer vectors. A single nonzero term gives equality.",
                    "evidence": [[proof["id"], proof["version"]]], "reason": "Bind the independently witnessed review."},
                    key="revise-accepted-integer-record", agent=True)
    rkg = {"id": revised["id"], "version": revised["version"]}
    release_data = {"id": item, "expected": 0, "kind": "finding", "task": source_task, "rkg": rkg,
                    "title": "Separate squares and cross terms", "statement": "Compute each square before summing.",
                    "conditions": "Nonnegative integers with at least two nonzero terms",
                    "falsifier": "Equal totals with two positive terms. Boundary control (0,2) gives 4 in both arms.", "audience": [receiver.name],
                    "application": {"topics": scope["topics"], "requires": scope["facts"]}}
    assert "current independently approved revision" in task_cli(donor, "knowledge-publish", request=release_data, expected=2)
    checked = asset(donor, "rkg", "review", {"id": rkg["id"], "expected": rkg["version"], "decision": "approve",
                    "reason": "Independent recomputation agrees with both totals and scope."})
    [graph_review] = checked["reviews"]
    assert (checked["version"], checked["validation"], graph_review["version"]) == (2, "verified", 2), checked
    released = task_cli(donor, "knowledge-publish", request=release_data)
    exact = {"id": released["id"], "version": released["version"]}
    assert released["audience"] == sorted([donor.name, receiver.name])
    # The recipient question declares its actual applicability conditions before making any binding.
    participant(receiver, "science_question", {"id": "transfer-scope", "question": "Is the prior integer contrast applicable?",
        "scope": "Fresh nonnegative vector [2,3,5]", "knowledgeScope": scope, "hypotheses": [
            {"id": "separate", "mechanism": "Compute independent squares", "conditions": "Sum the squares", "falsifier": "Cross terms remain"},
            {"id": "pooled", "mechanism": "Square a pooled total", "conditions": "All terms are retained", "falsifier": "Different exact totals"}]})
    view = {"question": "transfer-scope", "mode": "investigation", "remaining": budget}
    report, search, opened = receive("open", [("research_lookup", "discovery", view),
        ("research_lookup", "knowledge_search", {"query": "separate squares"}),
        ("research_lookup", "knowledge_open", {**exact, "reserve": 9000})])
    assert (report["status"], report["knowledge_status"]) == ("no_visible_experiments", "catalog"), report
    [match] = report["knowledge_matches"]
    [hit] = search["matches"]
    for card in (match, hit, opened):
        assert (card["id"], card["version"], card["digest"], card["project"], card["collection"], card["provenance"]) == (
            item, exact["version"], released["digest"], donor.name, bank["collection"], "reviewed_rkg"), card
    assert match["unconfirmed"] == match["excluded_by"] == []
    assert opened["conditions"] == release_data["conditions"] and opened["falsifier"] == release_data["falsifier"]
    assert rkg["id"] not in json.dumps(opened) and "rkg" not in opened and "source" not in opened
    assert set(opened["application"]["requires"]) <= set(report["knowledgeScope"]["facts"])
    assert opened["statement"] == "Compute each square before summing."
    target = {"id": target_task, "work": f"Apply {item}@{opened['version']} to [2,3,5]. {opened['statement']}", "evidence": [[local, 1]]}

    linked, defined = receive("act", [("research_project", "knowledge_link", {**exact, "local": local, "expected": 0}),
                                       ("research_project", "define", {"tasks": [target]})])
    assert linked["source"] == [item, 1, released["digest"]] and defined["registered"] == [target_task], (linked, defined)
    receiver_events = events(receiver)
    [link_event] = [row for row in receiver_events if row["name"] == "knowledge_linked" and row["data"]["evidence"] == local]
    registered, first = [row for row in receiver_events if row["seq"] > link_event["seq"] and row["task"] == target_task]
    assert registered["name"] == "registered", registered
    assert (first["name"], first["task"], first["data"]["actor"], first["data"]["evidence"]) == (
        "research_task_defined", target_task, joined["actor"], [[local, 1]]), first
    target_protocol = declaration(receiver, target_task, [[local, 1]], question=view["question"])
    downstream = complete(receiver, target_protocol, (2, 3, 5), "separate-squares", [[local, 1]])
    assert downstream["value"] == 38
    participant(receiver, "define", {"tasks": [{"id": next_task, "work": "Recheck using the accepted source-dependent result.",
                "deps": [{"task": target_task, "require": "acceptance"}]}]})
    assert participant(receiver, "deliverable", {"task": target_task})["independently_accepted"] is True
    task_cli(donor, "revoke", source_task, "acceptance")
    assert asset(donor, "rkg", "get", rkg)["validation"] == "unavailable"
    assert "source is no longer valid" in participant(receiver, "knowledge_open", exact, expected=2)
    after_withdrawal = participant(receiver, "discovery", view)
    assert after_withdrawal["knowledge_matches"] == []
    [withdrawn] = after_withdrawal["experiments"]
    assert withdrawn["result"]["state"] == "invalid_evidence" and "source is no longer valid" in withdrawn["ledger_blocker"]
    before_refusal = events(receiver)
    rejected = participant(receiver, "claim", {"task": next_task, "expected": 1}, expected=2)
    assert "source is no longer valid" in rejected, rejected
    rejected = task_cli(receiver, "attest", target_task, "acceptance", f"{target_task}-review.json", expected=2)
    assert "execution evidence changed" in rejected, rejected
    assert events(receiver) == before_refusal
    withdrawal = task_cli(donor, "knowledge-withdraw", item, "1", "Withdraw the source scope after the review was revoked")
    assert withdrawal == {"id": item, "version": 2, "withdrawn": True}, withdrawal
    return {"rule": [rule_id, active["version"]], "frozen_authority": frozen["rpg"], "source": source,
            "private_draft": [draft["id"], 1], "reviewed_rkg": rkg, "review_evidence": [proof["id"], proof["version"]],
            "collection": bank["collection"], "release": released, "pin": linked, "recipient_actor": joined["actor"],
            "task_registration_event": registered["seq"],
            "link_event": link_event["seq"], "first_recipient_action": first["seq"], "downstream": downstream,
            "source_revocation": find_event(donor, source_task, "gate_revoked"), "withdrawal": withdrawal, "downstream_gate_blocked": True}


def verify_reviewed_chain(directory):
    runtime = ROOT / "assets/agent/research-ultra"
    donor, receiver = directory / "integer-donor", directory / "integer-receiver"
    registry, catalog, bank = (directory / name for name in ("collaboration.sqlite", "research-assets.sqlite", "knowledge.sqlite"))
    env = {**os.environ, "OMP_RU_NETWORK_DB": str(registry), "OMP_RU_ASSETS_NETWORK": str(registry),
           "OMP_RU_ASSETS_DB": str(catalog), "OMP_RU_KNOWLEDGE_DB": str(bank), "PYTHONIOENCODING": "utf-8"}
    origins = {}

    def invoke(project, service, args, payload=None, expected=0):
        done = subprocess.run([sys.executable, "-B", str(runtime / f"{service}.py"), *args], cwd=project, env=env,
                              input=json.dumps(payload) if payload is not None else "", capture_output=True, encoding="utf-8", timeout=8)
        assert done.returncode == expected, (args, done.stdout, done.stderr)
        return done.stderr if expected else json.loads(done.stdout)

    def task_cli(project, *args, request=None, expected=0):
        if request is not None:
            path = project / "task-command.json"
            path.write_text(json.dumps(request), encoding="ascii")
            args = (*args, str(path))
        return invoke(project, "tasks", args, expected=expected)

    def participant(project, operation, data, expected=0):
        return invoke(project, "tasks", ("collaborate",), {"origin": origins[project], "action": operation, "data": data}, expected)

    def asset(project, domain, operation, data=None, *, agent=False, key=None, expected=0):
        args = ("--db", str(catalog), "--network", str(registry), "--project", str(project))
        if agent:
            request = {"origin": origins[project], "domain": domain, "operation": operation, "data": data or {}}
            if key is not None:
                request["key"] = key
            return invoke(project, "research_assets", (*args, "native"), request, expected)
        if domain == "prepare":
            return invoke(project, "research_assets", (*args, domain))
        path = project / "asset-command.json"
        path.write_text(json.dumps(data or {}), encoding="ascii")
        return invoke(project, "research_assets", (*args, domain, operation, str(path)), expected=expected)

    for project in (donor, receiver):
        project.mkdir()
        origins[project] = {"session": project.name, "root": project.name, "native": "Main", "role": "main", "depth": 0}
        network_args = ("--db", str(registry), "--project", str(project))
        invoke(project, "research_network", (*network_args, "enroll", project.name))
        invoke(project, "research_network", (*network_args, "actor"),
               {"origin": origins[project], "action": "touch", "data": {}})
    asset(donor, "prepare", None)
    return {**reviewed_chain(donor, receiver, task_cli=task_cli, participant=participant, asset=asset), "provider_requests": 0}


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
            research_knowledge.Knowledge(store).enroll(name, initialize=folder == donor)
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
            runner = verify_reviewed_chain if sys.argv[1:] == ["--reviewed-chain"] else verify
            report = runner(Path(temp).resolve())
            if report is not None:
                print(json.dumps(report, indent=2))
