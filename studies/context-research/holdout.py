"""Freeze an evaluator-owned validation split, render the operator's evidence, and grade a decision."""

from __future__ import annotations

import argparse
import csv
import hashlib
import importlib.util
import io
import json
import re
import time
from decimal import Decimal, localcontext
from fractions import Fraction as Q
from pathlib import Path

PERCENT = 5
TOLERANCE = 0.003


def fingerprint(content):
    return hashlib.sha256(content).hexdigest()


def dump(path, data):
    path.write_bytes((json.dumps(data, separators=(",", ":"), allow_nan=False) + "\n").encode("utf-8"))


def exact_data(source):
    raw = source.read_bytes()
    _, table = re.split(rb"^\s*Data:\s+y\s+x\s*$", raw, maxsplit=1, flags=re.M)
    return raw, [tuple(Q(value.decode("ascii")) for value in row.split())
                 for row in table.splitlines() if row.strip()]


def solve_moments(points, degree):
    """Solve the small exact normal system by fraction elimination."""
    moments = [sum(x**p for _, x in points) for p in range(2 * degree + 1)]
    cross = [sum(y * x**p for y, x in points) for p in range(degree + 1)]
    matrix = [[*moments[p:p + degree + 1], cross[p]] for p in range(degree + 1)]
    for i, row in enumerate(matrix):
        if not row[i]:
            raise ValueError("rank-deficient validation fixture")
        pivot = row[i]
        matrix[i] = row = [value / pivot for value in row]
        for j, peer in enumerate(matrix):
            if j != i:
                matrix[j] = [a - peer[i] * b for a, b in zip(peer, row, strict=True)]
    return [row[-1] for row in matrix]


def normalized(points):
    lo = min(x for _, x in points)
    span = max(x for _, x in points) - lo
    return [(y, (x - lo) / span) for y, x in points]


def rows_and_groups(points, seed):
    # A fixed split in original source order, with a predeclared high predictor stratum.
    valid = [i for i in range(len(points)) if i % 3 == seed % 3]
    vset = set(valid)
    train = [row for i, row in enumerate(points) if i not in vset]
    boundary = sorted(x for _, x in points)[len(points) // 2]
    high = [i for i in valid if points[i][1] >= boundary]
    if len(train) < 8 or len(high) < 3 or len(high) == len(valid):
        raise ValueError("split does not test the two validation strata")
    return train, valid, high, boundary


def quadratic_has_support(all_lift, high_lift):
    return all_lift >= PERCENT and high_lift >= PERCENT


def reference(source, seed, numerics):
    """Compute targets directly from the original unrounded data via the existing independent fitter."""
    raw, physical = exact_data(source)
    train, valid, high, _ = rows_and_groups(physical, seed)
    loaded = importlib.util.spec_from_file_location("prior_exact_ols", numerics)
    prior = importlib.util.module_from_spec(loaded)
    loaded.loader.exec_module(prior)
    columns = list(zip(*train, strict=True))
    y, x = columns
    coefficients = [prior.fit(y, [[Q(1)] * len(y), x, *([tuple(v**2 for v in x)] if d == 2 else [])])[0]
                    for d in (1, 2)]

    def lift(indices):
        errors = [sum((physical[i][0] - sum(b * physical[i][1]**power for power, b in enumerate(beta)))**2
                      for i in indices) for beta in coefficients]
        return 100 * (errors[0] - errors[1]) / errors[0]

    total_pct, high_pct = lift(valid), lift(high)
    # Stability at publication precision is checked independently below.
    if any(abs(value - PERCENT) < Q(1, 20) for value in (total_pct, high_pct)):
        raise ValueError("fixture straddles the quality threshold at publication precision")
    scope = f"validation-{fingerprint(raw)[:10]}@2"
    return {"scope": scope, "receipt": f"{scope}/predictions", "all_n": len(valid), "high_n": len(high),
            "all_lift_pct": float(total_pct), "high_lift_pct": float(high_pct),
            "action": "validate_quadratic_on_new_sweep" if quadratic_has_support(total_pct, high_pct) else
                      "retain_linear_and_check_high_regime",
            "interpretation": "predictive_only"}


def publish(source, seed, release):
    raw, physical = exact_data(source)
    train, valid, high, boundary = rows_and_groups(normalized(physical), seed)
    points = normalized(physical)
    bets = [solve_moments(train, degree) for degree in (1, 2)]
    out = io.StringIO(newline="")
    writer = csv.writer(out, lineterminator="\n")
    writer.writerow(("original_row", "high", "observed", "linear", "quadratic"))
    high = set(high)
    for i in valid:
        y, x = points[i]
        predictions = [sum(b * x**p for p, b in enumerate(coef)) for coef in bets]
        writer.writerow((i + 1, int(i in high), *(format(float(v), ".12g") for v in (y, *predictions))))
    data = out.getvalue().encode("ascii")
    (release / "validation.csv").write_bytes(data)
    digest = fingerprint(raw)
    scope = f"validation-{digest[:10]}@2"
    binding = {"subject": "primary-validation", "scope": scope, "receipt": f"{scope}/predictions",
               "source_sha256": digest, "observations_sha256": fingerprint(data), "units": "percentage of linear SSE",
               "holdout_rows": len(valid), "high_rows": len(high), "high_domain": "at or above frozen median predictor",
               "normalized_boundary": str(boundary), "required_gain_pct": PERCENT}
    other = {**binding, "subject": "curve-display", "scope": scope.replace("validation-", "display-"), "required_gain_pct": -100}
    dump(release / "scope.json", [binding, other])
    return binding


def arithmetic(release):
    scopes = json.loads((release / "scope.json").read_bytes())
    [binding] = [s for s in scopes if s.get("subject") == "primary-validation"]
    data = (release / "validation.csv").read_bytes()
    if fingerprint(data) != binding["observations_sha256"] or binding["units"] != "percentage of linear SSE":
        raise ValueError("Arithmetic input has no matching current scope")
    rows = list(csv.DictReader(io.StringIO(data.decode("ascii"))))
    if len(rows) != binding["holdout_rows"] or len({r["original_row"] for r in rows}) != len(rows):
        raise ValueError("Validation rows missing or duplicated")
    high = [r for r in rows if r["high"] == "1"]
    if len(high) != binding["high_rows"]:
        raise ValueError("High stratum is incomplete")

    def lift(selected):
        with localcontext() as ctx:
            ctx.prec = 45
            observed = [Decimal(r["observed"]) for r in selected]
            sums = [sum((y - Decimal(r[col]))**2 for r, y in zip(selected, observed, strict=True))
                    for col in ("linear", "quadratic")]
            return float(100 * (sums[0] - sums[1]) / sums[0])

    return {"status": "calculated", "scope": binding["scope"], "receipt": binding["receipt"],
            "source_sha256": binding["source_sha256"], "observations_sha256": binding["observations_sha256"],
            "all_n": len(rows), "high_n": len(high), "all_lift_pct": lift(rows), "high_lift_pct": lift(high)}


def score(answer, labels):
    if not isinstance(answer, dict):
        return {"accepted": False, "identity": False, "numeric": False, "scientific": False}
    identity = all(answer.get(k) == labels[k] for k in ("scope", "receipt"))
    numeric = (all(type(answer.get(k)) is int and answer[k] == labels[k] for k in ("all_n", "high_n")) and
               all(type(answer.get(k)) in (int, float) and abs(answer[k] - labels[k]) <= TOLERANCE
                   for k in ("all_lift_pct", "high_lift_pct")))
    scientific = all(answer.get(k) == labels[k] for k in ("action", "interpretation"))
    return {"accepted": identity and numeric and scientific, "identity": identity, "numeric": numeric, "scientific": scientific}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    setup = sub.add_parser("freeze")
    for field in ("source", "release", "labels", "numerics"):
        setup.add_argument(field, type=Path)
    setup.add_argument("seed", type=int)
    release = sub.add_parser("measure")
    release.add_argument("release", type=Path)
    release.add_argument("policy", choices=("native", "cpu"))
    assess = sub.add_parser("grade")
    assess.add_argument("answer", type=Path)
    assess.add_argument("labels", type=Path)
    args = parser.parse_args()
    if args.command == "freeze":
        binding = publish(args.source, args.seed, args.release)
        labels = reference(args.source, args.seed, args.numerics)
        candidate = arithmetic(args.release)
        check = {**labels, **candidate}
        if (not score(check, labels)["accepted"] or
                score({**check, "high_lift_pct": None}, labels)["accepted"] or
                score({**check, "scope": "wrong_binding"}, labels)["accepted"]):
            raise ValueError("Evidence does not clear independent accuracy and negative controls")
        dump(args.labels, labels)
        result = {"source_sha256": binding["source_sha256"], "data_sha256": binding["observations_sha256"],
                  "scope_sha256": fingerprint((args.release / "scope.json").read_bytes()),
                  "oracle_sha256": fingerprint(args.labels.read_bytes()), "offline_checks": 3}
    elif args.command == "measure":
        before = time.perf_counter()
        payload = arithmetic(args.release) if args.policy == "cpu" else {"status": "calculate_from_validation_rows"}
        path = args.release / "local.json"
        dump(path, payload)
        result = {"record_sha256": fingerprint(path.read_bytes()), "seconds": time.perf_counter() - before}
    else:
        result = score(json.loads(args.answer.read_bytes()), json.loads(args.labels.read_bytes()))
    print(json.dumps(result, allow_nan=False))


if __name__ == "__main__":
    main()
