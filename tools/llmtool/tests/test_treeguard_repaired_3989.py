"""Tests for the pure TreeGuard repair-answer decision step.

``decide`` gets the verdict, code and fields that llmtool read from a
repair answer and says in use again, removed, nothing to repair, refused
with TreeGuard's reasons, or untrusted.  The tests call the function only:
no file, environment, subprocess or network access.
"""

import copy
import unittest

from llmtool import treeguard_repaired as mod


class RepairedDecideTest(unittest.TestCase):
    def test_done_repaired_active_is_in_use_again(self):
        decision = mod.decide(mod.DONE, mod.REPAIRED, {"state": "ACTIVE"})
        self.assertEqual(decision.outcome, "in use again")
        self.assertIsNone(decision.reasons)

    def test_done_repaired_retired_is_removed(self):
        decision = mod.decide(mod.DONE, mod.REPAIRED, {"state": "RETIRED"})
        self.assertEqual(decision.outcome, "removed")
        self.assertIsNone(decision.reasons)

    def test_refused_nothing_to_repair_is_pinned(self):
        decision = mod.decide(mod.REFUSED, mod.NOTHING_TO_REPAIR, {})
        self.assertEqual(decision.outcome, "nothing to repair")
        self.assertIsNone(decision.reasons)

    def test_refused_repair_refused_keeps_the_given_order(self):
        reasons = ["one", "two", "three"]
        decision = mod.decide(mod.REFUSED, mod.REPAIR_REFUSED,
                              {"reasons": reasons})
        self.assertEqual(decision.outcome, "refused")
        self.assertEqual(decision.reasons, reasons)

    def assertUntrusted(self, verdict, code, fields):
        decision = mod.decide(verdict, code, fields)
        self.assertEqual(decision, mod.Decision(outcome=mod.UNTRUSTED))
        self.assertIsNone(decision.reasons)

    def test_another_verdict_is_untrusted(self):
        self.assertUntrusted("not trusted", mod.REPAIRED, {"state": "ACTIVE"})
        self.assertUntrusted(None, mod.REPAIR_REFUSED, {"reasons": ["one"]})
        self.assertUntrusted("", mod.NOTHING_TO_REPAIR, {})

    def test_another_code_is_untrusted(self):
        self.assertUntrusted(mod.DONE, "REPAIR", {"state": "ACTIVE"})
        self.assertUntrusted(mod.REFUSED, "REPAIR_REFUSED2",
                             {"reasons": ["one"]})

    def test_verdict_and_code_that_do_not_belong_together(self):
        self.assertUntrusted(mod.DONE, mod.REPAIR_REFUSED,
                             {"reasons": ["one"]})
        self.assertUntrusted(mod.DONE, mod.NOTHING_TO_REPAIR, {})
        self.assertUntrusted(mod.REFUSED, mod.REPAIRED,
                             {"state": "ACTIVE"})

    def test_missing_state_is_untrusted(self):
        self.assertUntrusted(mod.DONE, mod.REPAIRED, {})

    def test_state_not_a_string_is_untrusted(self):
        self.assertUntrusted(mod.DONE, mod.REPAIRED, {"state": 1})
        self.assertUntrusted(mod.DONE, mod.REPAIRED, {"state": None})
        self.assertUntrusted(mod.DONE, mod.REPAIRED, {"state": ["ACTIVE"]})

    def test_another_state_word_is_untrusted(self):
        self.assertUntrusted(mod.DONE, mod.REPAIRED, {"state": "active"})
        self.assertUntrusted(mod.DONE, mod.REPAIRED, {"state": "GONE"})
        self.assertUntrusted(mod.DONE, mod.REPAIRED, {"state": ""})

    def test_missing_reasons_are_untrusted(self):
        self.assertUntrusted(mod.REFUSED, mod.REPAIR_REFUSED, {})

    def test_empty_reasons_are_untrusted(self):
        self.assertUntrusted(mod.REFUSED, mod.REPAIR_REFUSED, {"reasons": []})

    def test_reasons_not_all_strings_are_untrusted(self):
        self.assertUntrusted(mod.REFUSED, mod.REPAIR_REFUSED,
                             {"reasons": ["one", 2]})
        self.assertUntrusted(mod.REFUSED, mod.REPAIR_REFUSED,
                             {"reasons": None})
        self.assertUntrusted(mod.REFUSED, mod.REPAIR_REFUSED,
                             {"reasons": "one"})

    def test_a_field_the_answer_should_not_have_is_untrusted(self):
        self.assertUntrusted(mod.DONE, mod.REPAIRED,
                             {"state": "ACTIVE", "extra": 1})
        self.assertUntrusted(mod.DONE, mod.REPAIRED,
                             {"state": "RETIRED", "reasons": []})
        self.assertUntrusted(mod.REFUSED, mod.NOTHING_TO_REPAIR,
                             {"state": "ACTIVE"})
        self.assertUntrusted(mod.REFUSED, mod.REPAIR_REFUSED,
                             {"reasons": ["one"], "digest": "abcd"})

    def test_fields_that_are_not_a_mapping_are_untrusted(self):
        self.assertUntrusted(mod.DONE, mod.REPAIRED, None)
        self.assertUntrusted(mod.DONE, mod.REPAIRED, ("state", "ACTIVE"))
        self.assertUntrusted(mod.REFUSED, mod.REPAIR_REFUSED, "reasons")

    def test_the_input_is_never_changed(self):
        fields = {"state": "ACTIVE", "reasons": ["one", "two"]}
        snapshot = copy.deepcopy(fields)
        verdicts = (
            (mod.DONE, mod.REPAIRED),
            (mod.DONE, mod.NOTHING_TO_REPAIR),
            (mod.DONE, mod.REPAIR_REFUSED),
            (mod.REFUSED, mod.REPAIRED),
            (mod.REFUSED, mod.NOTHING_TO_REPAIR),
            (mod.REFUSED, mod.REPAIR_REFUSED),
        )
        for verdict, code in verdicts:
            mod.decide(verdict, code, fields)
        self.assertEqual(fields, snapshot)
        refused = mod.decide(mod.REFUSED, mod.REPAIR_REFUSED,
                             {"reasons": ["one", "two"]})
        self.assertIsNotNone(refused.reasons)


if __name__ == "__main__":
    unittest.main()
