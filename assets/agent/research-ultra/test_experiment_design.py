import json
from fractions import Fraction
from math import isqrt
from pathlib import Path
import unittest

from experiment_design import evaluate


def bounds(seconds, quota=0, gpu_seconds=0):
    return dict(seconds=seconds, quota=quota, gpu_seconds=gpu_seconds)


def proposal(ident, predictions, upper):
    return {"id": ident, "predictions": dict(zip(("capacity", "persistent_error", "other"), predictions)), "upper": upper}


def plan(*tests, observed=None, quota=200):
    return {"schema": 1, "hypotheses": ["capacity", "persistent_error", "other"],
            "remaining_budget": bounds(300, quota), "important_pairs": [["capacity", "other"]],
            "accepted_outcomes": observed or {}, "tests": list(tests)}


class ExperimentDesignContract(unittest.TestCase):
    def test_costlier_distinguishing_experiment_is_kept_within_budget(self):
        cheap = proposal("check", [["fits"], ["gap"], ["fits"]], bounds(5))
        deep = proposal("mechanism", [["a"], ["b"], ["c"]], bounds(60, 80))
        heavy = proposal("uninformative_duplicate", [["fits"], ["gap"], ["fits"]], bounds(10, 20))
        unknown = proposal("unpriced", [["a"], ["b"], ["c"]], bounds(3, None))
        result = evaluate(plan(cheap, deep, heavy, unknown))
        self.assertEqual(result["frontier"], ["check", "mechanism"])
        self.assertEqual(result["tests"][1]["important_pairs_separated"], 1)
        self.assertEqual(evaluate(plan(cheap, deep, quota=79))["frontier"], ["check"])

    def test_positive_result_does_not_discriminate_but_negative_control_updates_frontier(self):
        repeat = proposal("repeat-positive", [["gap"], ["gap"], ["gap"]], bounds(2))
        control = proposal("negative-control", [["fits"], ["gap"], ["fits"]], bounds(5))
        intervention = proposal("capacity-intervention", [["fits"], ["gap"], ["gap"]], bounds(10))
        joint = evaluate(plan(repeat, control, intervention, observed={"repeat-positive": "gap"}))
        self.assertEqual(joint["remaining_hypotheses"], ["capacity", "other", "persistent_error"])
        after = evaluate(plan(repeat, control, intervention, observed={"negative-control": "fits"}))
        self.assertEqual(after["remaining_hypotheses"], ["capacity", "other"])
        self.assertEqual(after["frontier"], ["capacity-intervention"])
        self.assertEqual(after["tests"][0]["status"], "no_guaranteed_distinction")

    def test_all_out_of_model_observations_require_new_explanations(self):
        test = proposal("intervention", [["fits"], ["gap", "fits"], ["gap"]], bounds(10))
        result = evaluate(plan(test, observed={"intervention": "unexpected"}))
        self.assertEqual(result["status"], "hypothesis_set_inadequate")
        self.assertEqual(result["frontier"], [])

    def test_negative_coefficients_are_not_required_for_the_rank_gap(self):
        directory = Path(__file__).parent / "examples"
        frozen = json.loads((directory / "dev-rank-followup.json").read_text(encoding="utf-8"))
        self.assertEqual(evaluate(frozen)["frontier"], ["nonnegative_coefficient_rotation"])

        # The historic CPU control uses equal unit-basis weights over two targets.
        original = ((2, 1), (2, -1))
        rotation = ((Fraction(4, 5), Fraction(3, 5)), (Fraction(-3, 5), Fraction(4, 5)))
        transformed = tuple(tuple(sum(a * b for a, b in zip(row, column, strict=True))
                                  for column in zip(*rotation, strict=True)) for row in original)
        self.assertTrue(all(coefficient >= 0 for row in transformed for coefficient in row))
        # Replacing e1 by -e1 leaves X^T X unchanged, but y = x BQ is negative.
        self.assertEqual(tuple(-coefficient for coefficient in transformed[0]), (-1, -2))
        (a, b), (c, d) = transformed
        trace = a*a + b*b + c*c + d*d
        discriminant = trace*trace - 4*(a*d - b*c)**2
        eigengap = Fraction(isqrt(discriminant.numerator), isqrt(discriminant.denominator))
        self.assertEqual(eigengap**2, discriminant)
        mse_gap = (trace - eigengap) / 8
        self.assertEqual(mse_gap, Fraction(1, 2))
        frozen["accepted_outcomes"]["nonnegative_coefficient_rotation"] = "gap" if mse_gap else "no_gap"
        report = evaluate(frozen)
        self.assertEqual(report["status"], "one_named_explanation_remains")
        self.assertEqual(report["remaining_hypotheses"], ["rank_capacity"])
