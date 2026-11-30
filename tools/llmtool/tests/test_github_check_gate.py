"""A13.2 GitHub check result to merge-gate evidence (#2793)."""

import unittest
from unittest.mock import patch

from llmtool import github_check_gate
from llmtool import merge_gate_decision as merge
from llmtool.github_check_result import (
    CHECK_RESULT_FAIL,
    CHECK_RESULT_NOT_RUN,
    CHECK_RESULT_PASS,
    CHECK_RESULT_PENDING,
    GITHUB_CHECK_RESULT_INVALID,
    CheckResult,
    GithubCheckResultError,
)

HEAD = '0123456789abcdef0123456789abcdef01234567'
OTHER_HEAD = '89abcdef0123456789abcdef0123456789abcdef'
PROJECT = 'example-project'
CHECK_NAME = 'unit-tests'

# Existing merge-gate state words that block a merge.
BLOCKING_STATES = frozenset(
    ('failed', 'pending', 'unavailable', 'stale', 'mismatched', 'missing',
     'unknown')
)


def make_check(mode='github'):
    return merge.ConfiguredCheck(
        name=CHECK_NAME, mode=mode, tests=('test_one', 'test_two'),
    )


_UNSET = object()


def decide(evidence, *, configured_check=None, head=HEAD,
           formal_pass=_UNSET):
    if formal_pass is _UNSET:
        formal_pass = merge.FormalPass(passed=True, head=head)
    return merge.decide_merge_gate(
        merge_kind=merge.MERGE_KIND_AUTOMATIC,
        project=PROJECT,
        head=head,
        formal_pass=formal_pass,
        configured_checks=(configured_check or make_check(),),
        required_checks=(evidence,),
        not_tested=merge.NotTestedStatus(active=False),
    )


def evidence_for(check_result, *, configured_check=None, head=HEAD):
    return github_check_gate.github_required_check_evidence(
        project=PROJECT,
        head=head,
        configured_check=configured_check or make_check(),
        check_result=check_result,
    )


class GithubRequiredCheckEvidenceTests(unittest.TestCase):
    def test_only_a_passing_check_at_the_exact_head_allows_the_merge(self):
        cases = (
            ('pass', CheckResult(CHECK_RESULT_PASS, 11), HEAD,
             merge.FormalPass(passed=True, head=HEAD), True, merge.MERGE_ALLOWED),
            ('fail', CheckResult(CHECK_RESULT_FAIL, 12), HEAD,
             merge.FormalPass(passed=True, head=HEAD), False,
             'REQUIRED_CHECK_FAILED'),
            ('pending', CheckResult(CHECK_RESULT_PENDING, 13), HEAD,
             merge.FormalPass(passed=True, head=HEAD), False,
             'REQUIRED_CHECK_PENDING'),
            ('not run', CheckResult(CHECK_RESULT_NOT_RUN, None), HEAD,
             merge.FormalPass(passed=True, head=HEAD), False,
             'REQUIRED_CHECK_MISSING'),
            ('no formal pass', CheckResult(CHECK_RESULT_PASS, 14), HEAD,
             None, False, 'FORMAL_PASS_MISSING'),
            ('formal pass at another head', CheckResult(CHECK_RESULT_PASS, 15),
             HEAD, merge.FormalPass(passed=True, head=OTHER_HEAD), False,
             'FORMAL_PASS_HEAD_MISMATCH'),
            ('check evidence at another head', CheckResult(CHECK_RESULT_PASS, 16),
             OTHER_HEAD, merge.FormalPass(passed=True, head=OTHER_HEAD), False,
             'REQUIRED_CHECK_MISMATCHED'),
        )
        for label, result, target_head, formal_pass, allowed, code in cases:
            with self.subTest(label=label):
                evidence = evidence_for(result)
                with patch('builtins.open', side_effect=AssertionError('I/O')):
                    decision = decide(
                        evidence, head=target_head, formal_pass=formal_pass,
                    )
                self.assertEqual(decision.allowed, allowed)
                self.assertEqual(decision.code, code)

    def test_fail_closed_inputs_use_gate_state_words_without_raising(self):
        refusal = GithubCheckResultError(GITHUB_CHECK_RESULT_INVALID)
        cases = (
            ('non-github mode', make_check(mode='local'),
             CheckResult(CHECK_RESULT_PASS, 21), HEAD,
             'REQUIRED_CHECK_MISMATCHED'),
            ('short head', make_check(), CheckResult(CHECK_RESULT_PASS, 22),
             'abc', 'REQUIRED_CHECK_MISMATCHED'),
            ('uppercase head', make_check(), CheckResult(CHECK_RESULT_PASS, 23),
             HEAD.upper(), 'REQUIRED_CHECK_MISMATCHED'),
            ('check result refusal', make_check(), refusal, HEAD,
             'REQUIRED_CHECK_UNAVAILABLE'),
        )
        for label, configured, result, head, code in cases:
            with self.subTest(label=label):
                try:
                    with patch(
                        'builtins.open', side_effect=AssertionError('I/O'),
                    ):
                        evidence = evidence_for(
                            result, configured_check=configured, head=head,
                        )
                        decision = decide(
                            evidence,
                            configured_check=configured,
                            head=HEAD,
                        )
                except Exception as error:  # noqa: BLE001 - the test asserts none
                    self.fail(f'unexpected refusal: {error!r}')
                self.assertIn(evidence.state, BLOCKING_STATES)
                self.assertNotIn(PROJECT, repr(evidence))
                self.assertNotIn(str(head), repr(evidence))
                self.assertFalse(decision.allowed)
                self.assertEqual(decision.code, code)

    def test_refusal_message_does_not_include_the_offending_value(self):
        refusal = GithubCheckResultError(GITHUB_CHECK_RESULT_INVALID)
        self.assertEqual(str(refusal), GITHUB_CHECK_RESULT_INVALID)
        evidence = evidence_for(refusal)
        self.assertNotIn(CHECK_NAME, str(refusal))
        self.assertIn(evidence.state, BLOCKING_STATES)


if __name__ == '__main__':
    unittest.main()
