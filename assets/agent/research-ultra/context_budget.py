"""Shadow-price retain vs. rebuild at matching research boundaries. No settings or inference."""

from __future__ import annotations

import argparse
import json
from dataclasses import dataclass
from decimal import Decimal, InvalidOperation
from pathlib import Path

BUCKETS = ("ordinary", "read", "write", "output")
ARMS = ("keep", "rebuild")
MILLION = Decimal(1_000_000)
PIXEL_CATALOG = "https://api.ai-pixel.online/api/pricing"
PIXEL_CATALOG_DATE = "2026-11-26"
PIXEL_RATES = {
    "gpt-6.2-sol": (("2", "0.1", "2.5", "10"), ("4", "0.2", "5", "15")),
    "gpt-6.2-astra": (("8", "0.4", "10", "40"), ("16", "0.8", "20", "60")),
}


def count(value, name):
    if type(value) is not int or value < 0:
        raise ValueError(f"{name} must be a nonnegative integer")
    return value


def identifier_set(value):
    if not isinstance(value, list) or any(not isinstance(key, str) or not key for key in value):
        raise ValueError("checkpoint obligations must be arrays of nonempty identifiers")
    return set(value)


def checkpoint_blockers(checkpoint):
    if type(checkpoint["phase_closed"]) is not bool or type(checkpoint["next_action_verified"]) is not bool:
        raise ValueError("checkpoint decisions must be booleans")
    protected = identifier_set(checkpoint["required"])
    recovered = identifier_set(checkpoint["verified_visible"])
    checks = (
        (checkpoint["phase_closed"], "phase_not_closed"),
        (count(checkpoint["pending_tool_calls"], "pending_tool_calls") == 0, "pending_tool_calls"),
        (protected <= recovered, "missing_required_evidence"),
        (checkpoint["next_action_verified"], "next_action_unverified"),
    )
    return [reason for clear, reason in checks if not clear]


def amount(entry):
    if not isinstance(entry, (str, int, Decimal)) or isinstance(entry, bool):
        raise ValueError("supplied prices and savings margins must be decimals")
    value = Decimal(entry)
    if not value.is_finite() or value < 0:
        raise ValueError("supplied prices and savings margins must be finite and nonnegative")
    return value


def rates(table):
    return tuple(amount(table[key]) for key in BUCKETS)


@dataclass(frozen=True, slots=True)
class Tariff:
    base: tuple[Decimal, ...]
    threshold: int | None
    long: tuple[Decimal, ...] | None
    pixel_model: str | None = None
    multiplier: Decimal | None = Decimal(1)

    @classmethod
    def from_plan(cls, plan):
        if "pixel_model" in plan:
            model = plan["pixel_model"]
            if model not in PIXEL_RATES or any(key in plan for key in ("base", "long", "threshold")):
                raise ValueError("choose one Pixel public tariff or supply custom rates")
            base, long = PIXEL_RATES[model]
            multiplier = plan.get("route_multiplier")
            return cls(tuple(map(Decimal, base)), 272_000, tuple(map(Decimal, long)), model,
                       amount(multiplier) if multiplier is not None else None)
        base = rates(plan["base"])
        threshold = plan.get("threshold")
        if (threshold is None) != (plan.get("long") is None):
            raise ValueError("tier threshold and rates must be supplied together")
        if threshold is None:
            return cls(base, None, None)
        threshold = count(threshold, "tier threshold")
        if threshold == 0:
            raise ValueError("tier threshold must be positive")
        return cls(base, threshold, rates(plan["long"]))

    def request(self, request, reserve, *, explicit_context=False):
        usage = tuple(request.get(key) for key in BUCKETS)
        usage = tuple(count(n, key) if n is not None else None for key, n in zip(BUCKETS, usage))
        native = request.get("context_input_tokens")
        if native is not None:
            native = count(native, "context_input_tokens")
        elif not explicit_context and self.pixel_model is None and None not in usage[:3]:
            native = sum(usage[:3])
        output = usage[3]
        demand = (native or 0) + max(reserve, output or 0)
        demand_unknown = native is None or output is None
        length = request.get("billing_length")
        if self.threshold is not None and length is not None:
            length = count(length, "billing_length")
        if self.multiplier is None or None in usage or (self.threshold is not None and length is None):
            return None, demand, demand_unknown
        price = self.long if self.threshold is not None and length >= self.threshold else self.base
        return sum(n * p for n, p in zip(usage, price)) * self.multiplier / MILLION, demand, demand_unknown

    def tally(self, requests, reserve):
        """Price the assumed request buckets and estimate native demand independently."""
        if not isinstance(requests, list):
            raise ValueError("each arm of setup and each continuation must be a request array")
        total, peak = (Decimal(0) if self.multiplier is not None else None), 0
        for request in requests:
            fee, demand, demand_unknown = self.request(request, reserve)
            total = total + fee if total is not None and fee is not None else None
            peak = max(peak, demand) if peak is not None and not demand_unknown else None
        return total, peak

    def public_pricing(self):
        if self.pixel_model is not None:
            return {"source": PIXEL_CATALOG, "catalog_date": PIXEL_CATALOG_DATE, "model": self.pixel_model,
                    "long_tier_from": self.threshold, "kind": "public_quote_scenario",
                    "route_multiplier": str(self.multiplier) if self.multiplier is not None else None}


def comparison(deltas, minimum, margin):
    # A later reread or tier change can erase an early saving.
    last_loss_or_tie = max((i for i, difference in enumerate(deltas) if difference >= 0), default=-1)
    robust_delta = max(deltas[minimum:])
    return {
        "worst_delta_at_possible_stop": format(robust_delta, "f"),
        "sustained_payback_step": last_loss_or_tie + 1 if last_loss_or_tie < len(deltas) - 1 else None,
        "min_savings": format(margin, "f"), "robust_savings": robust_delta < -margin,
    }


@dataclass(frozen=True, slots=True)
class Lane:
    role: str
    phase: str
    window: int
    reserve: int
    tariff: Tariff

    @classmethod
    def from_plan(cls, plan):
        role, phase = plan["role"], plan["phase"]
        window, reserve = count(plan["window_tokens"], "window_tokens"), count(plan["reserve_tokens"], "reserve_tokens")
        if (role not in ("main", "subagent", "advisor", "maintenance") or not isinstance(phase, str)
                or not phase.strip() or not 0 < reserve < window):
            raise ValueError("invalid role, phase or native capacity for a lane")
        return cls(role, phase, window, reserve, Tariff.from_plan(plan["tariff"]))


@dataclass(slots=True)
class Demand:
    known_peak: int = 0
    has_unknown: bool = False

    def add(self, lower_bound, unknown):
        self.known_peak = max(self.known_peak, lower_bound)
        self.has_unknown |= unknown

    def state(self, window):
        if self.known_peak > window:
            return "over"
        return "unknown" if self.has_unknown else "fits"


def scope_cost(requests, lanes, peaks, required):
    if not isinstance(requests, list):
        raise ValueError("each arm of setup and each continuation must be a request array")
    total = Decimal(0)
    present = set()
    for entry in requests:
        key = entry["lane"]
        if key not in lanes:
            raise ValueError("request names an unregistered role and phase")
        present.add(key)
        lane = lanes[key]
        fee, demand, demand_unknown = lane.tariff.request(entry, lane.reserve, explicit_context=True)
        total = total + fee if total is not None and fee is not None else None
        peaks[key].add(demand, demand_unknown)
    if not required <= present:
        raise ValueError("an arm omitted a required role/phase request")
    return total


def capacity(scenario, arm):
    if "lanes" in scenario:
        states = [lane["capacity"][arm] for lane in scenario["lanes"].values()]
        return "over" if "over" in states else "unknown" if "unknown" in states else "fits"
    else:
        demands = [(scenario[f"peak_{arm}_tokens_with_reserve"], scenario["window_tokens"])]
    if any(peak is not None and peak > window for peak, window in demands):
        return "over"
    return "unknown" if any(peak is None for peak, _ in demands) else "fits"


def analyze_scenario(scenario, *, with_refetch=False, scoped=False):
    ident = scenario["id"]
    if not isinstance(ident, str) or not ident:
        raise ValueError("scenario needs a nonempty id")
    if scoped:
        source = scenario["lanes"]
        if not isinstance(source, dict) or not source or any(not k.strip() for k in source):
            raise ValueError("scoped scenarios need named lanes")
        if any(key in scenario for key in ("tariff", "window_tokens", "reserve_tokens")):
            raise ValueError("scoped scenarios put prices and capacity on lanes, not the scenario")
        lanes = {k: Lane.from_plan(v) for k, v in source.items()}
    else:
        tariff = Tariff.from_plan(scenario["tariff"])
        window = count(scenario["window_tokens"], "window_tokens")
        reserve = count(scenario["reserve_tokens"], "reserve_tokens")
        if not 0 < reserve < window:
            raise ValueError("invalid context reserve")
    steps = scenario["steps"]
    minimum = count(scenario["min_steps"], "min_steps")
    margin = amount(scenario.get("min_savings", 0))
    if not isinstance(steps, list) or not steps or minimum > len(steps):
        raise ValueError("invalid continuation range")
    arms = (*ARMS, "refetch") if with_refetch else ARMS
    series, peaks = [], []
    phases = [scenario["setup"], *steps]
    if scoped:
        obligations = [identifier_set(phase["required_lanes"]) for phase in phases]
        if any(not required <= lanes.keys() for required in obligations):
            raise ValueError("required role and phase must be registered")
    for arm in arms:
        lane_peaks = {k: Demand() for k in lanes} if scoped else None
        total, peak, balances = Decimal(0), 0, []
        for index, phase in enumerate(phases):
            if scoped:
                fee = scope_cost(phase[arm], lanes, lane_peaks, obligations[index])
            else:
                fee, demand = tariff.tally(phase[arm], reserve)
                peak = max(peak, demand) if peak is not None and demand is not None else None
            total = total + fee if total is not None and fee is not None else None
            if total is not None:
                balances.append(total)
        series.append(balances if total is not None else [])
        peaks.append(lane_peaks if scoped else peak)
    report = {"id": ident, "status": "modeled" if all(series) else "unverified_usage",
              "min_steps": minimum, "max_steps": len(steps)}
    if scoped:
        report["lanes"] = {k: {"role": lane.role, "phase": lane.phase, "window_tokens": lane.window,
                                "reserve_tokens": lane.reserve, "pricing": lane.tariff.public_pricing(),
                                "known_peak_tokens_with_reserve": {a: values[k].known_peak for a, values in zip(arms, peaks)},
                                "capacity": {a: values[k].state(lane.window) for a, values in zip(arms, peaks)}}
                           for k, lane in lanes.items()}
    else:
        report.update(window_tokens=window, **{f"peak_{arm}_tokens_with_reserve": peak for arm, peak in zip(arms, peaks)})
        if (pricing := tariff.public_pricing()) is not None:
            report["pricing"] = pricing
    if not all(series):
        return report
    deltas = [b - a for a, b in zip(series[0], series[1])]
    report.update(rebuild_minus_keep_by_step=[format(d, "f") for d in deltas], **comparison(deltas, minimum, margin))
    if with_refetch:
        refetch_deltas = [c - a for a, c in zip(series[0], series[2])]
        rebuild_over_refetch = [b - c for b, c in zip(series[1], series[2])]
        report.update(refetch_minus_keep={"by_step": [format(d, "f") for d in refetch_deltas],
                                          **comparison(refetch_deltas, minimum, margin)},
                      rebuild_minus_refetch={"by_step": [format(d, "f") for d in rebuild_over_refetch],
                                             **comparison(rebuild_over_refetch, minimum, margin)})
    return report


def evaluate(plan):
    schema = plan["schema"]
    if schema not in (1, 2, 3) or not isinstance(plan["scenarios"], list) or not plan["scenarios"]:
        raise ValueError("expected a schema 1, 2 or 3 plan with at least one scenario")
    blockers = checkpoint_blockers(plan["checkpoint"])
    with_refetch = schema in (2, 3)
    if with_refetch:
        for key in ("pending_jobs", "pending_evidence_updates"):
            if count(plan["checkpoint"][key], key):
                blockers.append(key)
    results = [analyze_scenario(s, with_refetch=with_refetch, scoped=schema == 3) for s in plan["scenarios"]]
    if len({s["id"] for s in results}) != len(results):
        raise ValueError("scenario ids must be unique")
    priced = [s for s in results if s["status"] == "modeled"]
    if any(capacity(s, "keep") == "over" for s in results):
        decision = "defer_to_native_capacity_guard"
    elif len(priced) != len(results):
        decision = "defer_unverified_usage"
    elif any(capacity(s, arm) == "unknown" for s in results for arm in ((*ARMS, "refetch") if with_refetch else ARMS)):
        decision = "defer_unverified_capacity"
    elif blockers:
        decision = "retain_unverified_checkpoint"
    elif with_refetch:
        def fits(s, arm):
            return capacity(s, arm) == "fits"

        # Prefer the nonrewriting option when rebuild only beats the original keep arm.
        if all(fits(s, "rebuild") and s["robust_savings"] and (
                not fits(s, "refetch") or s["rebuild_minus_refetch"]["robust_savings"]) for s in priced):
            decision = "consider_isolated_rebuild"
        elif all(fits(s, "refetch") and s["refetch_minus_keep"]["robust_savings"] for s in priced):
            decision = "consider_exact_refetch"
        else:
            decision = "retain_no_robust_alternative"
    elif any(capacity(s, "rebuild") == "over" for s in priced):
        decision = "retain_rebuild_over_window"
    elif all(s["robust_savings"] for s in priced):
        decision = "consider_isolated_rebuild"
    else:
        decision = "retain_no_robust_savings"
    return {"mode": "shadow_only", "decision_scope": "cost_comparison_at_equal_scientific_outcome",
            "decision": decision, "checkpoint_blockers": blockers, "scenarios": results,
            "production_cache_and_debit": "unverified"}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("plan", type=Path, help="evaluator-provided JSON scenario plan")
    args = parser.parse_args(argv)
    try:
        data = json.loads(args.plan.read_text(encoding="utf-8"), parse_float=Decimal)
        print(json.dumps(evaluate(data), allow_nan=False))
        return 0
    except (OSError, AttributeError, KeyError, TypeError, ValueError, InvalidOperation):
        print(json.dumps({"error": "invalid or unreadable context budget plan"}))
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
