"""Compare preregistered experiments by scientific discrimination and bounded resources."""

import argparse
import json
from itertools import combinations
from pathlib import Path

RESOURCES = ("seconds", "quota", "gpu_seconds")


def identifiers(value):
    if not isinstance(value, list) or not value or any(not isinstance(x, str) or not x for x in value):
        raise ValueError("expected a nonempty array of identifiers")
    result = set(value)
    if len(result) != len(value):
        raise ValueError("duplicate identifier")
    return result


def resource_limits(record, *, allow_unknown=False):
    result = tuple(record[key] for key in RESOURCES)
    if any(not (value is None and allow_unknown) and (type(value) is not int or value < 0) for value in result):
        raise ValueError("resource bounds must be nonnegative integers or unverified nulls")
    return result


def dominates(a, b):
    return a != b and all(x <= y for x, y in zip(a, b))


def adaptive_choice(tests, rankable, hypotheses, budget):
    """Choose the first action of a two-step minimax policy with componentwise budgets."""
    order = sorted(rankable, key=lambda name: (*rankable[name], name))
    groups = {}
    for name in order:
        outcomes = {}
        for hypothesis in hypotheses:
            for outcome in tests[name][0][hypothesis]:
                outcomes.setdefault(outcome, set()).add(hypothesis)
        groups[name] = outcomes
    ranked = []
    for first in order:
        left = tuple(available - spent for available, spent in zip(budget, tests[first][1]))
        followups = [name for name in order if name != first and all(cost <= cap for cost, cap in zip(tests[name][1], left))]
        branches = {}
        for outcome, possible in sorted(groups[first].items()):
            worst, next_test = len(possible), None
            if worst > 1:
                for other in followups:
                    risk = max(len(possible & subset) for subset in groups[other].values())
                    if risk < worst:
                        worst, next_test = risk, other
            branches[outcome] = {"next": next_test, "worst_remaining": worst}
        worst = max(branch["worst_remaining"] for branch in branches.values())
        ranked.append((worst, *rankable[first], first, branches))
    if not ranked:
        return None
    worst, immediate, *_, first, branches = min(ranked, key=lambda item: item[:-1])
    return {"test": first, "worst_after_one": immediate, "worst_after_policy": worst, "branches": branches}


def evaluate(plan, *, adaptive=False):
    """Rank only the supplied contrasts; the evaluator owns observed outcomes and hypotheses."""
    if plan["schema"] != 1:
        raise ValueError("expected experiment plan schema 1")
    hypotheses = identifiers(plan["hypotheses"])
    budget = resource_limits(plan["remaining_budget"])
    if not isinstance(plan["tests"], list) or not plan["tests"]:
        raise ValueError("at least one test is required")
    focus = set()
    for pair in plan.get("important_pairs", []):
        pair = identifiers(pair)
        if len(pair) != 2 or not pair <= hypotheses:
            raise ValueError("important pairs must name two distinct hypotheses")
        focus.add(frozenset(pair))

    tests = {}
    for test in plan["tests"]:
        ident = test["id"]
        if not isinstance(ident, str) or not ident or ident in tests:
            raise ValueError("test ids must be distinct and nonempty")
        predictions = test["predictions"]
        if predictions.keys() != hypotheses:
            raise ValueError("each test must predict possible outcomes under every hypothesis")
        tests[ident] = ({key: identifiers(value) for key, value in predictions.items()},
                        resource_limits(test["upper"], allow_unknown=True))

    plausible = hypotheses.copy()
    observations = plan.get("accepted_outcomes", {})
    for ident, outcome in observations.items():
        predictions, _ = tests[ident]
        if not isinstance(outcome, str) or not outcome:
            raise ValueError("an accepted outcome must have a label")
        plausible = {hypothesis for hypothesis in plausible if outcome in predictions[hypothesis]}

    if len(plausible) < 2:
        # One remaining named explanation is not proved; all eliminated means revise the proposal set.
        return {"status": "one_named_explanation_remains" if plausible else "hypothesis_set_inadequate",
                "remaining_hypotheses": sorted(plausible), "frontier": [], "tests": []}

    rankable = {}
    report = []
    for ident, (predictions, upper) in tests.items():
        if ident in observations:
            continue
        survivors = {}
        for hypothesis in plausible:
            for outcome in predictions[hypothesis]:
                survivors[outcome] = survivors.get(outcome, 0) + 1
        worst = max(survivors.values())
        separated = [frozenset((a, b)) for a, b in combinations(sorted(plausible), 2)
                     if predictions[a].isdisjoint(predictions[b])]
        important = sum(pair in focus for pair in separated)
        if None in upper:
            state = "unverified_resource_bound"
        elif any(needed > available for needed, available in zip(upper, budget)):
            state = "over_budget"
        elif worst == len(plausible) and not separated:
            state = "no_guaranteed_distinction"
        else:
            state = "eligible"
            rankable[ident] = (worst, -len(separated), -important, *upper)
        report.append({"id": ident, "status": state, "worst_remaining": worst, "separated_pairs": len(separated),
                       "important_pairs_separated": important, "upper": dict(zip(RESOURCES, upper))})

    frontier = [ident for ident, point in rankable.items()
                if not any(dominates(other, point) for other in rankable.values())]
    return {"status": "compare_frontier" if frontier else "redesign_or_rebudget",
            **({"adaptive": adaptive_choice(tests, rankable, plausible, budget)} if adaptive else {}),
            "remaining_hypotheses": sorted(plausible), "frontier": sorted(frontier), "tests": report}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("plan", type=Path)
    args = parser.parse_args(argv)
    try:
        report = evaluate(json.loads(args.plan.read_text(encoding="utf-8")))
        print(json.dumps(report, allow_nan=False))
        return 0
    except (AttributeError, KeyError, OSError, TypeError, ValueError):
        print(json.dumps({"error": "invalid or unreadable experiment plan"}))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
