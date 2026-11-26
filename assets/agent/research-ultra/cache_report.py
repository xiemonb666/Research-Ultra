"""Report usage-derived Pixel cache metrics without spending model tokens."""

import argparse
import json
import math
import shutil
import subprocess
from pathlib import Path

FIELDS = (
    "totalRequests", "successfulRequests", "failedRequests", "totalInputTokens", "totalCacheReadTokens",
    "totalCacheWriteTokens", "totalOutputTokens", "totalCost",
)
MODELS = {"gpt-6.2-sol", "gpt-6.2-astra"}
INPUT_FIELDS = ("input", "cacheRead", "cacheWrite")
COST_SOURCE = "OMP catalog estimate, not Pixel billing"


def valid_number(n):
    if type(n) is int:
        return n >= 0
    return type(n) is float and n >= 0 and math.isfinite(n)


def cache_ratio(ordinary, read, write):
    total = ordinary + read + write
    return read / total if total else None


def summarize_rollouts(receipts):
    expected = len(receipts)
    ordinary = read = write = output = measured = priced = completed = 0
    cost = seconds = 0.0
    for receipt in receipts:
        completed += receipt["status"] == "completed"
        t = receipt.get("tokens", {})
        if all(type(t.get(k)) is int and t[k] >= 0 for k in INPUT_FIELDS):
            ordinary += t["input"]
            read += t["cacheRead"]
            write += t["cacheWrite"]
            output += t.get("output", 0)
            measured += 1
        amount = receipt.get("estimated_usd")
        if valid_number(amount):
            cost += amount
            priced += 1
        seconds += receipt.get("seconds", 0)
    return {
        "planned_rollouts": expected, "completed": completed, "usage_observations": measured,
        "observed_uncached_input_tokens": ordinary, "observed_cache_read_tokens": read,
        "observed_cache_write_tokens": write, "observed_output_tokens": output,
        "token_cache_read_rate_on_measured": cache_ratio(ordinary, read, write),
        "observed_estimated_usd": cost if priced else None, "estimate_observations": priced,
        "cost_source": COST_SOURCE, "elapsed_seconds": round(seconds, 3),
    }


def rollup(data):
    models = {}
    for row in data["byModel"]:
        name = row.get("model")
        if row.get("provider") != "pixel" or name not in MODELS:
            continue
        if name in models or any(not valid_number(row.get(field)) for field in FIELDS):
            raise ValueError("ambiguous or invalid native stats row")
        models[name] = {f: row[f] for f in FIELDS}
    if not models:
        raise ValueError("no matching Pixel model usage in this native snapshot")
    return models


def report(models, before=None):
    if before is not None:
        if (before.get("schema") != 1 or before.get("kind") != "omp_cumulative"
                or set(before["models"]) - set(models)):
            raise ValueError("requires a cumulative snapshot from the same OMP data set")
        old = before["models"]
        cohorts = {}
        for name, now in models.items():
            previous = old.get(name, {})
            if name in old and any(not valid_number(previous.get(k)) for k in FIELDS):
                raise ValueError("invalid baseline counter")
            values = {k: now[k] - previous.get(k, 0) for k in FIELDS}
            if any(not valid_number(v) for v in values.values()):
                raise ValueError("counter decreased; compare snapshots from an unchanged OMP data set")
            cohorts[name] = values
    else:
        cohorts = models
    totals = {f: sum(m[f] for m in cohorts.values()) for f in FIELDS}
    for row in [*cohorts.values(), totals]:
        row["tokenCacheReadRate"] = cache_ratio(row["totalInputTokens"], row["totalCacheReadTokens"], row["totalCacheWriteTokens"])
    return {"schema": 1, "kind": "omp_delta" if before is not None else "omp_cumulative",
            "provider": "pixel", "models": cohorts, "total": totals, "cost_source": COST_SOURCE}


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--from-stats", type=Path, help="use an existing omp stats --json file")
    p.add_argument("--before", type=Path, help="subtract a cumulative snapshot from this tool")
    args = p.parse_args()
    try:
        if args.from_stats:
            raw = args.from_stats.read_bytes()
        else:
            exe = shutil.which("omp")
            if not exe or (Path(exe).suffix.lower() in {".cmd", ".bat"}):
                raise ValueError("installed omp executable not found")
            raw = subprocess.run([exe, "stats", "--json"], check=True, stdout=subprocess.PIPE,
                                 stderr=subprocess.DEVNULL, timeout=30).stdout
        before = json.loads(args.before.read_bytes()) if args.before else None
        outcome = report(rollup(json.loads(raw)), before)
    except (OSError, ValueError, KeyError, TypeError, subprocess.SubprocessError) as exc:
        print(json.dumps({"error": type(exc).__name__, "message": "cannot compare the local usage snapshots"}))
        return 2
    print(json.dumps(outcome, allow_nan=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
