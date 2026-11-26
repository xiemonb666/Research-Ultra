import unittest
from decimal import Decimal

from context_budget import evaluate


def request(ordinary, read=0, write=0, output=0, length=None):
    return dict(ordinary=ordinary, read=read, write=write, output=output, billing_length=length)


def pair(keep, rebuild):
    return dict(keep=[keep], rebuild=[rebuild])


def scenario(steps, minimum=1, *, ident="warm", setup=None, window=400000, tiered=False):
    tariff = {"base": dict(ordinary="2", read="0.1", write="2.5", output="10")}
    if tiered:
        tariff.update(threshold=272000, long=dict(ordinary="4", read="0.2", write="5", output="15"))
    return dict(id=ident, tariff=tariff, window_tokens=window, reserve_tokens=1200, min_steps=minimum,
                steps=steps, setup=setup or dict(keep=[], rebuild=[]))


def plan(*scenarios, visible=("control@v2",), pending=0):
    return {"schema": 1, "scenarios": list(scenarios),
            "checkpoint": dict(phase_closed=True, next_action_verified=True, pending_tool_calls=pending,
                               required=["control@v2"], verified_visible=list(visible))}


class ContextBudgetContract(unittest.TestCase):
    def test_hot_prefix_loss_can_require_ten_remaining_steps(self):
        keep = request(5000, read=95000)
        steps = [pair(keep, request(15000, read=65000))] + [pair(keep, request(5000, read=75000))] * 9
        varied = scenario(steps, minimum=9)
        result = evaluate(plan(varied))
        [hot] = result["scenarios"]
        self.assertEqual(hot["sustained_payback_step"], 10)
        self.assertEqual(Decimal(hot["rebuild_minus_keep_by_step"][1]), Decimal("0.017"))
        self.assertEqual(result["decision"], "retain_no_robust_savings")
        self.assertEqual(evaluate(plan({**varied, "min_steps": 10}))["decision"], "consider_isolated_rebuild")
        self.assertEqual(evaluate(plan({**varied, "min_steps": 0}))["decision"], "retain_no_robust_savings")
        conservative = {**varied, "min_steps": 10, "min_savings": "0.002"}
        self.assertEqual(evaluate(plan(conservative))["decision"], "retain_no_robust_savings")

    def test_late_retrieval_can_undo_a_temporary_payback(self):
        keep = request(10000, read=50000)
        rebuilt = request(10000, read=30000)
        steps = [pair(keep, rebuilt), {"keep": [keep], "rebuild": [rebuilt, request(5000, output=100)]}]
        result = evaluate(plan(scenario(steps)))
        self.assertEqual(result["scenarios"][0]["sustained_payback_step"], None)
        self.assertLess(Decimal(result["scenarios"][0]["rebuild_minus_keep_by_step"][1]), 0)
        self.assertEqual(result["decision"], "retain_no_robust_savings")

    def test_whole_request_tier_crossing_can_reverse_the_same_tradeoff(self):
        keep = request(8000, read=264000, output=1000, length=272000)
        cold = request(20000, read=232000, output=1000, length=252000)
        flat, cliff = scenario([pair(keep, cold)], ident="flat"), scenario([pair(keep, cold)], ident="cliff", tiered=True)
        result = evaluate(plan(flat, cliff))
        a, b = result["scenarios"]
        self.assertEqual(Decimal(a["rebuild_minus_keep_by_step"][-1]), Decimal("0.0208"))
        self.assertEqual(Decimal(b["rebuild_minus_keep_by_step"][-1]), Decimal("-0.0266"))
        self.assertEqual(result["decision"], "retain_no_robust_savings")
        self.assertEqual(evaluate(plan(cliff))["decision"], "consider_isolated_rebuild")

    def test_pixel_public_tier_prices_the_whole_request_and_never_guesses_len(self):
        def placed(length):
            return {**request(1000, read=2000, write=3000, output=4000, length=length), "context_input_tokens": 12345}

        first = scenario([pair(placed(271999), placed(272000))])
        for model, difference in (("gpt-6.2-sol", "0.0297"), ("gpt-6.2-astra", "0.1188")):
            tariff = {"pixel_model": model, "route_multiplier": "1"}
            row = evaluate(plan({**first, "tariff": tariff}))["scenarios"][0]
            self.assertEqual(Decimal(row["rebuild_minus_keep_by_step"][1]), Decimal(difference))
            self.assertEqual(row["peak_keep_tokens_with_reserve"], 16345)
            missing = {**first, "tariff": tariff, "steps": [pair(placed(None), placed(272000))]}
            unknown = evaluate(plan(missing))
            self.assertEqual(unknown["decision"], "defer_unverified_usage")
            self.assertEqual(unknown["scenarios"][0]["peak_keep_tokens_with_reserve"], 16345)

    def test_pixel_cold_start_and_unknown_route_or_capacity_block_a_recommendation(self):
        def placed(n, hot):
            return {**request(0 if hot else n, read=n if hot else 0, output=1000, length=n), "context_input_tokens": n}

        keep, cold, warm = placed(280000, True), placed(260000, False), placed(260000, True)
        tariff = {"pixel_model": "gpt-6.2-sol", "route_multiplier": "1"}
        case = {**scenario([pair(keep, cold)] + [pair(keep, warm)] * 14), "tariff": tariff}
        row = evaluate(plan(case))["scenarios"][0]
        self.assertEqual(row["sustained_payback_step"], 15)
        self.assertEqual(Decimal(row["rebuild_minus_keep_by_step"][1]), Decimal("0.459"))
        self.assertEqual(evaluate(plan({**case, "tariff": {"pixel_model": tariff["pixel_model"]}}))["decision"],
                         "defer_unverified_usage")
        del keep["context_input_tokens"]
        self.assertEqual(evaluate(plan(case))["decision"], "defer_unverified_capacity")

    def test_upfront_maintenance_and_cache_creation_are_charged(self):
        keep = request(1000, read=22000)
        cold = request(1000, read=10000, write=2000)
        setup = {"keep": [], "rebuild": [request(1000, output=200)]}
        result = evaluate(plan(scenario([pair(keep, cold)], setup=setup)))
        self.assertEqual(list(map(Decimal, result["scenarios"][0]["rebuild_minus_keep_by_step"])),
                         [Decimal("0.004"), Decimal("0.0078")])

    def test_cheaper_counterfactual_does_not_replace_unseen_or_old_evidence(self):
        low = scenario([pair(request(1000, read=25000), request(1000, read=5000))])
        result = evaluate(plan(low, visible=("control@v1",), pending=1))
        self.assertTrue(result["scenarios"][0]["robust_savings"])
        self.assertEqual(result["decision"], "retain_unverified_checkpoint")
        self.assertCountEqual(result["checkpoint_blockers"], ["missing_required_evidence", "pending_tool_calls"])

    def test_missing_usage_or_billing_length_is_not_a_free_attempt(self):
        case = pair(request(1000, length=1000), request(500, write=None, length=500))
        result = evaluate(plan(scenario([case])))
        self.assertEqual(result["decision"], "defer_unverified_usage")
        self.assertNotIn("rebuild_minus_keep_by_step", result["scenarios"][0])
        case = pair(request(1000, length=None), request(500, length=500))
        result = evaluate(plan(scenario([case], tiered=True)))
        self.assertEqual(result["decision"], "defer_unverified_usage")

    def test_window_reserve_is_distinct_from_price_and_before_next_action(self):
        step = pair(request(90000, output=12000), request(80000, output=12000))
        result = evaluate(plan(scenario([step], window=100000)))
        self.assertEqual(result["decision"], "defer_to_native_capacity_guard")
        self.assertEqual(result["scenarios"][0]["peak_keep_tokens_with_reserve"], 102000)
        step = pair(request(90000), request(100000))
        self.assertEqual(evaluate(plan(scenario([step], window=100000)))["decision"], "retain_rebuild_over_window")

    def test_rebuild_must_beat_nonrewriting_alternative_at_all_possible_stops(self):
        keep = request(1000, read=30000)
        rebuild = request(1000, read=19000)
        refetch = request(1000, read=20000)
        step = {**pair(keep, rebuild), "refetch": [refetch]}
        setup = {"keep": [], "rebuild": [request(140)], "refetch": []}
        varied = scenario([step] * 4, setup=setup)
        study = {**plan(varied), "schema": 2}
        study["checkpoint"].update(pending_jobs=0, pending_evidence_updates=0)
        result = evaluate(study)
        self.assertTrue(result["scenarios"][0]["robust_savings"])
        self.assertEqual(result["scenarios"][0]["rebuild_minus_refetch"]["sustained_payback_step"], 3)
        self.assertEqual(result["decision"], "consider_exact_refetch")
        closed = {**study, "scenarios": [{**varied, "min_steps": 3}]}
        self.assertEqual(evaluate(closed)["decision"], "consider_isolated_rebuild")
        checkpoint = study["checkpoint"]
        open_question = {**checkpoint, "verified_visible": ["control@v1"], "pending_jobs": 1, "pending_evidence_updates": 1}
        report = evaluate({**closed, "checkpoint": open_question})
        self.assertEqual(report["decision"], "retain_unverified_checkpoint")
        self.assertCountEqual(report["checkpoint_blockers"], ["missing_required_evidence", "pending_jobs", "pending_evidence_updates"])
        for pending in ("pending_jobs", "pending_evidence_updates"):
            self.assertEqual(evaluate({**closed, "checkpoint": {**checkpoint, pending: 1}})["decision"],
                             "retain_unverified_checkpoint")

    def test_uncertain_stop_and_rewarming_block_a_nominal_rebuild_win(self):
        def use(ordinary, read, output, billed):
            return {**request(ordinary, read=read, output=output, length=billed),
                    "context_input_tokens": ordinary + read}

        keep = use(2500, 279000, 1500, 281500)
        hot = use(2500, 242000, 1500, 244500)
        cold = use(244500, 0, 1500, 244500)
        refetch = use(3000, 270000, 1500, 273000)
        steps = [{**pair(keep, rebuilt), "refetch": [refetch]} for rebuilt in [cold] + [hot] * 23]
        base = {**scenario(steps, minimum=24, ident="rewarm-in-one"), "tariff": {
            "pixel_model": "gpt-6.2-sol", "route_multiplier": "0.25"}}
        base["setup"]["refetch"] = []
        study = {**plan(base), "schema": 2}
        study["checkpoint"].update(pending_jobs=0, pending_evidence_updates=0)
        self.assertEqual(evaluate(study)["decision"], "consider_isolated_rebuild")
        slow = {**base, "id": "rewarm-in-three", "steps": [{**step, "rebuild": [cold]} if i < 3 else step
                for i, step in enumerate(steps)]}
        self.assertNotEqual(evaluate({**study, "scenarios": [base, slow]})["decision"], "consider_isolated_rebuild")
        self.assertEqual(evaluate({**study, "scenarios": [{**base, "min_steps": 0}]})["decision"],
                         "retain_no_robust_alternative")
        for field in ("pending_jobs", "pending_evidence_updates"):
            checkpoint = {**study["checkpoint"], field: 1}
            self.assertEqual(evaluate({**study, "checkpoint": checkpoint})["decision"], "retain_unverified_checkpoint")

    def test_review_lane_can_reverse_a_main_only_saving(self):
        main = {"role": "main", "phase": "synthesis", "window_tokens": 100000, "reserve_tokens": 10000,
                "tariff": {"pixel_model": "gpt-6.2-sol", "route_multiplier": "1"}}
        advisor = {"role": "advisor", "phase": "challenge", "window_tokens": 8000, "reserve_tokens": 3000,
                   "tariff": {"pixel_model": "gpt-6.2-astra", "route_multiplier": "1"}}
        def leg(lane, ordinary, output, native):
            return {**request(ordinary, output=output, length=ordinary), "lane": lane, "context_input_tokens": native}

        review = leg("independent", 100, 500, 3000)
        test = {"id": "one-more-review", "min_steps": 1, "lanes": {"lead": main, "independent": advisor},
                "setup": dict(keep=[], rebuild=[], refetch=[], required_lanes=[]), "steps": [{
                    "required_lanes": ["lead", "independent"],
                    "keep": [leg("lead", 10000, 500, 67500), review],
                    "refetch": [leg("lead", 9500, 500, 64500), review],
                    "rebuild": [leg("lead", 8000, 500, 47500), {**review, "output": 700}],
                }]}
        study = {**plan(test), "schema": 3}
        study["checkpoint"].update(pending_jobs=0, pending_evidence_updates=0)
        result = evaluate(study)
        self.assertEqual(result["decision"], "consider_exact_refetch")
        row = result["scenarios"][0]
        self.assertEqual(Decimal(row["rebuild_minus_keep_by_step"][1]), Decimal("0.004"))
        self.assertEqual(row["lanes"]["independent"]["known_peak_tokens_with_reserve"]["rebuild"], 6000)
        self.assertEqual(row["lanes"]["lead"]["known_peak_tokens_with_reserve"]["keep"], 77500)
        test["steps"][0]["rebuild"].pop()
        with self.assertRaisesRegex(ValueError, "omitted a required role/phase"):
            evaluate(study)

    def test_unobserved_headroom_does_not_hide_known_review_overflow(self):
        scoped = {"role": "subagent", "phase": "counterexample", "window_tokens": 5000, "reserve_tokens": 2000,
                  "tariff": {"base": dict(ordinary="2", read="0.1", write="2.5", output="10")}}
        unknown = {**request(1000, output=200), "lane": "test"}
        known = {**unknown, "context_input_tokens": 3100}
        test = {"id": "missing-and-over", "min_steps": 1, "lanes": {"test": scoped},
                "setup": dict(keep=[], rebuild=[], refetch=[], required_lanes=[]),
                "steps": [dict(keep=[unknown, known], rebuild=[], refetch=[], required_lanes=[])]}
        study = {**plan(test), "schema": 3}
        study["checkpoint"].update(pending_jobs=0, pending_evidence_updates=0)
        self.assertEqual(evaluate(study)["decision"], "defer_to_native_capacity_guard")
        test["steps"][0]["keep"] = [unknown, {**known, "context_input_tokens": 2600}]
        self.assertEqual(evaluate(study)["decision"], "defer_unverified_capacity")

    def test_unknown_output_preserves_the_same_requests_capacity_lower_bound(self):
        lane = {"role": "advisor", "phase": "review", "window_tokens": 5000, "reserve_tokens": 2000,
                "tariff": {"base": dict(ordinary="2", read="0.1", write="2.5", output="10")}}
        incomplete = {**request(1000, output=None), "lane": "review", "context_input_tokens": 3100}
        test = {"id": "unknown-output", "min_steps": 1, "lanes": {"review": lane},
                "setup": dict(keep=[], rebuild=[], refetch=[], required_lanes=[]),
                "steps": [dict(keep=[incomplete], rebuild=[], refetch=[], required_lanes=[])]}
        study = {**plan(test), "schema": 3}
        study["checkpoint"].update(pending_jobs=0, pending_evidence_updates=0)
        for native, capacity, decision in ((3100, "over", "defer_to_native_capacity_guard"),
                                           (3000, "unknown", "defer_unverified_usage")):
            with self.subTest(context_input_tokens=native):
                incomplete["context_input_tokens"] = native
                result = evaluate(study)
                [scenario] = result["scenarios"]
                review = scenario["lanes"]["review"]
                self.assertEqual(result["decision"], decision)
                self.assertEqual(review["known_peak_tokens_with_reserve"]["keep"], native + 2000)
                self.assertEqual(review["capacity"]["keep"], capacity)
                self.assertEqual(scenario["status"], "unverified_usage")
                self.assertNotIn("rebuild_minus_keep_by_step", scenario)
