"""#3989 pins: treeguard_identity.decide on a TreeGuard verify answer.

The module is pure: it is given the verdict, code and fields that llmtool
read from a verify answer and says matches, differs with the reasons
TreeGuard gave, or is not trusted.  These tests pin the exact shapes that
are trusted, the order in which the refusal reasons come back, and that
every other shape is not trusted with no reasons.  They read no file, touch
no environment and start no process.
"""

import copy
import unittest

from llmtool import treeguard_identity as ti


class DecisionShapesTest(unittest.TestCase):
    def test_done_verified_with_no_field_matches_and_gives_no_reasons(self):
        decision = ti.decide(ti.DONE, ti.VERIFIED, {})
        self.assertEqual(ti.MATCHES, decision.outcome)
        self.assertIsNone(decision.reasons)

    def test_refused_identity_mismatch_differs_with_reasons_in_given_order(self):
        reasons = [
            'last commit moved ahead of the record',
            'recorded base ref no longer matches the branch base',
            'worktree files differ from the recorded snapshot',
        ]
        decision = ti.decide(ti.REFUSED, ti.IDENTITY_MISMATCH,
                             {'reasons': reasons})
        self.assertEqual(ti.DIFFERS, decision.outcome)
        self.assertEqual(reasons, decision.reasons)
        self.assertIsInstance(decision.reasons, list)


class UntrustedShapesTest(unittest.TestCase):
    def assertUntrusted(self, verdict, code, fields):
        decision = ti.decide(verdict, code, fields)
        self.assertEqual(ti.UNTRUSTED, decision.outcome)
        self.assertIsNone(decision.reasons)

    def test_other_verdict_with_verified_code_is_not_trusted(self):
        self.assertUntrusted('refused', ti.VERIFIED, {})

    def test_other_code_with_done_verdict_is_not_trusted(self):
        self.assertUntrusted(ti.DONE, ti.IDENTITY_MISMATCH,
                             {'reasons': ['changed after reboot']})

    def test_verdict_and_code_that_do_not_belong_together(self):
        self.assertUntrusted(ti.DONE, ti.IDENTITY_MISMATCH, {})
        self.assertUntrusted(ti.REFUSED, ti.VERIFIED, {})

    def test_field_on_verified_answer_is_not_trusted(self):
        self.assertUntrusted(ti.DONE, ti.VERIFIED,
                             {'reasons': ['changed after reboot']})

    def test_missing_reasons_field_is_not_trusted(self):
        self.assertUntrusted(ti.REFUSED, ti.IDENTITY_MISMATCH, {})

    def test_empty_reasons_is_not_trusted(self):
        self.assertUntrusted(ti.REFUSED, ti.IDENTITY_MISMATCH, {'reasons': []})

    def test_reasons_that_are_not_all_strings_are_not_trusted(self):
        self.assertUntrusted(
            ti.REFUSED, ti.IDENTITY_MISMATCH,
            {'reasons': ['changed after reboot', 3]})
        self.assertUntrusted(
            ti.REFUSED, ti.IDENTITY_MISMATCH, {'reasons': [None]})
        self.assertUntrusted(
            ti.REFUSED, ti.IDENTITY_MISMATCH,
            {'reasons': ('changed after reboot',)})

    def test_field_other_than_reasons_is_not_trusted(self):
        self.assertUntrusted(
            ti.REFUSED, ti.IDENTITY_MISMATCH,
            {'reasons': ['changed after reboot'], 'digest': '0' * 40})

    def test_fields_that_are_not_a_mapping_are_not_trusted(self):
        self.assertUntrusted(ti.DONE, ti.VERIFIED, None)
        self.assertUntrusted(ti.REFUSED, ti.IDENTITY_MISMATCH,
                             ('reasons',))


class InputNotChangedTest(unittest.TestCase):
    def test_the_input_is_never_changed(self):
        reasons = [
            'last commit moved ahead of the record',
            'worktree files differ from the recorded snapshot',
        ]
        fields = {'reasons': reasons}
        original = copy.deepcopy(fields)
        self.assertEqual(ti.DIFFERS, ti.decide(
            ti.REFUSED, ti.IDENTITY_MISMATCH, fields).outcome)
        self.assertEqual(original, fields)
        self.assertIs(fields['reasons'], reasons)

        untrusted = ti.decide(ti.REFUSED, ti.IDENTITY_MISMATCH,
                              {'reasons': ['changed', 3]})
        self.assertEqual(ti.UNTRUSTED, untrusted.outcome)


if __name__ == '__main__':
    unittest.main()