"""Audit OMP request and cache cohorts and reconcile exact Pixel receipts; no inference."""

import argparse
import datetime as dt
import hashlib
import http.client
import json
import os
import re
import sqlite3
from contextlib import closing
from fractions import Fraction
from pathlib import Path

from cache_report import MODELS, cache_ratio, valid_number

HASH = re.compile(r"[a-f0-9]{64}\Z")
PIXEL_PROVENANCE = "pixel-api-log-token"
QUOTA_PER_USD = 500_000


def stamp(value):
    t = dt.datetime.fromisoformat(value)
    if t.tzinfo is None:
        raise ValueError("provide an ISO timestamp with a timezone")
    return int(t.timestamp() * 1000)


def live_receipts():
    token = os.environ.get("PIXEL_API_KEY", "").strip()
    if not token:
        raise ValueError("PIXEL_API_KEY is absent")
    # Do not use redirects, process arguments, prompts or persisted account credentials.
    with closing(http.client.HTTPSConnection("api.ai-pixel.online", timeout=10)) as client:
        client.request("GET", "/api/log/token", headers={"Authorization": "Bearer " + token,
                                                          "Accept": "application/json"})
        response = client.getresponse()
        if response.status != 200:
            raise ValueError(f"Pixel token log HTTP {response.status}")
        body = response.read(16_000_001)
    if len(body) > 16_000_000:
        raise ValueError("Pixel token log exceeds the read limit")
    result = json.loads(body)
    if result.get("success") is not True or not isinstance(result.get("data"), list):
        raise ValueError("Pixel token log is unavailable for this key")
    return result["data"]


def receipt_hash(value):
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def exact_billing(rows, wanted):
    found, ambiguous = {}, set()
    summaries = {}
    for row in rows:
        if not isinstance(row, dict) or row.get("type") != 2 or row.get("model_name") not in MODELS:
            continue
        req, quota = row.get("request_id"), row.get("quota")
        if not isinstance(req, str) or not req or type(quota) is not int or quota < 0:
            continue
        req_hash = receipt_hash(req)
        if req_hash in ambiguous or req_hash in found:
            ambiguous.add(req_hash)
            found.pop(req_hash, None)
            continue
        other = row.get("other") or {}
        if isinstance(other, str):
            try:
                other = json.loads(other)
            except json.JSONDecodeError:
                other = {}
        other = other if isinstance(other, dict) else {}
        group, channel = row.get("group"), row.get("channel")
        route = receipt_hash(json.dumps([group, channel], ensure_ascii=False)) if (
            isinstance(group, str) and bool(group) and type(channel) is int and channel > 0
        ) else None
        found[req_hash] = {
            "request_sha256": req_hash, "model": row["model_name"], "quota": quota,
            "created_at": row.get("created_at") if type(row.get("created_at")) is int else None,
            "route_mismatch": bool(row.get("upstream_model_mismatch")),
            "route_fingerprint": route,
            "prompt_total": row.get("prompt_tokens") if type(row.get("prompt_tokens")) is int else None,
            "cache_read": other.get("cache_tokens") if type(other.get("cache_tokens")) is int else None,
            "cache_write": other.get("cache_write_tokens") if type(other.get("cache_write_tokens")) is int else (
                other.get("cache_creation_tokens") if type(other.get("cache_creation_tokens")) is int else None),
            "output": row.get("completion_tokens") if type(row.get("completion_tokens")) is int else None,
        }
    for row in found.values():
        totals = summaries.setdefault(row["model"], {"receipts": 0, "gross_quota": 0, "usage_receipts": 0,
                                                       "prompt_total": 0, "cache_read": 0, "write_reported": 0})
        totals["receipts"] += 1
        totals["gross_quota"] += row["quota"]
        i, r = row["prompt_total"], row["cache_read"]
        if i is not None and r is not None and 0 <= r <= i:
            totals["usage_receipts"] += 1
            totals["prompt_total"] += i
            totals["cache_read"] += r
        totals["write_reported"] += row["cache_write"] is not None
    for item in summaries.values():
        item["gross_usd_equivalent"] = item["gross_quota"] / QUOTA_PER_USD
        item["read_rate_for_observed_usage"] = item["cache_read"] / item["prompt_total"] if item["prompt_total"] else None
    return {"source": PIXEL_PROVENANCE, "scope": "recent token-scoped rows; gross consumption, not net of refunds",
            "models": summaries, "matched": [found[i] for i in sorted(wanted & found.keys())],
            "unmatched": sorted(wanted - found.keys()), "ambiguous_receipts": len(ambiguous)}


def history(db_path, since, until):
    sql = """
        WITH eligible AS (
          SELECT id, session_file, provider, model, agent_type, purpose, timestamp, stop_reason,
            input_tokens, cache_read_tokens, cache_write_tokens, output_tokens, cost_total, cost_unpriced,
            input_tokens+cache_read_tokens+cache_write_tokens AS prompt_total
          FROM messages WHERE provider='pixel' AND model IN ('gpt-6.2-sol','gpt-6.2-astra')
        ), timing AS (
          SELECT id, lag(timestamp) OVER (PARTITION BY session_file, model ORDER BY timestamp,id) AS previous
          FROM eligible WHERE purpose IS NULL AND prompt_total>0
        ), grouped AS (
          SELECT eligible.*, CASE
            WHEN purpose IS NOT NULL THEN 'side_request'
            WHEN prompt_total=0 THEN 'usage_absent'
            WHEN previous IS NULL THEN 'first_observed'
            WHEN timestamp-previous<=30000 THEN '<=30s'
            WHEN timestamp-previous<=120000 THEN '30s–2m'
            WHEN timestamp-previous<=1800000 THEN '2–30m'
            ELSE '>30m' END AS cohort
          FROM eligible LEFT JOIN timing USING(id) WHERE timestamp>=? AND timestamp<?
        )
        SELECT model, agent_type AS lane, coalesce(purpose,'primary') AS purpose, cohort,
          count(*) AS requests, sum(CASE WHEN stop_reason IN ('error','aborted') THEN 1 ELSE 0 END) AS error_or_abort,
          sum(CASE WHEN prompt_total>0 THEN 1 ELSE 0 END) AS input_usage_observed,
          sum(input_tokens) AS ordinary, sum(cache_read_tokens) AS cache_read, sum(cache_write_tokens) AS cache_write,
          sum(output_tokens) AS output, sum(CASE WHEN prompt_total>=272000 THEN 1 ELSE 0 END) AS at_least_272k,
          sum(cost_total) AS omp_estimated_usd, sum(cost_unpriced) AS unpriced_requests
        FROM grouped GROUP BY model,lane,purpose,cohort ORDER BY model,lane,purpose,cohort
    """
    with closing(sqlite3.connect(db_path.resolve(strict=True).as_uri() + "?mode=ro", uri=True)) as db:
        db.row_factory = sqlite3.Row
        rows = [dict(row) for row in db.execute(sql, (since, until))]
    for row in rows:
        row["token_cache_read_rate"] = cache_ratio(row["ordinary"], row["cache_read"], row["cache_write"])
    return {"source": "OMP stats messages, read-only", "since_epoch_ms": since or None,
            "until_epoch_ms_exclusive": until if until < 2**63 - 1 else None,
            "cohorts": rows, "limits": "time gap is log ordering, not server TTL; estimate is not a bill"}


def lifecycle(db_path, since, until):
    """Read aggregate usage and tool metadata in one SQLite snapshot, without transcript contents."""
    models = "provider='pixel' AND model IN ('gpt-6.2-sol','gpt-6.2-astra')"
    before = f"{models} AND timestamp<:until"
    window = f"{before} AND timestamp>=:since"
    prompt = "(input_tokens+cache_read_tokens+cache_write_tokens)"
    failed = "stop_reason IN ('error','aborted')"
    params = {"since": since, "until": until}
    with closing(sqlite3.connect(db_path.resolve(strict=True).as_uri() + "?mode=ro", uri=True)) as db:
        db.row_factory = sqlite3.Row
        db.execute("BEGIN")

        def rows(sql):
            return [dict(row) for row in db.execute(sql, params)]

        requests = rows(f"""
            SELECT model,agent_type AS lane,purpose,COUNT(*) AS records,
              COUNT(DISTINCT session_file) AS transcripts,
              COUNT(CASE WHEN {prompt}+output_tokens>0 THEN 1 END) AS metered_records,
              COUNT(CASE WHEN {failed} THEN 1 END) AS error_or_abort,
              COUNT(CASE WHEN {failed} AND {prompt}+output_tokens=0 THEN 1 END) AS error_or_abort_without_usage,
              SUM(input_tokens) AS ordinary,SUM(cache_read_tokens) AS cache_read,SUM(cache_write_tokens) AS cache_write,
              SUM(output_tokens) AS output,SUM(cost_total) AS omp_estimated_usd,SUM(cost_unpriced) AS unpriced_records
            FROM messages WHERE {window} GROUP BY model,lane,purpose
            ORDER BY omp_estimated_usd DESC,model,lane,purpose
        """)
        regular = rows(f"""
            WITH ordered AS (
              SELECT model,agent_type AS lane,session_file,timestamp,{prompt} AS prompt_tokens,
                COALESCE(NULLIF(service_tier,''),'unreported') AS service_tier,cache_read_tokens,
                LAG(timestamp) OVER prior AS previous_at,LAG(entry_id) OVER prior AS previous_entry,
                LAG(cache_read_tokens) OVER prior AS previous_read
              FROM messages WHERE {before} AND purpose IS NULL AND {prompt}>0
              WINDOW prior AS (PARTITION BY session_file,model,agent_type ORDER BY timestamp,id)
            ), tool_turns AS (
              SELECT session_file,entry_id,SUM(result_chars) AS chars,MAX(is_error) AS had_error
              FROM tool_calls WHERE {before} GROUP BY session_file,entry_id
            ), classified AS (
              SELECT o.*, CASE WHEN previous_at IS NULL THEN 'first_observed'
                WHEN timestamp-previous_at<=30000 THEN '<=30s'
                WHEN timestamp-previous_at<=120000 THEN '30s–2m'
                WHEN timestamp-previous_at<=1800000 THEN '2–30m' ELSE '>30m' END AS gap,
                CASE WHEN prompt_tokens<32000 THEN '<32k' WHEN prompt_tokens<96000 THEN '32–96k'
                WHEN prompt_tokens<272000 THEN '96–272k' ELSE '>=272k' END AS size,
                CASE WHEN previous_at IS NULL THEN 'first_observed' WHEN t.entry_id IS NULL THEN 'no_tool_rows'
                WHEN t.had_error THEN 'tool_error' WHEN t.chars>=10000 THEN '>=10k_chars' ELSE '<10k_chars' END AS prior_tools,
                (cache_read_tokens=0 AND previous_read>0 AND timestamp-previous_at<=30000) AS short_gap_read_drop
              FROM ordered o LEFT JOIN tool_turns t ON t.session_file=o.session_file AND t.entry_id=o.previous_entry
              WHERE o.timestamp>=:since
            )
            SELECT model,lane,service_tier,gap,size,prior_tools,COUNT(*) AS records,
              COUNT(DISTINCT session_file) AS transcripts,SUM(prompt_tokens) AS prompt_tokens,
              SUM(cache_read_tokens) AS cache_read,COUNT(CASE WHEN cache_read_tokens=0 THEN 1 END) AS zero_reads,
              COUNT(CASE WHEN short_gap_read_drop THEN 1 END) AS short_gap_read_drops,
              SUM(CASE WHEN short_gap_read_drop THEN prompt_tokens ELSE 0 END) AS short_gap_read_drop_input
            FROM classified GROUP BY model,lane,service_tier,gap,size,prior_tools
            ORDER BY model,lane,service_tier,gap,size,prior_tools
        """)
        tools = rows(f"""
            SELECT agent_type AS lane,tool_name,COUNT(*) AS calls,SUM(args_chars) AS arg_chars,
              SUM(result_chars) AS result_chars,SUM(is_error) AS errors,
              COUNT(CASE WHEN result_chars>=10000 THEN 1 END) AS large_results,
              SUM(CASE WHEN result_chars>=10000 THEN result_chars ELSE 0 END) AS large_result_chars
            FROM tool_calls WHERE {window} GROUP BY lane,tool_name ORDER BY result_chars DESC,lane,tool_name
        """)
    for group in regular:
        group["token_cache_read_rate"] = group["cache_read"] / group["prompt_tokens"]
    return {"source": "OMP stats messages and tool_calls, read-only",
            "since_epoch_ms": since or None, "until_epoch_ms_exclusive": until if until < 2**63 - 1 else None,
            "request_groups": requests, "regular_cohorts": regular, "tool_groups": tools,
            "limits": "metered rows are not physical attempts or accepted deliverables; estimates are not bills; "
                      "previous means previous metered regular row in the same transcript/model/lane; "
                      "gaps are log gaps, not TTL; tool characters are not tokens or confirmed wire input"}


def episodes(db_path, since, until):
    """Find short-gap Sol main read drops, retaining both observed neighbors."""
    sql = """
        WITH main AS (
          SELECT id,session_file,entry_id,timestamp,stop_reason,service_tier,cost_total,
            input_tokens+cache_read_tokens+cache_write_tokens AS prompt_tokens,cache_read_tokens
          FROM messages WHERE provider='pixel' AND model='gpt-6.2-sol' AND agent_type='main'
            AND purpose IS NULL AND timestamp<:until AND input_tokens+cache_read_tokens+cache_write_tokens>0
        ), neighbors AS (
          SELECT *,LAG(id) OVER prior AS previous_id,LEAD(id) OVER prior AS following_id
          FROM main WINDOW prior AS (PARTITION BY session_file ORDER BY timestamp,id)
        )
        SELECT missed.timestamp AS at_ms,missed.timestamp-prior.timestamp AS gap_ms,
          later.timestamp-missed.timestamp AS following_gap_ms,missed.stop_reason,missed.service_tier,
          prior.prompt_tokens AS previous_prompt,prior.cache_read_tokens AS previous_read,
          missed.prompt_tokens,missed.cache_read_tokens AS indexed_cache_read,
          later.prompt_tokens AS following_prompt,later.cache_read_tokens AS following_read,
          missed.cost_total AS omp_estimated_usd,
          (SELECT SUM(t.result_chars) FROM tool_calls t WHERE t.session_file=prior.session_file
            AND t.entry_id=prior.entry_id AND t.timestamp<:until) AS previous_tool_chars,
          (SELECT COUNT(*) FROM messages m WHERE m.session_file=missed.session_file AND m.purpose IS NOT NULL
            AND m.timestamp>prior.timestamp AND m.timestamp<missed.timestamp) AS intervening_side_records,
          (SELECT COUNT(*) FROM user_messages u WHERE u.session_file=missed.session_file
            AND u.timestamp>prior.timestamp AND u.timestamp<missed.timestamp) AS intervening_user_records,
          (SELECT COUNT(*) FROM snapcompact_compactions c WHERE c.session_file=missed.session_file
            AND c.timestamp BETWEEN prior.timestamp AND missed.timestamp) AS intervening_snapcompact_records
        FROM neighbors missed JOIN main prior ON prior.id=missed.previous_id
        LEFT JOIN main later ON later.id=missed.following_id
        WHERE missed.timestamp>=:since AND missed.timestamp-prior.timestamp<=30000
          AND prior.cache_read_tokens>0 AND missed.cache_read_tokens=0
        ORDER BY missed.timestamp,missed.id
    """
    with closing(sqlite3.connect(db_path.resolve(strict=True).as_uri() + "?mode=ro", uri=True)) as db:
        db.row_factory = sqlite3.Row
        records = [dict(row) for row in db.execute(sql, {"since": since, "until": until})]
    return {"source": "OMP stats, read-only; Sol main, previous positive cache read within 30s",
            "since_epoch_ms": since or None, "until_epoch_ms_exclusive": until if until < 2**63 - 1 else None,
            "episodes": records,
            "limits": "indexed zero can mean missing provider usage detail; no physical attempt or billed route identity; "
                      "neighbors are log order, not cache TTL; related episodes may share neighbors; "
                      "zero indexed events does not rule out unrecorded context changes"}


def assess(contrast, candidate, allocation, billing):
    """Compare paid, quality-matched arms. A result does not grant promotion."""
    candidates = contrast["candidates"]
    if candidate not in candidates:
        raise ValueError("unknown candidate for this contrast")
    candidate_slot = candidates.index(candidate) + 1
    comparisons = (contrast.get("report") or {}).get(candidate) or {}
    reps = contrast["repeats"]
    no_loss = all(p["losses"] == 0 for p in comparisons.get("pairs", []))
    evidence = {"candidate": candidate, "quality_pairs": comparisons.get("pairs", []), "promotion_changed": False}
    if (contrast["status"] != "complete" or comparisons.get("repeats_graded") != reps
            or len(evidence["quality_pairs"]) != reps):
        return {**evidence, "decision": "unverified_quality"}
    if not no_loss:
        return {**evidence, "decision": "quality_regression"}
    if allocation.get("contrast") != contrast["id"] or allocation.get("all_billed_attempts_attested") is not True:
        return {**evidence, "decision": "unverified_cost_coverage"}
    if billing.get("source") != PIXEL_PROVENANCE:
        raise ValueError("billing must be reconciled from exact Pixel receipts")
    charges = {p["request_sha256"]: p for p in billing["matched"]}
    if len(charges) != len(billing["matched"]):
        raise ValueError("duplicate billing receipt")
    slot_rows = {}
    metered_rows = {}
    attest_metering = allocation.get("all_attempts_metered") is True
    seen = set()
    routes = {}
    observed_ids = {(o["repeat"], o["slot"]): o["provider_request_sha256"]
                    for o in contrast["observations"] if "provider_request_sha256" in o}
    model = "gpt-6.2-" + contrast["model"]
    expected = {(r, s) for r in range(1, reps+1) for s in (0, candidate_slot)}
    for record in allocation["rollouts"]:
        key = (record["repeat"], record["slot"])
        ids = record["request_sha256"]
        if (not isinstance(ids, list) or not ids or key not in expected or key in slot_rows
                or not all(isinstance(h, str) and HASH.fullmatch(h) for h in ids)
                or len(set(ids)) != len(ids) or bool(seen.intersection(ids))):
            raise ValueError("invalid rollout assignment or reused receipt")
        if key in observed_ids and observed_ids[key] not in ids:
            return {**evidence, "decision": "unverified_rollout_link"}
        matching = [charges.get(i) for i in ids]
        if any(r is None or r["model"] != model or r["route_mismatch"] or type(r.get("quota")) is not int
               or r["quota"] < 0 for r in matching):
            return {**evidence, "decision": "unverified_exact_charges"}
        trial_routes = {r.get("route_fingerprint") for r in matching}
        if len(trial_routes) != 1 or None in trial_routes:
            return {**evidence, "decision": "unverified_billed_route"}
        routes[key] = next(iter(trial_routes))
        slot_rows[key] = sum(r["quota"] for r in matching)
        if attest_metering and all(type(row.get(field)) is int and row[field] >= 0
                                  for row in matching for field in ("prompt_total", "output")):
            metered_rows[key] = sum(row["prompt_total"] + row["output"] for row in matching)
        seen.update(ids)
    if slot_rows.keys() != expected:
        return {**evidence, "decision": "unverified_cost_coverage"}
    if any(routes[r, 0] != routes[r, candidate_slot] for r in range(1, reps+1)):
        return {**evidence, "decision": "different_billed_route"}
    stats = {o["slot"]: o for o in contrast["efficiency"]}
    axes = []
    for s, score_key in ((0, "baseline_correct"), (candidate_slot, "candidate_correct")):
        report = stats[s]
        if report["usage_observations"] != reps:
            return {**evidence, "decision": "unverified_token_coverage"}
        if any(not valid_number(o.get("seconds")) or o.get("answer_present") is not True
               or type(o.get("tokens", {}).get("output")) is not int
               for o in contrast["observations"] if o["slot"] == s):
            return {**evidence, "decision": "unverified_answer_or_time_coverage"}
        score = sum(p[score_key] for p in evidence["quality_pairs"])
        accepted = sum(p[score_key] == contrast["size"] for p in evidence["quality_pairs"])
        quota = sum(slot_rows[r, s] for r in range(1, reps+1))
        metered = sum(metered_rows[r, s] for r in range(1, reps+1)) if metered_rows.keys() == expected else None
        axes.append({"slot": s, "correct_cases": score, "accepted_deliverables": accepted, "actual_gross_quota": quota,
                     "quota_per_accepted_deliverable": quota / accepted if accepted else None,
                     "gateway_total_tokens_all_attempts": metered,
                     "gateway_tokens_per_accepted_deliverable": metered / accepted if metered is not None and accepted else None,
                     "seconds_per_accepted_deliverable": report["elapsed_seconds"] / accepted if accepted else None,
                     "uncached_input": report["observed_uncached_input_tokens"],
                     "observed_total_tokens": sum(report[k] for k in ("observed_uncached_input_tokens",
                         "observed_cache_read_tokens", "observed_cache_write_tokens", "observed_output_tokens")),
                     "elapsed_seconds": report["elapsed_seconds"], "cache_read_rate": report["token_cache_read_rate_on_measured"]})
    a, b = axes
    if not a["accepted_deliverables"] or not b["accepted_deliverables"]:
        return {**evidence, "axes": axes, "decision": "no_accepted_deliverable_in_at_least_one_arm"}
    if metered_rows.keys() != expected:
        return {**evidence, "axes": axes, "decision": "unverified_all_attempt_token_coverage", "cost_source": PIXEL_PROVENANCE}
    minimize = ("actual_gross_quota", "quota_per_accepted_deliverable", "gateway_total_tokens_all_attempts", "elapsed_seconds")
    changes = [b[k] - a[k] for k in minimize] + [a["correct_cases"] - b["correct_cases"]]
    if all(n == 0 for n in changes):
        decision = "tie"
    elif all(n <= 0 for n in changes):
        decision = "candidate_dominates_observed_axes"
    elif all(n >= 0 for n in changes):
        decision = "baseline_dominates_observed_axes"
    else:
        decision = "tradeoff"
    return {**evidence, "axes": axes, "decision": decision, "cost_source": PIXEL_PROVENANCE}


ARMS = ("baseline", "candidate")
LANES = {"main-context", "subagent-context", "advisor"}


def fingerprint(value):
    if not isinstance(value, str) or not HASH.fullmatch(value):
        raise ValueError("expected a SHA-256 fingerprint")
    return value


def ids(values):
    if (not isinstance(values, list) or any(not isinstance(v, str) or not v for v in values)
            or len(set(values)) != len(values)):
        raise ValueError("expected a unique list of identifiers")
    return set(values)


def counter(value):
    return value if type(value) is int and value >= 0 else None


def frozen_stratum(pair):
    model, lane, effort, route = (pair[k] for k in ("model", "lane", "effort", "route_fingerprint"))
    if model not in MODELS or lane not in LANES or effort != "max":
        raise ValueError("unsupported rollout stratum")
    return model, lane, effort, fingerprint(route)


def rollout_arm(record, charges, seen, prior_ids, stratum, support_routes, deliverables):
    model, lane, effort, route = stratum
    assigned = record.get("attempts", [])
    id_set = ids(assigned)
    if seen & id_set or prior_ids & id_set:
        raise ValueError("physical attempt reused across arms, pairs or frozen observations")
    seen.update(fingerprint(i) for i in assigned)
    focal = record.get("focal_request_sha256")
    if focal is not None and fingerprint(focal) not in id_set:
        raise ValueError("focal request is not assigned to this arm")
    matching = [charges[i] for i in assigned if i in charges]
    coverage = bool(assigned) and record.get("all_attempts_attested") is True and len(matching) == len(assigned)
    quotas = [counter(r.get("quota")) for r in matching]
    observed_quota = sum(q for q in quotas if q is not None) if any(q is not None for q in quotas) else None
    quota = observed_quota if coverage and None not in quotas else None
    usage = [(counter(r.get("prompt_total")), counter(r.get("output"))) for r in matching]
    tokens = (sum(p + o for p, o in usage) if coverage and record.get("all_attempts_metered") is True
              and all(p is not None and o is not None for p, o in usage) else None)
    first = charges.get(focal, {})
    measured = {k: counter(first.get(k)) for k in ("prompt_total", "cache_read", "cache_write")}
    p, r, w = measured.values()
    share = Fraction(r, p) if p and r is not None and r <= p else None
    ordinary = p - r - w if share is not None and w is not None and r + w <= p else None
    focal_expected = (first.get("model") == model and first.get("route_fingerprint") == route
                      and first.get("route_mismatch") is False and record.get("lane") == lane and record.get("effort") == effort)
    arm_expected = focal_expected and all(
        row.get("route_mismatch") is False and (row.get("model"), row.get("route_fingerprint")) in support_routes
        for row in matching)
    accepted = None if record.get("accepted") is None else ids(record["accepted"])
    if accepted is not None and not accepted <= deliverables:
        raise ValueError("accepted result not in the frozen inventory")
    n = len(accepted) if accepted is not None else None
    elapsed = record.get("seconds")
    return {"focal_request_sha256": focal, "prefix_lost": record.get("prefix_lost"), "focal_route_matched": focal_expected,
            "all_routes_matched": arm_expected, "attempts": len(assigned) if coverage else None,
            "assigned_attempts": len(assigned), "matched_attempts": len(matching),
            "observed_focal_model": first.get("model"), "observed_focal_route": first.get("route_fingerprint"),
            "observed_gross_quota": observed_quota, "gross_quota": quota, "all_attempt_tokens": tokens,
            "accepted": sorted(accepted) if accepted is not None else None,
            "quota_per_accepted": quota / n if quota is not None and n else None,
            "complete": record.get("complete") is True, "quality_veto": record.get("quality_veto"),
            "seconds": elapsed if valid_number(elapsed) else None,
            "billing_tier": record.get("billing_tier"), **measured, "ordinary_input": ordinary,
            "cache_read_share": float(share) if share is not None else None}, share


def rollout_report(frozen_bytes, observations, billing):
    """Assess a natural paired rollout without letting realized prefix survival select the warm cohort."""
    frozen = json.loads(frozen_bytes)
    digest = hashlib.sha256(frozen_bytes).hexdigest()
    if (frozen["schema"] != 1 or observations["schema"] != 1 or observations["cohort_sha256"] != digest
            or billing.get("source") != PIXEL_PROVENANCE or not isinstance(frozen["pairs"], list) or not frozen["pairs"]):
        raise ValueError("expected frozen cohort, bound observations and exact Pixel receipts")
    governance = frozen.get("governance")
    if governance is not None:
        margins = governance.get("noninferiority_ppm") if isinstance(governance, dict) else None
        if not isinstance(margins, dict) or set(margins) != {"seconds", "tokens"} or any(
            type(value) is not int or not 0 <= value <= 250_000 for value in margins.values()
        ):
            raise ValueError("freeze the time and token noninferiority margins before pairing")
    charges = {fingerprint(r["request_sha256"]): r for r in billing["matched"]}
    if len(charges) != len(billing["matched"]):
        raise ValueError("duplicate billing receipt")
    seen, prior_ids, registered = set(), set(), set()
    pair_ids = ids([p["id"] for p in frozen["pairs"]])
    measured = observations["pairs"]
    if not isinstance(measured, dict) or not measured.keys() <= pair_ids:
        raise ValueError("observations cannot add pairs after freezing")

    def prior_status(sample, pair, stratum):
        if sample is None:
            return None
        prior_ids.add(fingerprint(sample["request_sha256"]))
        read = counter(sample.get("cache_read"))
        return (read > 0 if read is not None and sample.get("checkpoint_sha256") == pair["checkpoint_sha256"]
                and frozen_stratum(sample) == stratum else None)

    pre = []
    for pair in frozen["pairs"]:
        stratum = frozen_stratum(pair)
        fingerprint(pair["checkpoint_sha256"])
        obligations = ids(pair["deliverables"])
        if not obligations or registered & obligations:
            raise ValueError("freeze distinct nonempty deliverables per pair")
        registered.update(obligations)
        priors = [prior_status(pair["prior"].get(arm), pair, stratum) for arm in ARMS]
        warm = None if None in priors else all(priors)
        routes = {(stratum[0], stratum[3])}
        for model, route in pair.get("support_routes", {}).items():
            if model not in MODELS or model == stratum[0]:
                raise ValueError("support routes must name another frozen model")
            routes.add((model, fingerprint(route)))
        pre.append((pair, stratum, obligations, warm, routes))

    rows, consecutive, comparable = [], {}, {}
    stop = cache_gap = review = quality_loss = quality_gap = coverage_gap = False
    for pair, stratum, obligations, warm, routes in pre:
        observed = measured.get(pair["id"], {})
        results, shares = zip(*(rollout_arm(observed.get(arm, {}), charges, seen, prior_ids, stratum, routes, obligations)
                               for arm in ARMS))
        a, b = results
        d = shares[0] - shares[1] if None not in shares and a["focal_route_matched"] and b["focal_route_matched"] else None
        loss = d > Fraction(1, 20) if d is not None else None
        def delta(field):
            return b[field] - a[field] if a[field] is not None and b[field] is not None else None

        read_delta = delta("cache_read")
        if warm is True:
            comparable.setdefault(stratum, 0)
            if d is not None:
                comparable[stratum] += 1
            cache_gap |= d is None or any(type(r["prefix_lost"]) is not bool or r["ordinary_input"] is None for r in results)
            consecutive[stratum] = consecutive.get(stratum, 0) + 1 if loss else 0
            stop |= consecutive[stratum] >= 2
            review |= b["prefix_lost"] is True or loss is True or (read_delta is not None and read_delta < 0)
        elif warm is None:
            cache_gap = True
        quality_loss |= any(r["quality_veto"] is True for r in results) or (
            a["accepted"] is not None and b["accepted"] is not None and not set(a["accepted"]) <= set(b["accepted"]))
        quality_gap |= any(not r["complete"] or r["accepted"] is None
                           or (governance is None and set(r["accepted"]) != obligations)
                           or r["quality_veto"] is not False for r in results)
        coverage_gap |= any(not r["all_routes_matched"] or any(r[k] is None for k in
                            ("attempts", "gross_quota", "all_attempt_tokens", "seconds")) for r in results)
        rows.append({"id": pair["id"], "checkpoint_sha256": pair["checkpoint_sha256"], "warm_eligible": warm,
                     "model": stratum[0], "lane": stratum[1], "effort": stratum[2], "route_fingerprint": stratum[3],
                     "baseline": a, "candidate": b, "read_share_loss_pp": float(d * 100) if d is not None else None,
                     "loss_over_five_points": loss if warm is True else None,
                     "cache_read_delta": read_delta, "ordinary_input_delta": delta("ordinary_input"),
                     "prompt_denominator_delta": delta("prompt_total")})

    def totals(arm):
        results = [row[arm] for row in rows]
        total = {k: sum(r[k] for r in results) if all(r[k] is not None for r in results) else None
                 for k in ("attempts", "gross_quota", "all_attempt_tokens", "seconds")}
        n = sum(len(r["accepted"]) for r in results) if all(r["accepted"] is not None for r in results) else None
        return {**total, "accepted": n, **{k + "_per_accepted": total[k] / n if n and total[k] is not None else None
                                           for k in ("gross_quota", "all_attempt_tokens", "seconds")}}
    def meets_governance(a, b):
        seconds, tokens = a["seconds"], a["all_attempt_tokens"]
        if not seconds or not tokens:
            return False
        new_seconds, new_tokens = b["seconds"], b["all_attempt_tokens"]
        seconds_ok = new_seconds * 1_000_000 <= seconds * (1_000_000 + margins["seconds"])
        tokens_ok = new_tokens * 1_000_000 <= tokens * (1_000_000 + margins["tokens"])
        return (new_seconds * 5 <= seconds * 4 and tokens_ok) or (new_tokens * 5 <= tokens * 4 and seconds_ok)


    a, b = map(totals, ARMS)
    warm_gap = cache_gap or not comparable or any(n < 2 for n in comparable.values())
    cache_gate = ("pause_warm_share_loss" if stop else "unverified" if warm_gap else
                  "review_prefix_or_read_loss" if review else "no_stop_observed")
    if quality_loss:
        efficiency = "quality_regression"
    elif quality_gap or coverage_gap or not a["all_attempt_tokens"]:
        efficiency = "unverified"
    elif governance is not None:
        efficiency = ("unverified" if not a["accepted"] or not b["accepted"] else
                      "observed_thresholds_met" if meets_governance(a, b) else "thresholds_not_met")
    elif (b["all_attempt_tokens"] * 10 <= a["all_attempt_tokens"] * 9 and
          all(b[k] <= a[k] for k in ("gross_quota", "attempts", "seconds"))):
        efficiency = "observed_thresholds_met"
    else:
        efficiency = "thresholds_not_met"
    if quality_loss or stop:
        decision = "pause"
    elif quality_gap or coverage_gap or warm_gap:
        decision = "unverified"
    elif review:
        decision = "review_cache_regression"
    else:
        decision = efficiency
    accepted_units = sum(len(row[0]["deliverables"]) for row in pre)
    acceptance = {arm: {"pairs": len(pre), "assigned": accepted_units, "accepted": arm_totals["accepted"],
                        "fully_accepted_pairs": sum(row[arm]["accepted"] == sorted(frozen_pair["deliverables"])
                                                    for row, (frozen_pair, *_rest) in zip(rows, pre))}
                  for arm, arm_totals in zip(ARMS, (a, b))}
    return {"cohort_sha256": digest, "decision": decision, "cache_gate": cache_gate, "efficiency_gate": efficiency,
            "coverage_gap": coverage_gap, "warm_coverage_gap": warm_gap, "pairs": rows,
            "totals": dict(zip(ARMS, (a, b))), "acceptance": acceptance, "promotion_changed": False}


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    for name in ("history", "lifecycle", "episodes"):
        local = sub.add_parser(name)
        local.add_argument("--db", type=Path, help="indexed stats.db; defaults only inside a selected Research Ultra profile")
        local.add_argument("--since", type=stamp, default=0)
        local.add_argument("--until", type=stamp, default=2**63 - 1)
    bill = sub.add_parser("billing")
    bill.add_argument("--trace", type=Path, action="append", default=[])
    rollout = sub.add_parser("rollout", help="report frozen paired cache and all-attempt outcomes without network access")
    rollout.add_argument("cohort", type=Path)
    rollout.add_argument("observations", type=Path)
    rollout.add_argument("receipts", type=Path, help="saved exact billing report; never fetches provider data")
    args = parser.parse_args()
    if args.command in ("history", "lifecycle", "episodes") and args.db is None:
        selected = os.environ.get("OMP_RESEARCH_STATS_DB")
        if not selected or not Path(selected).is_absolute():
            parser.error("no Research Ultra profile selected; use research_ultra.py audit or supply --db")
        args.db = Path(selected)
        if not args.db.is_file():
            parser.error("the selected profile has no indexed stats.db; run 'launch -- stats --json' in that profile")
    try:
        if args.command == "history":
            result = history(args.db, args.since, args.until)
        elif args.command == "lifecycle":
            result = lifecycle(args.db, args.since, args.until)
        elif args.command == "episodes":
            result = episodes(args.db, args.since, args.until)
        elif args.command == "rollout":
            result = rollout_report(args.cohort.read_bytes(), json.loads(args.observations.read_bytes()),
                                    json.loads(args.receipts.read_bytes()))
        else:
            wanted = set()
            for path in args.trace:
                with path.open(encoding="utf-8") as stream:
                    for line in stream:
                        frame = json.loads(line)
                        if isinstance(frame, dict) and frame.get("kind") == "http":
                            wanted.update(h for h in frame.get("request_sha256", []) if isinstance(h, str) and HASH.fullmatch(h))
            result = exact_billing(live_receipts(), wanted)
    except (AttributeError, KeyError, OSError, ValueError, TypeError, sqlite3.Error, http.client.HTTPException) as exc:
        # This CLI may parse a provider or trace error containing user data; do not echo it.
        print(json.dumps({"error": type(exc).__name__, "message": "cache audit input or source unavailable"}))
        return 2
    print(json.dumps(result, ensure_ascii=True, allow_nan=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
