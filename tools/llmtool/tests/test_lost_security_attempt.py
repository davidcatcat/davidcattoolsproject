"""A lost duplicate security attempt after a bound PASS does not block the head.

On 2026-12-07 a drive loop dispatched security reviews again and again at one
head; the drives were stopped by SIGTERM. Task 74d31469 (PR 3806) kept security
v110 CLAIMED at head 6a9312a1 after v92 to v109 PASS, and Task ffde2fe3 (PR 3803)
kept v97 CLAIMED after v95 and v96 PASS. No reviewer session was ever bound and
no verdict was posted. The formal-dispatch gate refused every claim that was not
COMPLETED, and no command could settle a security claim, so both heads were
refused REVIEW_SECURITY_NOT_PASS for good.

The same-version review dispatch turns such a CLAIMED claim into UNKNOWN. An
UNKNOWN security claim that never bound a session and holds no result, at a
head whose earlier security claim is a COMPLETED PASS, is a lost attempt: it
neither refuses nor passes.
"""

from pathlib import Path
import sys
import unittest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from llmtool import review_result, task_advance  # noqa: E402

try:
    from tests.test_security_gate_ruling_comment_2087 import HEAD, _fake_github
except ImportError:
    from test_security_gate_ruling_comment_2087 import HEAD, _fake_github

NOT_PASS = 'MERGE_SECURITY_REVIEW_NOT_PASS'


def security_claim(verdict='PASS', version=91, state='COMPLETED', head=HEAD):
    return {'pr': 17, 'head_sha': head, 'version': version, 'review_kind': 'security',
            'state': state, 'review_result': {'verdict': verdict, 'head': head}}


def lost_claim(version=92, state='UNKNOWN', head=HEAD, **changes):
    # The shape stored on 74d31469 v110 after the same-version dispatch.
    claim = {'pr': 17, 'head_sha': head, 'version': version, 'review_kind': 'security',
             'state': state, 'native_session_id': None,
             'reviewer_task': 'reviewer-' + 'a' * 20,
             'unknown_reason': 'CAUSE_NOT_ESTABLISHED'}
    claim.update(changes)
    return claim


def gate(claims):
    return task_advance._merge_security_claim(
        {'review_dispatch_claim': claims}, 17, HEAD, [],
        github_get=_fake_github([])[1])


class LostAttemptRuleTests(unittest.TestCase):
    def test_unknown_unbound_attempt_after_a_pass_is_lost(self):
        claims = [security_claim(), lost_claim()]
        self.assertTrue(review_result.is_lost_security_attempt(claims, claims[1]))

    def test_a_later_pass_at_the_same_head_also_makes_it_lost(self):
        # 0ac29ff4: v92 stopped UNKNOWN on a quota limit, v93 then passes.
        claims = [lost_claim(version=92), security_claim(version=93)]
        self.assertTrue(review_result.is_lost_security_attempt(claims, claims[0]))
        self.assertIsNone(gate(claims))

    def test_claimed_attempt_may_still_run_and_is_never_lost(self):
        claims = [security_claim(), lost_claim(state='CLAIMED')]
        self.assertFalse(review_result.is_lost_security_attempt(claims, claims[1]))

    def test_bound_session_or_any_result_is_never_lost(self):
        for changes in ({'native_session_id': 'session-1'},
                        {'failure_reason': 'REVIEW_NOT_POSTED'},
                        {'bind_failure_reason': 'X'},
                        {'review_result': {'verdict': 'FIX', 'head': HEAD}},
                        {'comment_result': {'verdict': 'FIX'}}):
            with self.subTest(changes=changes):
                claims = [security_claim(), lost_claim(**changes)]
                self.assertFalse(review_result.is_lost_security_attempt(claims, claims[1]))

    def test_needs_a_pass_at_the_same_head(self):
        cases = (
            [security_claim('FIX'), lost_claim()],
            [security_claim(head='b' * 40), lost_claim()],
            [security_claim(state='DISPATCHED'), lost_claim()],
            [lost_claim()],
        )
        for claims in cases:
            with self.subTest(claims=claims):
                self.assertFalse(review_result.is_lost_security_attempt(claims, claims[-1]))

    def test_formal_claim_is_never_a_lost_security_attempt(self):
        formal = dict(lost_claim(version=2), review_kind='formal')
        claims = [security_claim(), formal]
        self.assertFalse(review_result.is_lost_security_attempt(claims, formal))


class GateTests(unittest.TestCase):
    def test_gate_passes_with_a_lost_attempt_after_a_pass(self):
        self.assertIsNone(gate([security_claim(), security_claim(version=92), lost_claim(93)]))

    def test_gate_still_refuses_a_claimed_attempt(self):
        self.assertEqual(gate([security_claim(), lost_claim(state='CLAIMED')]), NOT_PASS)

    def test_gate_still_refuses_an_unknown_attempt_without_a_pass(self):
        self.assertEqual(gate([lost_claim(91)]), NOT_PASS)

    def test_gate_still_refuses_a_fix_after_the_lost_attempt(self):
        claims = [security_claim(), lost_claim(), security_claim('FIX', version=93)]
        self.assertEqual(gate(claims), NOT_PASS)


if __name__ == '__main__':
    unittest.main()
