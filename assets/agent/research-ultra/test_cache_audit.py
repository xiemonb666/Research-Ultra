import hashlib
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

from cache_audit import PIXEL_PROVENANCE, assess, episodes, exact_billing, history, lifecycle, receipt_hash, rollout_report


def bill(key, quota, cache_read=9):
    return {"request_id": key, "model_name": "gpt-6.2-sol", "quota": quota, "type": 2,
            "prompt_tokens": 10, "completion_tokens": 12, "created_at": 1,
            "group": "test-route", "channel": 1,
            "other": json.dumps({"cache_tokens": cache_read})}


def paired(baseline_total=30, candidate_total=25, losses=0):
    return {"id": "test", "model": "sol", "status": "complete", "size": 2, "repeats": 2, "candidates": ["C"],
            "report": {"C": {"repeats_graded": 2, "pairs": [
                {"baseline_correct": 2, "candidate_correct": 2-losses, "losses": losses},
                {"baseline_correct": 2, "candidate_correct": 2-losses, "losses": losses}]}},
            "efficiency": [
                {"slot": n, "usage_observations": 2, "observed_uncached_input_tokens": 10-n,
                 "observed_cache_read_tokens": count-20, "observed_cache_write_tokens": n,
                 "observed_output_tokens": 10, "elapsed_seconds": 2-n/2, "token_cache_read_rate_on_measured": 0.5+n/4}
                for n, count in enumerate((baseline_total, candidate_total))],
            "observations": [{"slot": s, "seconds": 1, "answer_present": True, "tokens": {"output": 5}}
                             for _ in range(2) for s in range(2)]}


def rollout_fixture(*, prefix_lost=True, candidate_reads=20, candidate_input=100, pairs=2):
    frozen, observed, receipts = [], {}, []
    route = receipt_hash(json.dumps(["test-route", 1]))
    stratum = {"model": "gpt-6.2-sol", "lane": "main-context", "effort": "max", "route_fingerprint": route}
    for index in range(pairs):
        run = f"pair-{index}"
        accepted = [f"artifact-{index}"]
        checkpoint = receipt_hash(run)
        prior = {arm: {**stratum, "checkpoint_sha256": checkpoint, "cache_read": 89,
                       "request_sha256": receipt_hash(f"pre-{run}-{arm}")} for arm in ("baseline", "candidate")}
        frozen.append({**stratum, "id": run, "checkpoint_sha256": checkpoint, "deliverables": accepted, "prior": prior})
        observed[run] = {}
        for arm, read, prompt, quota in (("baseline", 90, 100, 10), ("candidate", candidate_reads, candidate_input, 8)):
            request = f"live-{run}-{arm}"
            receipts.append({**bill(request, quota, read), "prompt_tokens": prompt,
                             "other": {"cache_tokens": read, "cache_write_tokens": 0}})
            observed[run][arm] = {"lane": "main-context", "effort": "max", "prefix_lost": prefix_lost and arm == "candidate",
                                  "focal_request_sha256": receipt_hash(request), "attempts": [receipt_hash(request)],
                                  "all_attempts_attested": True, "all_attempts_metered": True,
                                  "seconds": 2, "complete": True, "quality_veto": False, "accepted": accepted}
    raw = json.dumps({"schema": 1, "pairs": frozen}).encode()
    observations = {"schema": 1, "cohort_sha256": hashlib.sha256(raw).hexdigest(), "pairs": observed}
    return raw, observations, receipts


def rollout(raw, observations, receipts):
    return rollout_report(raw, observations, exact_billing(receipts, {receipt_hash(r["request_id"]) for r in receipts}))


class RolloutContract(unittest.TestCase):
    def test_two_lost_prefixes_in_the_frozen_cohort_pause_expansion(self):
        report = rollout(*rollout_fixture())
        self.assertEqual(report["cache_gate"], "pause_warm_share_loss")
        self.assertEqual([r["warm_eligible"] for r in report["pairs"]], [True, True])
        self.assertEqual(report["decision"], "pause")
        for row in report["pairs"]:
            self.assertIs(row["candidate"]["prefix_lost"], True)
            self.assertEqual((row["cache_read_delta"], row["ordinary_input_delta"], row["read_share_loss_pp"]), (-70, 70, 70))
        self.assertEqual(report["totals"]["candidate"]["gross_quota_per_accepted"], 8)

    def test_missing_or_drifted_warm_pairs_remain_visible_and_uncertified(self):
        raw, observations, receipts = rollout_fixture(pairs=3)
        drift = observations["pairs"]["pair-1"]["candidate"]
        gap = receipt_hash("unreconciled-retry")
        drift["attempts"].append(gap)
        receipts[3]["channel"] = 2
        report = rollout(raw, observations, receipts)
        self.assertEqual(report["cache_gate"], "unverified")
        self.assertEqual(report["efficiency_gate"], "unverified")
        self.assertEqual(report["decision"], "unverified")
        self.assertIsNone(report["totals"]["candidate"]["gross_quota"])
        row = report["pairs"][1]
        self.assertIs(row["warm_eligible"], True)
        self.assertIs(row["candidate"]["prefix_lost"], True)
        self.assertEqual(row["candidate"]["observed_gross_quota"], 8)
        self.assertIsNone(row["read_share_loss_pp"])
        self.assertFalse(row["candidate"]["focal_route_matched"])

    def test_absolute_read_loss_can_hide_behind_a_higher_share(self):
        data = rollout_fixture(prefix_lost=False, candidate_reads=40, candidate_input=40)
        report = rollout(*data)
        row = report["pairs"][0]
        self.assertEqual((row["candidate"]["cache_read_share"], row["cache_read_delta"], row["prompt_denominator_delta"]),
                         (1.0, -50, -60))
        self.assertEqual(report["cache_gate"], "review_prefix_or_read_loss")
        self.assertEqual(report["efficiency_gate"], "observed_thresholds_met")
        self.assertEqual(report["decision"], "review_cache_regression")
        observations = data[1]
        for pair in observations["pairs"].values():
            pair["candidate"]["accepted"] = []
        report = rollout(*data)
        self.assertEqual(report["efficiency_gate"], "quality_regression")
        self.assertEqual(report["totals"]["candidate"]["accepted"], 0)
        self.assertIsNone(report["totals"]["candidate"]["gross_quota_per_accepted"])

    def test_boundary_is_strict_and_reports_unmetered_cache_as_unknown(self):
        data = rollout_fixture(prefix_lost=False, candidate_reads=85)
        report = rollout(*data)
        self.assertEqual(report["cache_gate"], "review_prefix_or_read_loss")
        self.assertEqual([r["loss_over_five_points"] for r in report["pairs"]], [False, False])
        data[2][1]["other"].pop("cache_tokens")
        report = rollout(*data)
        self.assertEqual(report["cache_gate"], "unverified")
        self.assertIsNone(report["pairs"][0]["candidate"]["cache_read"])
        with self.assertRaisesRegex(ValueError, "bound observations"):
            rollout(data[0] + b"\n", data[1], data[2])

    def test_governance_counts_failed_pairs_and_requires_noninferiority(self):
        raw, observations, receipts = rollout_fixture(prefix_lost=False, candidate_reads=40, candidate_input=40, pairs=3)
        raw = json.dumps({**json.loads(raw), "governance": {"noninferiority_ppm": {"seconds": 50_000, "tokens": 50_000}}}).encode()
        observations["cohort_sha256"] = hashlib.sha256(raw).hexdigest()
        for arm in observations["pairs"]["pair-2"].values():
            arm["accepted"] = []
        for pair in observations["pairs"].values():
            pair["candidate"]["seconds"] = 4
        slow = rollout(raw, observations, receipts)
        self.assertEqual(slow["efficiency_gate"], "thresholds_not_met")
        self.assertEqual(slow["acceptance"]["candidate"], {"pairs": 3, "assigned": 3, "accepted": 2, "fully_accepted_pairs": 2})
        self.assertEqual(slow["totals"]["candidate"]["seconds_per_accepted"], 6)
        for pair in observations["pairs"].values():
            pair["candidate"]["seconds"] = 2
        self.assertEqual(rollout(raw, observations, receipts)["efficiency_gate"], "observed_thresholds_met")
        observations["pairs"]["pair-0"]["candidate"]["accepted"] = []
        self.assertEqual(rollout(raw, observations, receipts)["efficiency_gate"], "quality_regression")


class CacheAuditContract(unittest.TestCase):
    def test_exact_bill_redacts_id_and_does_not_treat_absent_write_as_zero(self):
        ids = {receipt_hash("compare-1"), receipt_hash("compare-2"), receipt_hash("unmatched")}
        summary = exact_billing([bill("compare-1", 10, 7), bill("compare-2", 20), bill("compare-2", 20)], ids)
        self.assertEqual(summary["source"], PIXEL_PROVENANCE)
        self.assertEqual(summary["models"]["gpt-6.2-sol"]["read_rate_for_observed_usage"], 0.7)
        self.assertEqual(summary["matched"][0]["quota"], 10)
        self.assertIsNone(summary["matched"][0]["cache_write"])
        self.assertEqual(summary["ambiguous_receipts"], 1)
        self.assertEqual(len(summary["unmatched"]), 2)
        self.assertNotIn("compare-1", json.dumps(summary))

    def test_billing_cache_read_unknown_is_not_a_reported_zero(self):
        unknown, zero = receipt_hash("missing"), receipt_hash("zero")
        report = exact_billing([bill("missing", 5, None), bill("zero", 7, 0)], {unknown, zero})
        reads = {row["request_sha256"]: row["cache_read"] for row in report["matched"]}
        self.assertIsNone(reads[unknown])
        self.assertEqual(reads[zero], 0)

    def test_paid_pareto_rejects_bad_quality_and_missing_spend(self):
        raw = [bill(f"trial-x{n}", q) for n, q in enumerate((9, 6, 9, 6))]
        hashes = [receipt_hash(p["request_id"]) for p in raw]
        allocation = {"contrast": "test", "all_billed_attempts_attested": True, "all_attempts_metered": True, "rollouts": [
            {"repeat": n//2 + 1, "slot": n%2, "request_sha256": [h]} for n, h in enumerate(hashes)]}
        good_bill = exact_billing(raw, set(hashes))
        good = assess(paired(), "C", allocation, good_bill)
        self.assertEqual(good["decision"], "candidate_dominates_observed_axes")
        self.assertFalse(good["promotion_changed"])
        self.assertEqual([a["quota_per_accepted_deliverable"] for a in good["axes"]], [9, 6])
        missing = exact_billing(raw[:-1], set(hashes))
        self.assertEqual(assess(paired(), "C", allocation, missing)["decision"], "unverified_exact_charges")
        self.assertEqual(assess(paired(losses=1), "C", allocation, good_bill)["decision"], "quality_regression")
        wrong_link = paired()
        wrong_link["observations"][0].update(repeat=1, provider_request_sha256=receipt_hash("not-this-rollout"))
        self.assertEqual(assess(wrong_link, "C", allocation, good_bill)["decision"], "unverified_rollout_link")
        raw[-1]["channel"] = 2
        self.assertEqual(assess(paired(), "C", allocation, exact_billing(raw, set(hashes)))["decision"],
                         "different_billed_route")
        raw[-1]["channel"] = 1
        raw[-1]["quota"] = 20
        self.assertEqual(assess(paired(), "C", allocation, exact_billing(raw, set(hashes)))["decision"], "tradeoff")

    def test_a_billed_attempt_outside_the_completing_trace_can_reverse_token_comparison(self):
        raw = [bill(f"probe-{n}", quota) for n, quota in enumerate((9, 6, 9, 6, 1))]
        ids = [receipt_hash(row["request_id"]) for row in raw]
        allocation = {"contrast": "test", "all_billed_attempts_attested": True, "all_attempts_metered": True,
                      "rollouts": [{"repeat": i//2 + 1, "slot": i%2, "request_sha256": [key]}
                                   for i, key in enumerate(ids[:4])]}
        allocation["rollouts"][1]["request_sha256"].append(ids[4])
        report = assess(paired(), "C", allocation, exact_billing(raw, set(ids)))
        self.assertEqual(report["decision"], "tradeoff")
        self.assertEqual([r["gateway_total_tokens_all_attempts"] for r in report["axes"]], [44, 66])
        self.assertGreater(report["axes"][0]["observed_total_tokens"], report["axes"][1]["observed_total_tokens"])
        raw[-1]["completion_tokens"] = None
        incomplete = assess(paired(), "C", allocation, exact_billing(raw, set(ids)))
        self.assertEqual(incomplete["decision"], "unverified_all_attempt_token_coverage")
        self.assertEqual([r["actual_gross_quota"] for r in incomplete["axes"]], [18, 13])
        raw[-1]["completion_tokens"] = 12
        del allocation["all_attempts_metered"]
        self.assertEqual(assess(paired(), "C", allocation, exact_billing(raw, set(ids)))["decision"],
                         "unverified_all_attempt_token_coverage")

    def test_timing_predecessor_can_be_outside_cutoff_and_side_is_separate(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d)/"stats.db"
            conn = sqlite3.connect(path)
            with conn:
                conn.execute("""CREATE TABLE messages (id INTEGER,session_file TEXT,provider TEXT,model TEXT,
                  agent_type TEXT,purpose TEXT,timestamp INTEGER,stop_reason TEXT,input_tokens INTEGER,
                  cache_read_tokens INTEGER,cache_write_tokens INTEGER,output_tokens INTEGER,cost_total REAL,cost_unpriced INTEGER)""")
                rows = [
                    (1, "secret-file", "pixel", "gpt-6.2-sol", "main", None, 1000, "stop", 100, 0, 0, 3, 1., 0),
                    (2, "secret-file", "pixel", "gpt-6.2-sol", "main", "composer-prediction", 2000, "stop", 100, 0, 0, 2, 1., 0),
                    (3, "secret-file", "pixel", "gpt-6.2-sol", "main", None, 4001, "stop", 5, 95, 0, 3, 1., 0),
                ]
                conn.executemany("INSERT INTO messages VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?)", rows)
            conn.close()
            report = history(path, 2000, 5000)
        indexed = {row["purpose"]: row for row in report["cohorts"]}
        self.assertEqual((indexed["primary"]["cohort"], indexed["primary"]["token_cache_read_rate"]), ("<=30s", .95))
        self.assertEqual(indexed["composer-prediction"]["cohort"], "side_request")
        self.assertNotIn("secret-file", json.dumps(report))

    def test_lifecycle_and_episodes_preserve_request_boundaries(self):
        with tempfile.TemporaryDirectory() as d:
            path = Path(d) / "stats.db"
            db = sqlite3.connect(path)
            with db:
                db.executescript("""
                    CREATE TABLE messages(id INTEGER,session_file TEXT,entry_id TEXT,provider TEXT,model TEXT,
                      agent_type TEXT,purpose TEXT,timestamp INTEGER,stop_reason TEXT,input_tokens INTEGER,
                      cache_read_tokens INTEGER,cache_write_tokens INTEGER,output_tokens INTEGER,cost_total REAL,
                      cost_unpriced INTEGER,service_tier TEXT);
                    INSERT INTO messages VALUES
                      (1,'private/path','a','pixel','gpt-6.2-sol','main',NULL,1000,'toolUse',5,995,0,10,1,0,NULL),
                      (2,'private/path','b','pixel','gpt-6.2-sol','main','recap',2000,'aborted',0,0,0,0,0,0,NULL),
                      (3,'private/path','c','pixel','gpt-6.2-sol','main',NULL,4000,'stop',40000,0,0,2,10,0,'priority'),
                      (4,'private/path','d','pixel','gpt-6.2-sol','main',NULL,5000,'stop',1000,0,0,2,1,0,NULL);
                    CREATE TABLE tool_calls(session_file TEXT,entry_id TEXT,provider TEXT,model TEXT,agent_type TEXT,
                      timestamp INTEGER,tool_name TEXT,args_chars INTEGER,result_chars INTEGER,is_error INTEGER);
                    INSERT INTO tool_calls VALUES
                      ('private/path','a','pixel','gpt-6.2-sol','main',1200,'read',100,6000,0),
                      ('private/path','a','pixel','gpt-6.2-sol','main',1300,'read',100,6500,0),
                      ('private/path','c','pixel','gpt-6.2-sol','main',4500,'read',100,20000,1),
                      ('private/path','z','pixel','gpt-6.2-sol','main',5000,'read',100,20000,0);
                    CREATE TABLE user_messages(session_file TEXT,timestamp INTEGER);
                    INSERT INTO user_messages VALUES ('other-file',3000);
                    CREATE TABLE snapcompact_compactions(session_file TEXT,timestamp INTEGER);
                    INSERT INTO snapcompact_compactions VALUES ('private/path',3500);
                """)
            db.close()
            report = lifecycle(path, 2000, 5000)
            bounded = episodes(path, 2000, 5000)
            recovered = episodes(path, 2000, 5001)
        requests = {row["purpose"]: row for row in report["request_groups"]}
        self.assertEqual(requests[None]["ordinary"], 40000)
        self.assertEqual(requests["recap"]["error_or_abort_without_usage"], 1)
        [cohort] = report["regular_cohorts"]
        self.assertEqual((cohort["records"], cohort["prompt_tokens"], cohort["prior_tools"], cohort["gap"]),
                         (1, 40000, ">=10k_chars", "<=30s"))
        self.assertEqual((cohort["short_gap_read_drops"], cohort["service_tier"]), (1, "priority"))
        [tool] = report["tool_groups"]
        self.assertEqual((tool["calls"], tool["errors"], tool["result_chars"]), (1, 1, 20000))
        self.assertNotIn("private/path", json.dumps(report))
        [drop] = bounded["episodes"]
        self.assertEqual((drop["previous_read"], drop["indexed_cache_read"], drop["following_read"]), (995, 0, None))
        self.assertEqual((drop["previous_tool_chars"], drop["intervening_side_records"]), (12500, 1))
        self.assertEqual((drop["intervening_user_records"], drop["intervening_snapcompact_records"]), (0, 1))
        self.assertEqual(recovered["episodes"][0]["following_read"], 0)
        self.assertNotIn("private/path", json.dumps(bounded))


if __name__ == "__main__":
    unittest.main()
