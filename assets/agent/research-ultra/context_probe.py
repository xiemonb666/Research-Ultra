"""Choose the next bounded operational contrast from independent development receipts.

The evaluator owns the plan, matching, outcomes and source-family partition. This
controller does not run a model, create a Lab receipt or activate a policy.
"""

import argparse
import json
from pathlib import Path
import re

DIGEST = re.compile(r"[0-9a-f]{64}\Z")
MECHANISMS = ("skip_repeated_focus", "refetch_on_revision")
COMPOSED = "compose_focus_and_refetch"
PROBES = {
    "skip_repeated_focus": "Same evidence and obligation, then a required independent repeat. Avoid only the redundant admission.",
    "refetch_on_revision": "Change the binding without changing the observation text. Recover exact dependencies and take the correct next action.",
    COMPOSED: "Exercise both changes in the same run; check a revision immediately after a skipped repeat.",
}


def digest(value):
    if not isinstance(value, str) or not DIGEST.fullmatch(value):
        raise ValueError("expected a frozen SHA-256 identifier")
    return value


def verdict(arm):
    fields = tuple(arm[name] for name in ("accepted", "next_action_correct", "prepared_prefix_intact"))
    if any(type(field) is not bool for field in fields):
        raise ValueError("the evaluator must supply definite verdicts")
    repeated, work, attempts = (arm[name] for name in ("repeated_admissions", "whole_work", "attempts"))
    if any(type(value) is not int or value < 0 for value in (repeated, work, attempts)) or work == 0 or attempts == 0:
        raise ValueError("matched arms require whole-work and attempt counts")
    return fields[0] and fields[1], fields[2], repeated, work, attempts


def effect(receipt):
    a, _, repeated_a, work_a, attempts_a = verdict(receipt["native"])
    b, prefix, repeated_b, work_b, attempts_b = verdict(receipt["candidate"])
    if not prefix or (a and not b):
        return "regressed"
    if b and (not a or (repeated_b < repeated_a and work_b < work_a and attempts_b <= attempts_a)):
        return "supported"
    return "no_gain"


def next_probe(plan):
    if plan["schema"] != 1:
        raise ValueError("expected context probe plan schema 1")
    cohort = digest(plan["cohort"])
    key = digest(plan["case"])
    family = plan["family"]
    horizon = plan["additional_probe_cap"]
    basis = plan["basis"]
    if basis not in ("native_prepared_bytes", "metered_total_tokens"):
        raise ValueError("work must be measured in one registered evidence lane")
    signals = plan["observed_bottlenecks"]
    if (not isinstance(family, str) or not family or type(horizon) is not int or not 0 <= horizon <= 3
            or not isinstance(signals, list) or len(set(signals)) != len(signals) or set(signals) - set(MECHANISMS)):
        raise ValueError("invalid case family, cap or bottlenecks")
    receipts = plan["development"]
    if not isinstance(receipts, list) or len(receipts) > 256:
        raise ValueError("invalid development receipt list")

    attempted = set()
    audited = set()
    current = {}
    improvements = dict.fromkeys(MECHANISMS, 0)
    regressions = set()
    budget_used = 0
    for receipt in receipts:
        source, scope, arm = digest(receipt["case"]), digest(receipt["cohort"]), receipt["probe"]
        if receipt["split"] != "dev" or arm not in PROBES:
            raise ValueError("only dev receipts of registered probes can update the improver")
        if not isinstance(receipt["family"], str) or not receipt["family"] or (source, arm) in audited:
            raise ValueError("ambiguous case or duplicate comparison")
        audited.add((source, arm))
        receipt_basis = receipt["basis"]
        if receipt_basis not in ("native_prepared_bytes", "metered_total_tokens"):
            raise ValueError("invalid receipt work basis")
        status = receipt["status"]
        if status not in ("matched_complete", "incomplete", "unmatched"):
            raise ValueError("unknown comparison status")
        if source == key:
            if receipt["family"] != family or scope != cohort or receipt_basis != basis:
                raise ValueError("case fingerprints must identify one frozen workload and cohort")
            attempted.add(arm)
            budget_used += 1
        if scope != cohort or receipt_basis != basis or status != "matched_complete":
            continue
        outcome = effect(receipt)
        if source == key:
            current[arm] = outcome
        elif receipt["family"] != family:
            # Selection, not pooling into a claimed score or automatic deployment.
            if outcome == "supported" and arm in improvements:
                improvements[arm] += 1
            elif outcome == "regressed":
                regressions.add(arm)

    if COMPOSED in attempted and not all(current.get(probe) == "supported" for probe in MECHANISMS):
        raise ValueError("a composition requires supported matched component probes in this case")

    def report(status, arm=None):
        return {"status": status, "next_probe": arm, "contrast": PROBES.get(arm),
                "remaining_probe_slots": max(0, horizon - budget_used),
                "applied_prior_support": improvements, "prior_regressions": sorted(regressions),
                "current_outcomes": current, "stable": "native_grouped_exact_read",
                "authority": "development_only_no_promotion"}

    if current.get(COMPOSED) == "supported":
        return report("request_fresh_independent_holdout")
    if COMPOSED in attempted or "regressed" in current.values():
        return report("retain_native_investigate_failed_probe")
    if budget_used >= horizon:
        return report("retain_native_stop_budget")
    if all(current.get(probe) == "supported" for probe in MECHANISMS) and COMPOSED not in regressions:
        return report("probe_composition", COMPOSED)
    eligible = [arm for arm in MECHANISMS if arm in signals and arm not in attempted and arm not in regressions]
    if not eligible:
        return report("retain_native_no_discriminating_probe")
    arm = max(eligible, key=improvements.__getitem__)
    return report("probe_next", arm)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("plan", type=Path)
    args = parser.parse_args()
    try:
        print(json.dumps(next_probe(json.loads(args.plan.read_text(encoding="utf-8")))))
    except (AttributeError, KeyError, OSError, TypeError, ValueError):
        print(json.dumps({"error": "invalid or unreadable evaluator plan"}))
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
