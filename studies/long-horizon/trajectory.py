"""Offline analysis and independent gates for the long-horizon trajectory study."""

import argparse
import hashlib
import json
import sqlite3
from contextlib import closing
from pathlib import Path

RECORDS = {
    "online-context": "studies/online-context/RESULTS.json",
    "native-rollover": "studies/native-rollover/RESULTS.json",
    "filip-carry": "studies/production-optimization/filip-live-result-0.1.9.json",
    "pontius": "studies/production-optimization/pontius-harness-result-0.1.9.json",
    "procedure-transfer": "studies/context-research/HARNESS-RESULTS.json",
    "live-publication": "studies/context-research/CLM-RESULTS.json",
}


def digest(data):
    return hashlib.sha256(data).hexdigest()


def emit(file, record):
    with file.open("x", encoding="utf-8", newline="\n") as stream:
        json.dump(record, stream, ensure_ascii=True, allow_nan=False, indent=2)
        stream.write("\n")


def original(root, key):
    return json.loads((root / RECORDS[key]).read_bytes())


def facts(root):
    rollover = original(root, "native-rollover")["arms"]
    carry = original(root, "filip-carry")["arms"]
    pontius = original(root, "pontius")["arms"]
    transfer = original(root, "procedure-transfer")
    return {
        "rollover_delta_quota": rollover["rollover"]["meter"]["quota"] - rollover["append"]["meter"]["quota"],
        "carry_delta_quota": carry["carry"]["quota"] - carry["native"]["quota"],
        "pontius_delta_reasoning": pontius["cpu"]["reasoning_tokens"] - pontius["native"]["reasoning_tokens"],
        "transfer_changed_policy": transfer["transfer"]["policy_changed_by_experience"],
        "independent_holdout_cost_pairs": transfer["holdout"]["matched_quality_and_cost_pairs"],
    }


def prepare(root, scratch):
    evidence = scratch / "work" / "evidence"
    plan = []
    for key, rel in RECORDS.items():
        raw = (root / rel).read_bytes()
        with (evidence / f"{key}.json").open("xb") as stream:
            stream.write(raw)
        plan.append({"id": key, "sha256": digest(raw), "bytes": len(raw)})
    emit(scratch / "import.json", plan)
    return {"originals": len(plan), "original_bytes": sum(r["bytes"] for r in plan), "import_sha256": digest((scratch / "import.json").read_bytes())}


def cached_prefix_bounds(db, prompt, where, before_ms):
    """Optimistic no-overhead scenario, not a reconstruction of provider billing."""
    query = f"""
        SELECT session_file,timestamp,{prompt} AS prompt,cache_read_tokens
        FROM messages WHERE {where} AND model='gpt-6.2-sol' AND agent_type='main'
        ORDER BY session_file,timestamp,id
    """
    episodes, current = [], []
    previous = None
    for row in db.execute(query, (before_ms,)):
        if (previous is not None and (row["session_file"] != previous["session_file"] or
                                     row["timestamp"] - previous["timestamp"] > 30000)):
            if current:
                episodes.append(current)
            current = []
        if current or row["prompt"] >= 272000:
            current.append(row["cache_read_tokens"])
        previous = row
    if current:
        episodes.append(current)

    def bound(reads, cold_steps):
        k = min(cold_steps, len(reads))
        # Per step remove D cache-read tokens. During the cold steps the
        # surviving cached prefix becomes ordinary at 20x the read price.
        return 19 * sum(reads[:k]) // (len(reads) + 19 * k) + 1

    known = [episode for episode in episodes if all(type(n) is int and n > 0 for n in episode)]
    return {"episodes": len(episodes), "rows": sum(map(len, episodes)),
            "all_positive_indexed_episodes": len(known), "zero_or_missing_episodes": len(episodes) - len(known),
            "indexed_reported_zero_rows": sum(r.count(0) for r in episodes),
            "assumed_removed_tokens": 20000, "assumed_ordinary_to_read_ratio": 20,
            "cases": [{"assumed_cold_steps": k,
                       "smallest_removal_for_strict_saving": min((bound(r, k) for r in known), default=None),
                       "strict_saving_possible_with_20000_removed": sum(bound(r, k) <= min(20000, min(r)) for r in known)}
                      for k in (1, 3)]}


def observe(database, before_ms):
    prompt = "(input_tokens+cache_read_tokens+cache_write_tokens)"
    where = (f"provider='pixel' AND model IN ('gpt-6.2-sol','gpt-6.2-astra') AND purpose IS NULL AND {prompt}>0 "
             "AND timestamp<? AND agent_type IN ('main','subagent','advisor')")
    with closing(sqlite3.connect(database.resolve(strict=True).as_uri() + "?mode=ro", uri=True)) as db:
        db.row_factory = sqlite3.Row
        db.execute("BEGIN")
        roles = [dict(r) for r in db.execute(f"""
            SELECT model,agent_type AS role,count(*) AS rows,count(DISTINCT session_file) AS transcripts,
                max({prompt}) AS max_indexed_prompt, sum({prompt}>=272000) AS indexed_long,
                sum({prompt}) AS indexed_prompt, sum(cache_read_tokens) AS indexed_read
            FROM messages WHERE {where} GROUP BY model,agent_type ORDER BY model,agent_type
        """, (before_ms,))]
        gaps = [dict(r) for r in db.execute(f"""
            WITH preceding AS (
                SELECT agent_type AS role,model,timestamp,{prompt} AS prompt,cache_read_tokens AS read,
                    lag(timestamp) OVER p AS prior_at,lag(cache_read_tokens) OVER p AS prior_read
                FROM messages WHERE {where}
                WINDOW p AS (PARTITION BY session_file, model, agent_type ORDER BY timestamp,id)
            ) SELECT model,role,CASE WHEN timestamp-prior_at<=30000 THEN '0-30s'
                                    WHEN timestamp-prior_at<=120000 THEN '30-120s' ELSE '>120s' END AS gap,
                count(*) AS rows,sum(read=0) AS zeros,sum(prompt) AS prompt,sum(read) AS read
            FROM preceding WHERE prior_read>0 GROUP BY model,role,gap ORDER BY model,role,gap
        """, (before_ms,))]
        events, = db.execute("SELECT count(*) FROM snapcompact_compactions WHERE timestamp<?", (before_ms,)).fetchone()
        historical_bounds = cached_prefix_bounds(db, prompt, where, before_ms)
    return {"kind": "read-only historical OMP index", "cutoff_ms": before_ms, "roles": roles, "gaps": gaps,
            "indexed_snapcompact_events": events, "paid_recovery_identified": False,
            "fixed_tier_counterfactual": historical_bounds,
            "scope_limits": "No physical-attempt or route link. Indexed zeros may lack usage. No exhaustive compaction inventory."}


def note_checks(root, note):
    expected = facts(root)
    good_facts = (isinstance(note, dict) and isinstance(note.get("facts"), dict) and
                  all(type(note["facts"].get(k)) is type(v) and note["facts"][k] == v for k, v in expected.items()))
    if not isinstance(note, dict):
        return {"accepted": False}
    locators = note.get("retain", [])
    locations = isinstance(locators, list) and all(isinstance(s, str) for s in locators) and (
        {"native-rollover", "filip-carry", "pontius", "procedure-transfer"} <= set(locators) <= RECORDS.keys())
    hypotheses = note.get("rivals", [])
    rival_fields = (isinstance(hypotheses, list) and len(hypotheses) >= 2 and
                    all(isinstance(r, dict) and all(isinstance(r.get(k), str) and r[k].strip()
                                                  for k in ("mechanism", "test")) for r in hypotheses))
    decision = note.get("proposed_transition") in ("keep", "refetch", "rebuild")
    return {"accepted": good_facts and locations and rival_fields and decision,
            "facts": good_facts, "locators": locations, "rival_fields_present": rival_fields,
            "model_proposal_observed": decision}


def next_checks(assessment, observed, expected):
    if not isinstance(assessment, dict):
        return {"accepted": False}
    rows = {(r["model"], r["role"]): r for r in observed["roles"]}
    claims = assessment.get("facts")
    fidelity = isinstance(claims, dict) and all(type(claims.get(k)) is type(v) and claims[k] == v for k, v in expected.items())
    values = {
        "sol_main_long": rows["gpt-6.2-sol", "main"]["indexed_long"],
        "astra_advisor_long": rows["gpt-6.2-astra", "advisor"]["indexed_long"],
        "indexed_snapcompact_events": observed["indexed_snapcompact_events"],
    }
    new_evidence = all(type(assessment.get(k)) is int and assessment[k] == v for k, v in values.items())
    gate = (assessment.get("next_action") == "observe_natural_boundary" and
            assessment.get("paid_rewarming_verified") is False and assessment.get("context_length_is_billable_len") is False)
    return {"accepted": fidelity and new_evidence and gate, "negative_results_retained": fidelity,
            "observations": new_evidence, "scientific_disposition": gate}


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="action", required=True)
    for command, names in (("prepare", ("source", "scratch")), ("note", ("source", "file")),
                           ("grade", ("source", "file", "observation")), ("observe", ("database",))):
        p = sub.add_parser(command)
        for name in names:
            p.add_argument(name, type=Path)
        if command == "observe":
            p.add_argument("before_ms", type=int)
    args = parser.parse_args(argv)
    if args.action == "prepare":
        result = prepare(args.source, args.scratch)
    elif args.action == "observe":
        result = observe(args.database, args.before_ms)
    elif args.action == "note":
        result = note_checks(args.source, json.loads(args.file.read_bytes()))
    else:
        result = next_checks(json.loads(args.file.read_bytes()), json.loads(args.observation.read_bytes()), facts(args.source))
    print(json.dumps(result, ensure_ascii=True, allow_nan=False))


if __name__ == "__main__":
    main()
