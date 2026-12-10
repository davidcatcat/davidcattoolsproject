"""Tests for the pure TreeGuard retire step (#3989)."""

import copy
import unittest

from llmtool import treeguard_retire_step as step


class AllowedPlanTests(unittest.TestCase):
    def test_allowed_plan_proceeds_with_the_digest_unchanged(self):
        digest = "0123456789abcdef"
        result = step.decide(step.DONE, step.RETIRE_ALLOWED, {"digest": digest})
        self.assertEqual(result.outcome, step.PROCEED)
        self.assertEqual(result.digest, digest)
        self.assertIsNone(result.reasons)


class RefusedPlanTests(unittest.TestCase):
    def test_refused_plan_stops_with_the_reasons_in_order(self):
        reasons = ["first reason", "second reason", "third reason"]
        result = step.decide(
            step.REFUSED, step.RETIRE_REFUSED,
            {"digest": "0123456789abcdef", "reasons": reasons})
        self.assertEqual(result.outcome, step.STOP)
        self.assertEqual(result.reasons, reasons)
        self.assertIsNone(result.digest)


class UntrustedAnswerTests(unittest.TestCase):
    def assertUntrusted(self, verdict, code, fields):
        result = step.decide(verdict, code, fields)
        self.assertEqual(result.outcome, step.UNTRUSTED,
                         (verdict, code, fields))
        self.assertIsNone(result.digest, (verdict, code, fields))
        self.assertIsNone(result.reasons, (verdict, code, fields))

    def test_another_verdict_or_code_is_untrusted(self):
        for verdict, code in (
                ("untrusted", step.RETIRE_ALLOWED),
                (step.DONE, "RETIRE_OTHER")):
            with self.subTest(verdict=verdict, code=code):
                self.assertUntrusted(verdict, code, {"digest": "d"})

    def test_verdict_and_code_that_do_not_belong_together_are_untrusted(self):
        for verdict, code, fields in (
                (step.DONE, step.RETIRE_REFUSED, {"digest": "d"}),
                (step.REFUSED, step.RETIRE_ALLOWED,
                 {"digest": "d", "reasons": ["r"]})):
            with self.subTest(verdict=verdict, code=code):
                self.assertUntrusted(verdict, code, fields)

    def test_a_bad_digest_is_untrusted(self):
        for verdict, code, fields in (
                (step.DONE, step.RETIRE_ALLOWED, {}),
                (step.DONE, step.RETIRE_ALLOWED, {"digest": ""}),
                (step.DONE, step.RETIRE_ALLOWED, {"digest": 7}),
                (step.DONE, step.RETIRE_ALLOWED, {"digest": None}),
                (step.REFUSED, step.RETIRE_REFUSED, {"reasons": ["r"]}),
                (step.REFUSED, step.RETIRE_REFUSED,
                 {"digest": "", "reasons": ["r"]}),
                (step.REFUSED, step.RETIRE_REFUSED,
                 {"digest": ["d"], "reasons": ["r"]})):
            with self.subTest(fields=fields):
                self.assertUntrusted(verdict, code, fields)

    def test_bad_reasons_are_untrusted(self):
        for fields in (
                {"digest": "d"},
                {"digest": "d", "reasons": []},
                {"digest": "d", "reasons": "a reason"},
                {"digest": "d", "reasons": ["ok", 2]},
                {"digest": "d", "reasons": None}):
            with self.subTest(fields=fields):
                self.assertUntrusted(step.REFUSED, step.RETIRE_REFUSED, fields)

    def test_a_field_neither_answer_has_is_untrusted(self):
        for verdict, code, fields in (
                (step.DONE, step.RETIRE_ALLOWED,
                 {"digest": "d", "reasons": ["r"]}),
                (step.REFUSED, step.RETIRE_REFUSED,
                 {"digest": "d", "reasons": ["r"], "extra": True})):
            with self.subTest(verdict=verdict, code=code):
                self.assertUntrusted(verdict, code, fields)


class InputTests(unittest.TestCase):
    def test_the_input_is_never_changed(self):
        allowed = {"digest": "0123456789abcdef"}
        refused = {"digest": "0123456789abcdef",
                   "reasons": ["first", "second"]}
        allowed_before = copy.deepcopy(allowed)
        refused_before = copy.deepcopy(refused)

        allowed_result = step.decide(step.DONE, step.RETIRE_ALLOWED, allowed)
        refused_result = step.decide(step.REFUSED, step.RETIRE_REFUSED, refused)

        self.assertEqual(allowed, allowed_before)
        self.assertEqual(refused, refused_before)
        self.assertEqual(allowed_result.digest, allowed_before["digest"])
        self.assertEqual(refused_result.reasons, refused_before["reasons"])
        self.assertIsNot(refused_result.reasons, refused["reasons"])


if __name__ == "__main__":
    unittest.main()
