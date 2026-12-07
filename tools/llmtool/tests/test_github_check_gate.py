"""#2793 A13.2: GitHub check result -> merge gate evidence, fail closed.

#3560: a PASS is passed evidence only with a bound workflow-run answer.
"""

import unittest
from unittest import mock

from llmtool import evidence_binding
from llmtool import github_check_gate
from llmtool import github_run_binding
from llmtool.github_check_result import (
    CHECK_RESULT_FAIL,
    CHECK_RESULT_NOT_RUN,
    CHECK_RESULT_PASS,
    CHECK_RESULT_PENDING,
    GITHUB_CHECK_RESULT_INCOMPLETE,
    CheckResult,
    GithubCheckResultError,
    check_result,
)
from llmtool.github_run_binding import (
    GITHUB_RUN_BINDING_EVENT_NOT_PUSH,
    GITHUB_RUN_BOUND,
)
from llmtool.merge_gate_decision import (
    MERGE_ALLOWED,
    ConfiguredCheck,
    FormalPass,
    NotTestedStatus,
    RequiredCheckEvidence,
    TestOutcome,
    decide_merge_gate,
)

PROJECT = 'project-key'
HEAD = 'a' * 40
CHECK_NAME = 'required-check'
APP_ID = 17
BOUND = GITHUB_RUN_BOUND
REFUSED = GITHUB_RUN_BINDING_EVENT_NOT_PUSH
_DEFAULT = object()


class _BoundLookalike(str):
    """A str subclass equal to the bound answer; not the exact type."""


def configured(mode='github', tests=(CHECK_NAME,)):
    return ConfiguredCheck(name=CHECK_NAME, mode=mode, tests=tests)


def decide(evidence, *, head=HEAD, formal_pass=_DEFAULT, check=None):
    if formal_pass is _DEFAULT:
        formal_pass = FormalPass(passed=True, head=HEAD)
    return decide_merge_gate(
        merge_kind='automatic',
        project=PROJECT,
        head=head,
        formal_pass=formal_pass,
        configured_checks=(check or configured(),),
        required_checks=(evidence,),
        not_tested=NotTestedStatus(active=False),
    )


def main_evidence(state):
    """The evidence main builds for a mapped result at PROJECT and HEAD."""
    return RequiredCheckEvidence(
        name=CHECK_NAME,
        state=state,
        project=PROJECT,
        head=HEAD,
        recorded_mode='github',
        selected_tests=(CHECK_NAME,),
        test_outcomes=(TestOutcome(name=CHECK_NAME, outcome=state),),
    )


def fail_closed_evidence():
    return RequiredCheckEvidence(name=CHECK_NAME, state='unknown')


class GithubCheckGateTests(unittest.TestCase):
    def test_every_check_result_feeds_the_merge_gate(self):
        table = (
            (CHECK_RESULT_PASS, 'passed', MERGE_ALLOWED, True),
            (CHECK_RESULT_FAIL, 'failed', 'REQUIRED_CHECK_FAILED', False),
            (CHECK_RESULT_PENDING, 'pending', 'REQUIRED_CHECK_PENDING', False),
            (CHECK_RESULT_NOT_RUN, 'missing', 'REQUIRED_CHECK_MISSING', False),
        )
        for status, state, code, allowed in table:
            with self.subTest(status=status):
                evidence = github_check_gate.build_required_check_evidence(
                    PROJECT, HEAD, configured(), CheckResult(status, 1), BOUND
                )
                self.assertIs(type(evidence), RequiredCheckEvidence)
                self.assertEqual(evidence.name, CHECK_NAME)
                self.assertEqual(evidence.state, state)
                self.assertEqual(evidence.project, PROJECT)
                self.assertEqual(evidence.head, HEAD)
                self.assertEqual(evidence.recorded_mode, 'github')
                self.assertEqual(evidence.selected_tests, (CHECK_NAME,))
                self.assertEqual(
                    [(outcome.name, outcome.outcome)
                     for outcome in evidence.test_outcomes],
                    [(CHECK_NAME, state)],
                )

                decision = decide(evidence)
                self.assertEqual(decision.allowed, allowed)
                self.assertEqual(decision.code, code)

    def test_only_pass_at_the_exact_head_with_formal_pass_is_allowed(self):
        evidence = github_check_gate.build_required_check_evidence(
            PROJECT, HEAD, configured(), CheckResult(CHECK_RESULT_PASS, 1),
            BOUND,
        )
        self.assertEqual(decide(evidence).code, MERGE_ALLOWED)

        missing_formal = decide(evidence, formal_pass=None)
        self.assertFalse(missing_formal.allowed)
        self.assertEqual(missing_formal.code, 'FORMAL_PASS_MISSING')

        other_formal = decide(
            evidence, formal_pass=FormalPass(passed=True, head='b' * 40)
        )
        self.assertFalse(other_formal.allowed)
        self.assertEqual(other_formal.code, 'FORMAL_PASS_HEAD_MISMATCH')

        other_head = 'b' * 40
        other_evidence = github_check_gate.build_required_check_evidence(
            PROJECT, other_head, configured(), CheckResult(CHECK_RESULT_PASS, 1),
            BOUND,
        )
        mismatch = decide(other_evidence)
        self.assertFalse(mismatch.allowed)
        self.assertEqual(mismatch.code, 'REQUIRED_CHECK_MISMATCHED')

    def test_refusals_map_to_the_gate_fail_closed_state(self):
        refused = GithubCheckResultError(GITHUB_CHECK_RESULT_INCOMPLETE)
        cases = (
            ('non-github mode', PROJECT, HEAD,
             configured(mode='local'), CheckResult(CHECK_RESULT_PASS, 1)),
            ('short head', PROJECT, 'a' * 39,
             configured(), CheckResult(CHECK_RESULT_PASS, 1)),
            ('uppercase head', PROJECT, 'A' * 40,
             configured(), CheckResult(CHECK_RESULT_PASS, 1)),
            ('check result refusal', PROJECT, HEAD, configured(), refused),
            ('unexpected result object', PROJECT, HEAD, configured(),
             ValueError('synthetic caller value')),
        )
        for label, project, head, check, result in cases:
            with self.subTest(label=label):
                evidence = github_check_gate.build_required_check_evidence(
                    project, head, check, result, BOUND
                )
                self.assertEqual(evidence.state, 'unknown')
                self.assertNotEqual(evidence.state, 'passed')
                self.assertIsNone(evidence.test_outcomes)

                decision = decide(evidence)
                self.assertFalse(decision.allowed)
                self.assertEqual(decision.code, 'REQUIRED_CHECK_UNKNOWN')

    def test_selection_must_be_exactly_the_check_name(self):
        for tests in (('other-check',), (CHECK_NAME, 'other-check')):
            with self.subTest(tests=tests):
                check = configured(tests=tests)
                evidence = github_check_gate.build_required_check_evidence(
                    PROJECT, HEAD, check,
                    CheckResult(CHECK_RESULT_PASS, 1),
                    BOUND,
                )
                self.assertEqual(evidence.state, 'mismatched')
                self.assertIsNone(evidence.selected_tests)
                self.assertIsNone(evidence.test_outcomes)

                decision = decide(evidence, check=check)
                self.assertFalse(decision.allowed)
                self.assertEqual(decision.code, 'REQUIRED_CHECK_MISMATCHED')

    def test_evidence_binding_refusal_maps_to_fail_closed(self):
        evidence_map = {
            'project': '',
            'commit': HEAD,
            'mode': 'github',
            'results': {CHECK_NAME: 'PASS'},
        }
        expected = {
            'project': '',
            'commit': HEAD,
            'mode': 'github',
            'selection': (CHECK_NAME,),
        }
        accepted, code = evidence_binding.evidence_binding_status(
            evidence_map, expected=expected
        )
        self.assertFalse(accepted)
        self.assertIsNotNone(code)

        evidence = github_check_gate.build_required_check_evidence(
            '', HEAD, configured(), CheckResult(CHECK_RESULT_PASS, 1), BOUND
        )
        self.assertEqual(evidence.state, 'unknown')
        self.assertNotEqual(evidence.state, 'passed')

    def test_a_real_reader_refusal_is_fail_closed(self):
        with self.assertRaises(GithubCheckResultError) as caught:
            check_result(
                {'check_runs': [], 'total_count': 1},
                CHECK_NAME,
                HEAD,
                APP_ID,
            )
        self.assertEqual(str(caught.exception), GITHUB_CHECK_RESULT_INCOMPLETE)
        self.assertNotIn(CHECK_NAME, str(caught.exception))

        evidence = github_check_gate.build_required_check_evidence(
            PROJECT, HEAD, configured(), caught.exception, BOUND
        )
        self.assertEqual(evidence.state, 'unknown')

    def test_function_performs_no_file_io(self):
        with mock.patch('builtins.open', side_effect=AssertionError('file I/O')):
            evidence = github_check_gate.build_required_check_evidence(
                PROJECT, HEAD, configured(), CheckResult(CHECK_RESULT_PASS, 1),
                BOUND,
            )
        self.assertEqual(evidence.state, 'passed')


class GithubRunBindingInputTests(unittest.TestCase):
    """#3560: the binding answer decides whether a PASS is passed."""

    def build(self, status, answer):
        return github_check_gate.build_required_check_evidence(
            PROJECT, HEAD, configured(), CheckResult(status, 1), answer
        )

    def test_bound_pass_gives_the_passed_evidence_of_main(self):
        evidence = self.build(CHECK_RESULT_PASS, BOUND)
        self.assertEqual(evidence, main_evidence('passed'))
        self.assertEqual(decide(evidence).code, MERGE_ALLOWED)

    def test_pass_with_any_other_answer_is_never_passed(self):
        refusal_codes = sorted(github_run_binding.REFUSAL_CODES)
        # The list comes from the binding module, so a later code is covered.
        self.assertTrue(refusal_codes)
        self.assertNotIn(BOUND, refusal_codes)
        rows = [(code, code) for code in refusal_codes]
        rows += [
            ('missing answer', None),
            ('integer', 1),
            ('boolean', True),
            ('bytes', BOUND.encode('ascii')),
            ('tuple', (BOUND,)),
            ('bound lookalike str subclass', _BoundLookalike(BOUND)),
            ('empty text', ''),
            ('lower-case text', BOUND.lower()),
            ('padded text', BOUND + ' '),
            ('unknown text', 'GITHUB_RUN_SOMETHING_ELSE'),
        ]
        for label, answer in rows:
            with self.subTest(label=label):
                evidence = self.build(CHECK_RESULT_PASS, answer)
                self.assertEqual(evidence, fail_closed_evidence())
                self.assertNotEqual(evidence.state, 'passed')
                self.assertIsNone(evidence.project)
                self.assertIsNone(evidence.head)
                self.assertIsNone(evidence.recorded_mode)
                self.assertIsNone(evidence.selected_tests)
                self.assertIsNone(evidence.test_outcomes)

                decision = decide(evidence)
                self.assertFalse(decision.allowed)
                self.assertEqual(decision.code, 'REQUIRED_CHECK_UNKNOWN')

    def test_other_results_are_unchanged_by_the_answer(self):
        table = (
            (CHECK_RESULT_FAIL, 'failed'),
            (CHECK_RESULT_PENDING, 'pending'),
            (CHECK_RESULT_NOT_RUN, 'missing'),
        )
        for status, state in table:
            for answer in (BOUND, REFUSED):
                with self.subTest(status=status, answer=answer):
                    evidence = self.build(status, answer)
                    self.assertEqual(evidence, main_evidence(state))
                    self.assertNotEqual(evidence.state, 'passed')

    def test_existing_refusals_are_unchanged_by_the_answer(self):
        pass_result = CheckResult(CHECK_RESULT_PASS, 1)
        refused_result = GithubCheckResultError(GITHUB_CHECK_RESULT_INCOMPLETE)
        cases = (
            ('non-github mode', PROJECT, HEAD,
             configured(mode='local'), pass_result, 'unknown'),
            ('malformed head', PROJECT, 'A' * 40,
             configured(), pass_result, 'unknown'),
            ('other selection', PROJECT, HEAD,
             configured(tests=('other-check',)), pass_result, 'mismatched'),
            ('malformed result', PROJECT, HEAD,
             configured(), refused_result, 'unknown'),
            ('refused evidence binding', '', HEAD,
             configured(), pass_result, 'unknown'),
        )
        for label, project, head, check, result, state in cases:
            for answer in (BOUND, REFUSED, None):
                with self.subTest(label=label, answer=answer):
                    evidence = github_check_gate.build_required_check_evidence(
                        project, head, check, result, answer
                    )
                    self.assertEqual(
                        evidence,
                        RequiredCheckEvidence(name=CHECK_NAME, state=state),
                    )

    def test_never_raises_for_any_binding_answer(self):
        class _Hostile:
            def __eq__(self, other):
                raise AssertionError('compared')

            __hash__ = object.__hash__

        class _HostileStr(str):
            def __eq__(self, other):
                raise AssertionError('compared')

            __hash__ = str.__hash__

        for answer in (_Hostile(), _HostileStr(BOUND), object(), [], {}):
            for status in (CHECK_RESULT_PASS, CHECK_RESULT_FAIL,
                           CHECK_RESULT_PENDING, CHECK_RESULT_NOT_RUN):
                with self.subTest(answer=type(answer).__name__, status=status):
                    evidence = self.build(status, answer)
                    self.assertIs(type(evidence), RequiredCheckEvidence)
                    self.assertNotEqual(evidence.state, 'passed')


if __name__ == '__main__':
    unittest.main()
