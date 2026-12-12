"""Pinned tests for the TreeGuard rebind answer decision step.

``llmtool.treeguard_rebound.decide`` is given the verdict, code and fields
that llmtool read from a rebind answer and says one of four things:
rebounded; refused with the reasons TreeGuard gave; record not in use with
the code TreeGuard gave; or untrusted.  The tests feed plain values and mock
nothing: the module under test is pure and reads no environment, so the real
behaviour is checked directly.
"""

import copy
import unittest

from llmtool import treeguard_rebound as rebound
from llmtool.treeguard_rebound import Decision, decide

DONE = rebound.DONE
REFUSED = rebound.REFUSED
REBOUND = rebound.REBOUND
REBIND_REFUSED = rebound.REBIND_REFUSED
STATE_CREATING = rebound.STATE_CREATING
STATE_RETIRING = rebound.STATE_RETIRING
STATE_RETIRED = rebound.STATE_RETIRED
UNTRUSTED = rebound.UNTRUSTED


class ReboundedTest(unittest.TestCase):
    def test_done_rebound_with_no_field_is_rebounded(self):
        decision = decide(DONE, REBOUND, {})
        self.assertEqual(decision, Decision(outcome=rebound.REBOUNDED))
        self.assertEqual(decision.outcome, rebound.REBOUNDED)
        self.assertIsNone(decision.reasons)
        self.assertIsNone(decision.state_code)


class RefusedWithReasonsTest(unittest.TestCase):
    def test_refused_rebind_refused_keeps_reasons_in_given_order(self):
        reasons = ["device id changed", "lease holder differs",
                   "branch name differs"]
        decision = decide(REFUSED, REBIND_REFUSED, {"reasons": reasons})
        self.assertEqual(decision.outcome, rebound.REFUSED_OUTCOME)
        self.assertEqual(decision.reasons, reasons)
        self.assertIsNone(decision.state_code)

    def test_single_reason_is_kept(self):
        decision = decide(REFUSED, REBIND_REFUSED, {"reasons": ["device id changed"]})
        self.assertEqual(decision.outcome, rebound.REFUSED_OUTCOME)
        self.assertEqual(decision.reasons, ["device id changed"])


class RecordNotInUseTest(unittest.TestCase):
    def _assert_record_not_in_use(self, code):
        decision = decide(REFUSED, code, {})
        self.assertEqual(decision.outcome, rebound.RECORD_NOT_IN_USE)
        self.assertEqual(decision.state_code, code)
        self.assertIsNone(decision.reasons)

    def test_state_creating_is_record_not_in_use(self):
        self._assert_record_not_in_use(STATE_CREATING)

    def test_state_retiring_is_record_not_in_use(self):
        self._assert_record_not_in_use(STATE_RETIRING)

    def test_state_retired_is_record_not_in_use(self):
        self._assert_record_not_in_use(STATE_RETIRED)


class UntrustedTest(unittest.TestCase):
    def _assert_untrusted(self, verdict, code, fields):
        decision = decide(verdict, code, fields)
        self.assertEqual(decision, Decision(outcome=UNTRUSTED),
                         (verdict, code, fields))
        self.assertIsNone(decision.reasons)
        self.assertIsNone(decision.state_code)

    def test_other_verdict_is_untrusted(self):
        self._assert_untrusted("done", REBIND_REFUSED, {"reasons": ["x"]})
        self._assert_untrusted("done", STATE_CREATING, {})
        self._assert_untrusted("not trusted", REBOUND, {})
        self._assert_untrusted(None, REBOUND, {})

    def test_other_code_is_untrusted(self):
        self._assert_untrusted(DONE, "REBIND_DONE", {})
        self._assert_untrusted(REFUSED, "VERIFIED", {})
        self._assert_untrusted(REFUSED, "", {})

    def test_verdict_and_code_that_do_not_belong_together(self):
        self._assert_untrusted(DONE, REBIND_REFUSED, {"reasons": ["x"]})
        self._assert_untrusted(REFUSED, REBOUND, {})

    def test_state_active_is_untrusted(self):
        self._assert_untrusted(REFUSED, "STATE_ACTIVE", {})

    def test_any_other_state_word_is_untrusted(self):
        self._assert_untrusted(REFUSED, "STATE_FROZEN", {})
        self._assert_untrusted(REFUSED, "STATE", {})
        self._assert_untrusted(REFUSED, "state_retired", {})

    def test_field_with_rebound_is_untrusted(self):
        self._assert_untrusted(DONE, REBOUND, {"reasons": ["x"]})
        self._assert_untrusted(DONE, REBOUND, {"other": 1})

    def test_field_with_state_code_is_untrusted(self):
        self._assert_untrusted(REFUSED, STATE_CREATING, {"reasons": ["x"]})
        self._assert_untrusted(REFUSED, STATE_RETIRING, {"other": 1})
        self._assert_untrusted(REFUSED, STATE_RETIRED, {"reasons": []})

    def test_reasons_missing_is_untrusted(self):
        self._assert_untrusted(REFUSED, REBIND_REFUSED, {})

    def test_reasons_empty_is_untrusted(self):
        self._assert_untrusted(REFUSED, REBIND_REFUSED, {"reasons": []})

    def test_reasons_not_all_strings_is_untrusted(self):
        self._assert_untrusted(REFUSED, REBIND_REFUSED, {"reasons": ["x", 1]})
        self._assert_untrusted(REFUSED, REBIND_REFUSED, {"reasons": ["x", None]})
        self._assert_untrusted(REFUSED, REBIND_REFUSED, {"reasons": 7})
        self._assert_untrusted(REFUSED, REBIND_REFUSED, {"reasons": "x"})

    def test_field_other_than_reasons_is_untrusted(self):
        self._assert_untrusted(REFUSED, REBIND_REFUSED, {"code": "x"})
        self._assert_untrusted(
            REFUSED, REBIND_REFUSED,
            {"reasons": ["x"], "extra": "y"})

    def test_fields_not_a_mapping_is_untrusted(self):
        self._assert_untrusted(DONE, REBOUND, None)
        self._assert_untrusted(DONE, REBOUND, "fields")

    def test_unhashable_code_is_untrusted(self):
        self._assert_untrusted(REFUSED, ["STATE_CREATING"], {})


class InputNeverChangedTest(unittest.TestCase):
    def _assert_inputs_unchanged(self, verdict, code, fields):
        saved = copy.deepcopy((verdict, code, fields))
        decide(verdict, code, fields)
        self.assertEqual((verdict, code, fields), saved,
                         (verdict, code, fields))

    def test_inputs_are_never_changed(self):
        reasons = ["device id changed", "lease holder differs"]
        fields = {"reasons": reasons}
        self._assert_inputs_unchanged(DONE, REBOUND, {})
        self._assert_inputs_unchanged(DONE, REBOUND, fields)
        self._assert_inputs_unchanged(REFUSED, REBIND_REFUSED, fields)
        self._assert_inputs_unchanged(REFUSED, STATE_CREATING, {})
        self._assert_inputs_unchanged(REFUSED, STATE_RETIRING, {"reasons": []})
        self._assert_inputs_unchanged(REFUSED, STATE_RETIRED, fields)
        self._assert_inputs_unchanged(REFUSED, REBIND_REFUSED,
                                      {"reasons": ["x", 1]})
        self._assert_inputs_unchanged(REFUSED, REBIND_REFUSED, {})
        self._assert_inputs_unchanged("done", "REBIND_DONE", fields)
        self._assert_inputs_unchanged(DONE, REBOUND, None)
        self.assertEqual(fields["reasons"], reasons)
        self.assertEqual(reasons, ["device id changed", "lease holder differs"])

    def test_decision_reasons_do_not_share_the_input_list(self):
        reasons = ["device id changed"]
        decision = decide(REFUSED, REBIND_REFUSED, {"reasons": reasons})
        decision.reasons.append("tampered")
        self.assertEqual(reasons, ["device id changed"])


if __name__ == '__main__':
    unittest.main()
