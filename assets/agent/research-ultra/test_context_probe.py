import unittest

from context_probe import COMPOSED, MECHANISMS, next_probe

FOCUS, REFETCH = MECHANISMS
CASE, PAST, COHORT = (char * 64 for char in "abc")


def arm(accepted=True, next_action=True, prefix=True, repeated=0, *, work=None, attempts=2):
    return {"accepted": accepted, "next_action_correct": next_action, "prepared_prefix_intact": prefix,
            "repeated_admissions": repeated, "whole_work": 100 + repeated * 10 if work is None else work,
            "attempts": attempts}


def match(probe, baseline, candidate, **overrides):
    return {"case": CASE, "cohort": COHORT, "family": "calibration", "split": "dev", "probe": probe,
            "status": "matched_complete", "basis": "native_prepared_bytes", "native": baseline, "candidate": candidate, **overrides}


def plan(*receipts, cap=3):
    return {"schema": 1, "case": CASE, "cohort": COHORT, "family": "calibration",
            "basis": "native_prepared_bytes",
            "additional_probe_cap": cap, "observed_bottlenecks": list(MECHANISMS), "development": list(receipts)}


class ContextProbeContract(unittest.TestCase):
    def test_prior_development_changes_the_first_probe_on_a_new_family(self):
        earlier = {**match(REFETCH, arm(next_action=False), arm()), "case": PAST, "family": "numerical-proof"}
        plain = next_probe(plan())
        revised = next_probe(plan(earlier))
        self.assertEqual(plain["next_probe"], FOCUS)
        self.assertEqual(revised["next_probe"], REFETCH)
        for override in ({"status": "incomplete"}, {"cohort": "d" * 64}, {"family": "calibration"}):
            self.assertEqual(next_probe(plan({**earlier, **override}))["next_probe"], FOCUS)
        with self.assertRaisesRegex(ValueError, "only dev"):
            next_probe(plan({**earlier, "split": "holdout"}))

    def test_execute_composition_separately_and_veto_wrong_continuation(self):
        focus = match(FOCUS, arm(repeated=1), arm())
        refetch = match(REFETCH, arm(next_action=False), arm())
        report = next_probe(plan(focus, refetch))
        self.assertEqual((report["status"], report["next_probe"]), ("probe_composition", COMPOSED))
        bad = match(COMPOSED, arm(repeated=2), arm(next_action=False))
        self.assertEqual(next_probe(plan(focus, refetch, bad))["status"], "retain_native_investigate_failed_probe")
        good = match(COMPOSED, arm(repeated=1), arm())
        self.assertEqual(next_probe(plan(focus, refetch, good))["status"], "request_fresh_independent_holdout")
        with self.assertRaisesRegex(ValueError, "composition"):
            next_probe(plan(good))

    def test_no_retry_or_synthetic_gain_from_an_incomplete_attempt(self):
        incomplete = {**match(FOCUS, arm(repeated=100), arm()), "status": "incomplete"}
        evaluated = next_probe(plan(incomplete, cap=1))
        self.assertEqual(evaluated["status"], "retain_native_stop_budget")
        self.assertFalse(evaluated["current_outcomes"])
        self.assertEqual(next_probe(plan(incomplete))["next_probe"], REFETCH)

    def test_prefix_loss_vetoes_even_a_correct_and_smaller_admission(self):
        previous = {**match(FOCUS, arm(repeated=9), arm(prefix=False)), "case": PAST, "family": "duplicate-check"}
        self.assertEqual(next_probe(plan(previous))["next_probe"], REFETCH)
        self.assertEqual(next_probe(plan({**previous, "case": CASE, "family": "calibration"}))["status"],
                         "retain_native_investigate_failed_probe")

    def test_lower_repeat_counts_do_not_hide_more_work_or_extra_attempts(self):
        for candidate in (arm(work=111), arm(attempts=3)):
            result = next_probe(plan(match(FOCUS, arm(repeated=1), candidate)))
            self.assertEqual(result["current_outcomes"], {FOCUS: "no_gain"})
            self.assertEqual(result["next_probe"], REFETCH)
