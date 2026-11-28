import io
import json
import tempfile
import unittest
from argparse import Namespace
from pathlib import Path

import lab
from cache_report import FIELDS, report, summarize_rollouts


class ScriptedRollouts:
    identity = {"kind": "controlled protocol parser fixture"}

    def __init__(self, *answers):
        self.answers = iter(answers)
        self.calls = []

    def answer(self, model, instructions, prompt):
        self.calls.append((model, instructions, json.loads(prompt.split("\n", 1)[1])))
        answer = next(self.answers)
        return {"status": "completed" if answer is not None else "timeout"}, json.dumps(answer) if answer is not None else None


class LabContract(unittest.TestCase):
    def setUp(self):
        root = tempfile.TemporaryDirectory()
        self.addCleanup(root.cleanup)
        self.root = Path(root.name)
        self.db = lab.connect(self.root / "lab.sqlite", create=True)
        self.addCleanup(self.db.close)
        self.a = self.stage("baseline", initialize=True)
        self.b = self.stage("candidate")
        self.c = self.stage("another-candidate")

    def stage(self, text, **kwargs):
        file = self.root / f"{text}.md"
        file.write_text(text, encoding="utf-8")
        return lab.stage(self.db, file, **kwargs)["protocol"]

    def suite(self, name, split="holdout", prompts=None):
        file = self.root / f"{name}.json"
        file.write_text(json.dumps({"name": name, "split": split, "min_gain": 1, "cases": [
            {"id": key, "prompt": prompt, "labels": ["yes", "no"], "expected": "yes"}
            for key, prompt in zip(("alpha", "beta", "gamma"), prompts or [name + x for x in (" 1", " 2", " 3")], strict=True)
        ]}), encoding="utf-8")
        return lab.register(self.db, file)["suite"]

    def contrast(self, suite, candidate=None, events=None, baseline=None, model="sol"):
        base = {"alpha": "yes", "beta": "no", "gamma": "no"}
        success = {"alpha": "yes", "beta": "yes", "gamma": "yes"}
        runner = ScriptedRollouts(*(events or [base, success, success, base]))
        result = lab.probe(self.db, suite, [candidate or self.b], model, 2, baseline, runner)
        return result, runner

    def test_holdout_overlap_frozen_protocols_and_redacted_receipt(self):
        self.suite("design", "dev", ["Red  ", " A", "B"])
        with self.assertRaisesRegex(lab.LabError, "overlaps"):
            self.suite("contaminated", prompts=["  RED", "foo", "bar"])
        frozen = self.suite("clean")
        later_candidate = self.stage("created-after-key-frozen")
        with self.assertRaisesRegex(lab.LabError, "staged before"):
            self.contrast(frozen, later_candidate)
        report, runner = self.contrast(frozen)
        self.assertTrue(report["report"][self.b]["meets_gate"])
        self.assertEqual([run[1] for run in runner.calls], ["baseline", "candidate", "candidate", "baseline"])
        self.assertTrue(all(set(case) == {"id", "prompt", "labels"} for _, _, cases in runner.calls for case in cases))
        self.assertNotIn("alpha", json.dumps(report))
        with self.assertRaisesRegex(lab.LabError, "overlaps"):
            self.suite("same-holdout-new-title", prompts=["clean 1", "new x", "new y"])
        with self.assertRaisesRegex(lab.LabError, "already consumed"):
            self.contrast(frozen)

    def test_a_a_and_net_improvement_with_regression_do_not_clear_gate(self):
        a = {"alpha": "yes", "beta": "no", "gamma": "no"}
        net_gain = {"alpha": "no", "beta": "yes", "gamma": "yes"}
        same, _ = self.contrast(self.suite("a-a", "dev"), self.a, [a, a, a, a])
        self.assertFalse(same["report"][self.a]["meets_gate"])
        r, _ = self.contrast(self.suite("positive-average-negative-control"), events=[a, net_gain, net_gain, a])
        pair = r["report"][self.b]["pairs"][0]
        self.assertEqual((pair["baseline_correct"], pair["candidate_correct"], pair["losses"]), (1, 2, 1))
        with self.assertRaisesRegex(lab.LabError, "did not clear"):
            lab.promote(self.db, r["id"], self.b)
        self.assertEqual(lab.active(self.db, "sol")["protocol"], self.a)
        lesson = Namespace(contrast=r["id"], candidate=self.b, applies="rank check",
                           lesson="Avoid a loss on a previously correct condition", falsifier="no condition loss")
        with self.assertRaisesRegex(lab.LabError, "protected holdout"):
            lab.learn(self.db, lesson)
        repair, _ = self.contrast(self.suite("development-repair", "dev"), events=[a, net_gain, net_gain, a])
        lesson.contrast = repair["id"]
        self.assertIsInstance(lab.learn(self.db, lesson)["lesson_id"], int)

    def test_promote_roll_back_and_stale_evidence_cannot_be_replayed(self):
        first, _ = self.contrast(self.suite("first"))
        stale, _ = self.contrast(self.suite("stale"), self.c)
        lab.promote(self.db, first["id"], self.b)
        self.assertEqual(lab.active(self.db, "sol")["protocol"], self.b)
        self.assertEqual(lab.active(self.db, "astra")["protocol"], self.a)
        lab.rollback(self.db, "sol")
        self.assertEqual(lab.active(self.db, "sol")["protocol"], self.a)
        with self.assertRaisesRegex(lab.LabError, "stable changed"):
            lab.promote(self.db, stale["id"], self.c)
        self.assertEqual(lab.show(self.db, first["id"])["status"], "complete")
        with self.assertRaisesRegex(lab.LabError, "no earlier stable"):
            lab.rollback(self.db, "sol")

    def test_partial_case_gain_cannot_promote_unusable_deliverables(self):
        wrong = dict.fromkeys(("alpha", "beta", "gamma"), "no")
        partial = {**wrong, "alpha": "yes"}
        report, _ = self.contrast(self.suite("positive-partial-only"), events=[wrong, partial, partial, wrong])
        self.assertTrue(report["report"][self.b]["meets_gate"])
        with self.assertRaisesRegex(lab.LabError, "complete accepted candidate deliverable"):
            lab.promote(self.db, report["id"], self.b)
        self.assertEqual(lab.active(self.db, "sol")["protocol"], self.a)

    def test_incomplete_is_not_zero_score_and_holdout_is_consumed(self):
        suite = self.suite("incomplete")
        report, runner = self.contrast(suite, events=[None])
        self.assertEqual((report["status"], len(runner.calls)), ("incomplete", 1))
        self.assertEqual(report["report"][self.b]["pairs"], [])
        self.assertEqual(report["efficiency"][0]["planned_rollouts"], 2)
        self.assertIsNone(report["efficiency"][0]["token_cache_read_rate_on_measured"])
        with self.assertRaisesRegex(lab.LabError, "did not clear"):
            lab.promote(self.db, report["id"], self.b)
        with self.assertRaisesRegex(lab.LabError, "already consumed"):
            self.contrast(suite)

    def test_incomplete_development_pair_cannot_teach(self):
        wrong = dict.fromkeys(("alpha", "beta", "gamma"), "no")
        right = dict.fromkeys(("alpha", "beta", "gamma"), "yes")
        result, _ = self.contrast(self.suite("interrupted-dev", "dev"), events=[wrong, right, None])
        self.assertEqual(result["status"], "incomplete")
        self.assertTrue(result["report"][self.b]["pairs"])
        lesson = Namespace(contrast=result["id"], candidate=self.b, applies="dev", lesson="not accepted", falsifier="same arm fails")
        with self.assertRaisesRegex(lab.LabError, "complete development contrast"):
            lab.learn(self.db, lesson)
        self.assertEqual(self.db.execute("SELECT COUNT(*) FROM experience").fetchone()[0], 0)

    def test_missing_baseline_text_keeps_usage_and_prevents_holdout_promotion(self):
        baseline = [{"type": "text", "text": '{"alpha":"yes","beta":"no","gamma":"no"}'}]
        candidate = [{"type": "text", "text": '{"alpha":"yes","beta":"yes","gamma":"yes"}'}]
        usage = {"input": 10, "cacheRead": 70, "cacheWrite": 20, "output": 11,
                 "reasoningTokens": 11, "cost": {"total": 0.02}}
        for kind, missing in (("thinking-only", [{"type": "thinking", "thinking": "no answer"}]),
                              ("blank", [{"type": "text", "text": " \t\r\n"}])):
            with self.subTest(kind=kind):
                frames = iter((baseline, candidate, candidate, missing))

                def answer(model, _instructions, _prompt):
                    event = {"type": "message_end", "message": {
                        "role": "assistant", "provider": "pixel", "model": lab.MODELS[model],
                        "api": "openai-responses", "stopReason": "stop", "content": next(frames), "usage": usage,
                    }}
                    return lab.parse_rollout(io.BytesIO(json.dumps(event).encode()), 0, model)

                invoke = Namespace(identity={"kind": "native-format fixture"}, answer=answer)
                result = lab.probe(self.db, self.suite(kind), [self.b], "sol", 2, None, invoke)
                comparison = result["report"][self.b]
                self.assertEqual((result["status"], comparison["repeats_graded"]), ("incomplete", 1))
                self.assertFalse(comparison["meets_gate"])
                self.assertEqual(result["observations"][-2]["correct"], 3)
                last = result["observations"][-1]
                self.assertEqual((last["status"], last["tokens"]["reasoningTokens"], last["estimated_usd"]),
                                 ("no_completion", 11, 0.02))
                self.assertNotIn("correct", last)
                self.assertEqual(result["efficiency"][0]["usage_observations"], 2)
                with self.assertRaisesRegex(lab.LabError, "did not clear"):
                    lab.promote(self.db, result["id"], self.b)
                self.assertEqual(lab.active(self.db, "sol")["protocol"], self.a)

    def test_legacy_ambiguous_baseline_receipts_cannot_be_promoted(self):
        wrong = dict.fromkeys(("alpha", "beta", "gamma"), "no")
        correct = dict.fromkeys(wrong, "yes")
        result, _ = self.contrast(self.suite("legacy-blank"), events=[wrong, correct, correct, wrong])
        with self.db:
            rows = self.db.execute("SELECT repeat, receipt FROM observations WHERE contrast=? AND slot=0",
                                   (result["id"],)).fetchall()
            for row in rows:
                receipt = json.loads(row["receipt"])
                del receipt["answer_present"]
                receipt.update(answer_format_valid=False, answer_digest=lab.digest(" \n"))
                self.db.execute("UPDATE observations SET receipt=? WHERE contrast=? AND repeat=? AND slot=0",
                                (json.dumps(receipt), result["id"], row["repeat"]))
        with self.assertRaisesRegex(lab.LabError, "legacy evidence"):
            lab.promote(self.db, result["id"], self.b)
        self.assertEqual(lab.active(self.db, "sol")["protocol"], self.a)

    def test_native_trace_and_bad_completed_answer_remain_distinct(self):
        row = {"type": "message_end", "message": {
            "role": "assistant", "provider": "pixel", "model": "gpt-6.2-sol", "api": "openai-responses",
            "stopReason": "stop", "content": [{"type": "text", "text": '{"alpha":"yes","alpha":"no"}'}],
            "usage": {"input": 10, "cacheRead": 70, "cacheWrite": 20, "output": 11, "cost": {"total": 0.02}},
        }}
        raw = json.dumps(row).encode()
        empty = lab.parse_rollout(io.BytesIO(), 1, "sol")
        route = lab.parse_rollout(io.BytesIO(raw), 0, "astra")
        completed, text = lab.parse_rollout(io.BytesIO(raw), 0, "sol")
        self.assertEqual([empty[0]["status"], route[0]["status"], completed["status"]],
                         ["no_completion", "unexpected_route", "completed"])
        grades, valid = lab.grade(text, [{"id": "alpha", "expected": "yes", "labels": ["yes", "no"]}])
        self.assertEqual((grades, valid), ((False,), False))
        metered = summarize_rollouts([completed, empty[0]])
        self.assertEqual((metered["completed"], metered["usage_observations"], metered["observed_cache_write_tokens"],
                          metered["observed_estimated_usd"], metered["token_cache_read_rate_on_measured"]), (1, 1, 20, 0.02, 0.7))
        for stop, usage in (("aborted", dict.fromkeys(("input", "output", "cacheRead", "cacheWrite"), 0)),
                            ("length", row["message"]["usage"])):
            with self.subTest(stop=stop):
                event = {**row, "message": {**row["message"], "stopReason": stop, "usage": usage,
                                            "requestId": "independent-attempt"}}
                partial, answer = lab.parse_rollout(io.BytesIO(json.dumps(event).encode()), 1, "sol")
                self.assertIsNone(answer)
                self.assertEqual((partial["stop_reason"], partial["exit_code"], partial["provider_request_sha256"]),
                                 (stop, 1, lab.digest("independent-attempt")))
                self.assertEqual(summarize_rollouts([partial])["usage_observations"], int(stop == "length"))

    def test_cache_snapshot_weights_tokens_and_counts_write_in_denominator(self):
        a = dict.fromkeys(FIELDS, 0)
        a.update(totalInputTokens=5, totalCacheReadTokens=90, totalCacheWriteTokens=5, totalCost=1)
        b = dict.fromkeys(FIELDS, 0)
        b.update(totalInputTokens=50, totalCacheReadTokens=450, totalCacheWriteTokens=100, totalCost=2)
        before = report({"gpt-6.2-sol": a})
        later = report({"gpt-6.2-sol": b}, before)
        self.assertEqual(later["kind"], "omp_delta")
        self.assertAlmostEqual(later["total"]["tokenCacheReadRate"], 360 / 500)
        self.assertEqual(later["total"]["totalCost"], 1)
        with self.assertRaisesRegex(ValueError, "counter decreased"):
            report({"gpt-6.2-sol": a}, report({"gpt-6.2-sol": b}))

    def test_higher_cache_rate_does_not_imply_lower_work_or_quality(self):
        initial = {"status": "completed", "tokens": {"input": 10, "cacheRead": 90, "cacheWrite": 0}, "estimated_usd": 1}
        padded = {"status": "completed", "tokens": {"input": 5, "cacheRead": 228, "cacheWrite": 7}, "estimated_usd": 2}
        a, b = (summarize_rollouts([receipt]) for receipt in (initial, padded))
        self.assertGreater(b["token_cache_read_rate_on_measured"], a["token_cache_read_rate_on_measured"])
        self.assertGreater(b["observed_estimated_usd"], a["observed_estimated_usd"])
        self.assertFalse(lab.compare([((True, False, False), (False, True, True))], 1, 1)["meets_gate"])


if __name__ == "__main__":
    unittest.main()
