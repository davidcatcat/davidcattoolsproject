"""Tests for the #2787 R6 retire execute gate (treeguard.retire_execute_gate).

The module under test is a pure decision function: it takes the plan digest
the caller approved, the plan digest recomputed from fresh facts under the
registry lock, and the fresh refusal reasons from that recomputation, and it
decides ``allowed`` only when both digests are well-formed lowercase
SHA-256 hex strings, they are equal, and the fresh list is empty.

These tests are side-effect free: they read nothing and write nothing (no
file, environment, network or subprocess access), so they write nothing
outside a temporary directory by construction. No credential-shaped strings
appear in this file; digests are synthetic hex placeholders and the fresh
reasons are plain upper-case reason codes.
"""

import os
import re
import sys
import unittest

_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if _ROOT not in sys.path:
    sys.path.insert(0, _ROOT)

from treeguard import retire_execute_gate as geg  # noqa: E402

# Synthetic digests: 64 lowercase hex characters.
DIGEST_A = 'a' * 64
DIGEST_B = 'b' * 64
HEX_RE = re.compile(r'[0-9a-f]{64}', re.IGNORECASE)


class AllowedTest(unittest.TestCase):
    def test_equal_wellformed_digests_and_empty_fresh_list_are_allowed(self):
        decision = geg.decide_execute_gate(DIGEST_A, DIGEST_A, [])
        self.assertTrue(decision.allowed)
        self.assertEqual(decision.reasons, ())
        self.assertEqual(decision.fresh_count, 0)
        self.assertEqual(decision.passthrough, ())

    def test_allowed_decision_has_no_fixed_reason(self):
        decision = geg.decide_execute_gate(DIGEST_A, DIGEST_A, [])
        for reason in geg.FIXED_REASONS:
            self.assertNotIn(reason, decision.reasons)


class StalePlanTest(unittest.TestCase):
    def test_different_digests_give_stale_plan(self):
        decision = geg.decide_execute_gate(DIGEST_A, DIGEST_B, [])
        self.assertFalse(decision.allowed)
        self.assertEqual(decision.reasons, (geg.REASON_STALE_PLAN,))
        self.assertEqual(decision.fresh_count, 0)

    def test_stale_and_fresh_refusals_apply_together(self):
        decision = geg.decide_execute_gate(
            DIGEST_A, DIGEST_B, ['IDENTITY_MISMATCH', 'HEAD_MOVED'])
        self.assertFalse(decision.allowed)
        self.assertEqual(
            decision.reasons,
            (geg.REASON_STALE_PLAN, geg.REASON_FRESH_REFUSALS_PRESENT))
        self.assertEqual(decision.fresh_count, 2)
        self.assertEqual(decision.passthrough,
                         ('IDENTITY_MISMATCH', 'HEAD_MOVED'))


class FreshRefusalsTest(unittest.TestCase):
    def test_nonempty_fresh_list_gives_fresh_refusal_with_count(self):
        decision = geg.decide_execute_gate(
            DIGEST_A, DIGEST_A,
            ['IDENTITY_MISMATCH', 'LEASE_EXPIRED', 'HEAD_MOVED',
             'WORKTREE_DIRTY'])
        self.assertFalse(decision.allowed)
        self.assertEqual(decision.reasons,
                         (geg.REASON_FRESH_REFUSALS_PRESENT,))
        self.assertEqual(decision.fresh_count, 4)
        self.assertEqual(
            decision.passthrough,
            ('IDENTITY_MISMATCH', 'LEASE_EXPIRED', 'HEAD_MOVED',
             'WORKTREE_DIRTY'))

    def test_count_is_never_embedded_in_a_reason(self):
        decision = geg.decide_execute_gate(
            DIGEST_A, DIGEST_A, ['IDENTITY_MISMATCH'] * 10)
        self.assertEqual(decision.fresh_count, 10)
        for reason in decision.reasons:
            self.assertNotIn('10', reason)
            self.assertEqual(reason, geg.REASON_FRESH_REFUSALS_PRESENT)

    def test_passthrough_keeps_only_uppercase_reason_strings(self):
        decision = geg.decide_execute_gate(
            DIGEST_A, DIGEST_A,
            ['IDENTITY_MISMATCH', 'lower case reason', 'HEAD_MOVED'])
        self.assertFalse(decision.allowed)
        self.assertEqual(
            decision.reasons,
            (geg.REASON_FRESH_REFUSALS_PRESENT, geg.REASON_INVALID_INPUT))
        self.assertEqual(decision.fresh_count, 3)
        self.assertEqual(decision.passthrough,
                         ('IDENTITY_MISMATCH', 'HEAD_MOVED'))


class MalformedDigestTest(unittest.TestCase):
    def test_malformed_approved_digest_gives_fixed_reason(self):
        for bad in ('', 'a' * 63, 'a' * 65, 'g' * 64, 'z' * 64, 'ab',
                    None, 123, 4.5, ['a']):
            decision = geg.decide_execute_gate(bad, DIGEST_A, [])
            self.assertFalse(decision.allowed, bad)
            self.assertIn(geg.REASON_MALFORMED_DIGEST, decision.reasons, bad)

    def test_malformed_recomputed_digest_gives_fixed_reason(self):
        decision = geg.decide_execute_gate(DIGEST_A, 'b' * 63, [])
        self.assertFalse(decision.allowed)
        self.assertIn(geg.REASON_MALFORMED_DIGEST, decision.reasons)

    def test_uppercase_digest_is_malformed_even_when_equal(self):
        decision = geg.decide_execute_gate('A' * 64, 'A' * 64, [])
        self.assertFalse(decision.allowed)
        self.assertEqual(decision.reasons, (geg.REASON_MALFORMED_DIGEST,))
        self.assertNotIn(geg.REASON_STALE_PLAN, decision.reasons)

    def test_uppercase_digest_is_not_a_wellformed_digest(self):
        decision = geg.decide_execute_gate(DIGEST_A.upper(), DIGEST_A, [])
        self.assertFalse(decision.allowed)
        self.assertEqual(decision.reasons, (geg.REASON_MALFORMED_DIGEST,))


class InvalidFreshReasonsTest(unittest.TestCase):
    def test_non_list_fresh_reasons_give_fixed_reason(self):
        for bad in ('LEASE_EXPIRED', ('LEASE_EXPIRED',), {'LEASE_EXPIRED'},
                    7, None, 3.5):
            decision = geg.decide_execute_gate(DIGEST_A, DIGEST_A, bad)
            self.assertFalse(decision.allowed, bad)
            self.assertIn(geg.REASON_INVALID_INPUT, decision.reasons, bad)
            self.assertEqual(decision.fresh_count, 0, bad)
            self.assertEqual(decision.passthrough, (), bad)

    def test_fresh_reason_that_is_not_an_uppercase_reason_string(self):
        for bad_item in ('lowercase reason', 'REASON WITH SPACE',
                         'REASON-WITH-DASH', '123', '', 7, None, b'OK',
                         ['OK'], ('OK',)):
            decision = geg.decide_execute_gate(DIGEST_A, DIGEST_A,
                                               [bad_item])
            self.assertFalse(decision.allowed, bad_item)
            self.assertIn(geg.REASON_INVALID_INPUT, decision.reasons,
                          bad_item)
            self.assertNotIn(bad_item, decision.passthrough, bad_item)

    def test_malformed_digest_and_non_list_fresh_reasons_together(self):
        decision = geg.decide_execute_gate('x', DIGEST_A, 'nope')
        self.assertFalse(decision.allowed)
        self.assertEqual(
            decision.reasons,
            (geg.REASON_MALFORMED_DIGEST, geg.REASON_INVALID_INPUT))


class NeverRaisesTest(unittest.TestCase):
    def test_garbage_inputs_never_raise(self):
        cases = (
            (None, None, None),
            (1, 2.5, object()),
            (DIGEST_A, DIGEST_B, [None, 'x', 3]),
            (DIGEST_A, DIGEST_A, 'not-a-list'),
            ('', '', {}),
            ('g' * 64, 'G' * 64, ['BAD REASON']),
        )
        for args in cases:
            with self.subTest(args=args):
                decision = geg.decide_execute_gate(*args)
                self.assertIsInstance(decision, geg.GateDecision)
                self.assertFalse(decision.allowed)
                for reason in decision.reasons:
                    self.assertIn(reason, geg.FIXED_REASONS)


class NoDigestInReasonTest(unittest.TestCase):
    def test_no_reason_contains_a_digest(self):
        decision = geg.decide_execute_gate(
            DIGEST_A, DIGEST_B, ['IDENTITY_MISMATCH'])
        for reason in decision.reasons:
            self.assertNotIn(DIGEST_A, reason)
            self.assertNotIn(DIGEST_B, reason)
            self.assertIsNone(HEX_RE.search(reason), reason)
        self.assertEqual(decision.fresh_count, 1)
        self.assertEqual(decision.passthrough, ('IDENTITY_MISMATCH',))

    def test_allowed_decision_never_carries_a_digest_either(self):
        decision = geg.decide_execute_gate(DIGEST_A, DIGEST_A, [])
        for field in (decision.reasons, decision.passthrough):
            for value in field:
                self.assertIsNone(HEX_RE.search(value), value)
        self.assertTrue(decision.allowed)


class NewlineRegressionTest(unittest.TestCase):
    """Regression (review F1): Python's "$" anchor matches before a final
    newline, so the gate must use true full-string matching."""

    def test_digest_with_trailing_newline_is_malformed_even_if_equal(self):
        decision = geg.decide_execute_gate(
            DIGEST_A + '\n', DIGEST_A + '\n', [])
        self.assertFalse(decision.allowed)
        self.assertEqual(
            decision.reasons, (geg.REASON_MALFORMED_DIGEST,))

    def test_digest_with_trailing_newline_is_malformed(self):
        decision = geg.decide_execute_gate(DIGEST_A + '\n', DIGEST_A, [])
        self.assertFalse(decision.allowed)
        self.assertEqual(
            decision.reasons, (geg.REASON_MALFORMED_DIGEST,))

    def test_reason_with_trailing_newline_is_not_passed_through(self):
        decision = geg.decide_execute_gate(
            DIGEST_A, DIGEST_A, ['LEASE_EXPIRED\n'])
        self.assertFalse(decision.allowed)
        self.assertIn(geg.REASON_INVALID_INPUT, decision.reasons)
        self.assertNotIn('LEASE_EXPIRED\n', decision.passthrough)
        self.assertEqual(decision.fresh_count, 1)

    def test_clean_digest_and_reason_still_accepted(self):
        decision = geg.decide_execute_gate(
            DIGEST_A, DIGEST_A, ['LEASE_EXPIRED'])
        self.assertFalse(decision.allowed)
        self.assertEqual(
            decision.reasons, (geg.REASON_FRESH_REFUSALS_PRESENT,))
        self.assertEqual(decision.passthrough, ('LEASE_EXPIRED',))


class ExactTypesRegressionTest(unittest.TestCase):
    """Regression (review F1, round 6): a populated list subclass whose
    __iter__ yields nothing hid its fresh refusal -- the gate saw an
    "empty" list and answered allowed=True. The gate now accepts
    exactly the built-in list, checked with ``type(x) is list`` (never
    isinstance), so no overridden method of the input is ever called
    and every list subclass is refused with INVALID_INPUT."""

    def test_populated_list_subclass_with_empty_iter_is_refused(self):
        # F1: __iter__ yields nothing although the list holds a fresh
        # refusal. The stored reason must not hide, the gate must
        # refuse, and the hidden reason must not leak into passthrough.
        class HiddenList(list):
            def __iter__(self):
                return iter(())

        hidden = HiddenList(['LEASE_EXPIRED'])
        decision = geg.decide_execute_gate(DIGEST_A, DIGEST_A, hidden)
        self.assertFalse(decision.allowed)
        self.assertEqual(decision.reasons, (geg.REASON_INVALID_INPUT,))
        self.assertEqual(decision.fresh_count, 0)
        self.assertEqual(decision.passthrough, ())

    def test_list_subclass_raising_from_iter_is_refused(self):
        class RaisingIterList(list):
            def __iter__(self):
                raise RuntimeError('boom')

        decision = geg.decide_execute_gate(
            DIGEST_A, DIGEST_A, RaisingIterList(['LEASE_EXPIRED']))
        self.assertFalse(decision.allowed)
        self.assertEqual(decision.reasons, (geg.REASON_INVALID_INPUT,))
        self.assertEqual(decision.fresh_count, 0)
        self.assertEqual(decision.passthrough, ())

    def test_list_subclass_raising_from_iter_and_len_is_refused(self):
        class RaisingBothList(list):
            def __len__(self):
                raise RuntimeError('boom')

            def __iter__(self):
                raise RuntimeError('boom')

        decision = geg.decide_execute_gate(
            DIGEST_A, DIGEST_A, RaisingBothList(['LEASE_EXPIRED']))
        self.assertFalse(decision.allowed)
        self.assertEqual(decision.reasons, (geg.REASON_INVALID_INPUT,))
        self.assertEqual(decision.fresh_count, 0)
        self.assertEqual(decision.passthrough, ())

    def test_list_subclass_lying_len_is_not_counted(self):
        # __len__ lies (0) and the subclass is refused anyway: the count
        # must stay 0 and the reason must not leak into passthrough.
        class LyingLenList(list):
            def __len__(self):
                return 0

        decision = geg.decide_execute_gate(
            DIGEST_A, DIGEST_A, LyingLenList(['LEASE_EXPIRED']))
        self.assertFalse(decision.allowed)
        self.assertEqual(decision.reasons, (geg.REASON_INVALID_INPUT,))
        self.assertEqual(decision.fresh_count, 0)
        self.assertEqual(decision.passthrough, ())

    def test_list_subclass_raising_len_is_not_counted(self):
        # __len__ raises and the subclass is refused anyway: the gate
        # must never raise and the count must stay 0.
        class RaisingLenList(list):
            def __len__(self):
                raise RuntimeError('boom')

        decision = geg.decide_execute_gate(
            DIGEST_A, DIGEST_A, RaisingLenList(['LEASE_EXPIRED']))
        self.assertFalse(decision.allowed)
        self.assertEqual(decision.reasons, (geg.REASON_INVALID_INPUT,))
        self.assertEqual(decision.fresh_count, 0)
        self.assertEqual(decision.passthrough, ())


class StrSubclassRegressionTest(unittest.TestCase):
    """Regression (round 6): a digest must be exactly the built-in str
    (type(x) is str, never isinstance), so a str subclass -- even one
    whose text looks like a clean 64-character lowercase hex digest --
    is MALFORMED_DIGEST, and a fresh reason of a str subclass is never
    passed through."""

    def test_str_subclass_digest_is_malformed_even_if_clean_hex(self):
        class DigestStr(str):
            pass

        clean = DigestStr(DIGEST_A)
        decision = geg.decide_execute_gate(clean, DIGEST_A, [])
        self.assertFalse(decision.allowed)
        self.assertEqual(decision.reasons, (geg.REASON_MALFORMED_DIGEST,))

    def test_str_subclass_digest_lying_ne_is_malformed(self):
        class LyingNeDigest(str):
            def __ne__(self, other):
                return False

        lying = LyingNeDigest(DIGEST_A)
        self.assertFalse(lying.__ne__(DIGEST_B))  # sanity: the lie holds
        decision = geg.decide_execute_gate(lying, DIGEST_B, [])
        self.assertFalse(decision.allowed)
        self.assertEqual(decision.reasons, (geg.REASON_MALFORMED_DIGEST,))

    def test_str_subclass_digest_raising_ne_is_malformed(self):
        class RaisingNeDigest(str):
            def __ne__(self, other):
                raise RuntimeError('boom')

        raising = RaisingNeDigest(DIGEST_A)
        with self.assertRaises(RuntimeError):
            raising.__ne__(DIGEST_B)  # sanity: the raise holds
        decision = geg.decide_execute_gate(raising, DIGEST_B, [])
        self.assertFalse(decision.allowed)
        self.assertEqual(decision.reasons, (geg.REASON_MALFORMED_DIGEST,))

    def test_str_subclass_equal_digests_are_not_allowed(self):
        class DigestStr(str):
            pass

        decision = geg.decide_execute_gate(
            DigestStr(DIGEST_A), DigestStr(DIGEST_A), [])
        self.assertFalse(decision.allowed)
        self.assertEqual(decision.reasons, (geg.REASON_MALFORMED_DIGEST,))

    def test_str_subclass_fresh_reason_is_not_passed_through(self):
        class ReasonStr(str):
            pass

        decision = geg.decide_execute_gate(
            DIGEST_A, DIGEST_A, [ReasonStr('LEASE_EXPIRED')])
        self.assertFalse(decision.allowed)
        self.assertEqual(
            decision.reasons,
            (geg.REASON_FRESH_REFUSALS_PRESENT, geg.REASON_INVALID_INPUT))
        self.assertEqual(decision.fresh_count, 1)
        self.assertEqual(decision.passthrough, ())


if __name__ == '__main__':
    unittest.main()
