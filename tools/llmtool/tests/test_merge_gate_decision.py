"""#2793 A13.2: unit tests for pure merge-gate decision (synthetic values only)."""
import unittest

from llmtool.merge_gate_decision import (
    MERGE_ALLOWED,
    MERGE_KIND_AUTOMATIC,
    MERGE_KIND_MANUAL,
    FormalPass,
    HumanAcceptance,
    MergeGateDecision,
    NotTestedStatus,
    RequiredCheckEvidence,
    decide_merge_gate,
)

PROJECT_A = 'example/project-alpha'
PROJECT_B = 'example/project-beta'
HEAD_A = '1111111111111111111111111111111111111111'
HEAD_B = '2222222222222222222222222222222222222222'


def _valid_pass(head=HEAD_A):
    return FormalPass(passed=True, head=head)


def _passed_check(name='unit', project=PROJECT_A, head=HEAD_A,
                  expected_mode='remote', recorded_mode='remote'):
    return RequiredCheckEvidence(
        name=name,
        state='passed',
        project=project,
        head=head,
        expected_mode=expected_mode,
        recorded_mode=recorded_mode,
    )


def _valid_acceptance(project=PROJECT_A, head=HEAD_A, authorized=True):
    return HumanAcceptance(
        accepted=True,
        project=project,
        head=head,
        authorized=authorized,
    )


class NormalMergeTests(unittest.TestCase):
    def test_automatic_and_manual_allowed_with_pass_and_all_checks_passed(self):
        checks = (_passed_check('unit'), _passed_check('lint', expected_mode='github', recorded_mode='github'))
        for kind in (MERGE_KIND_AUTOMATIC, MERGE_KIND_MANUAL):
            with self.subTest(kind=kind):
                decision = decide_merge_gate(
                    merge_kind=kind,
                    project=PROJECT_A,
                    head=HEAD_A,
                    formal_pass=_valid_pass(),
                    required_checks=checks,
                    not_tested=NotTestedStatus(active=False),
                )
                self.assertEqual(
                    decision,
                    MergeGateDecision(allowed=True, code=MERGE_ALLOWED),
                )

    def test_zero_checks_without_not_tested_is_refused_for_both_kinds(self):
        for kind in (MERGE_KIND_AUTOMATIC, MERGE_KIND_MANUAL):
            with self.subTest(kind=kind):
                decision = decide_merge_gate(
                    merge_kind=kind,
                    project=PROJECT_A,
                    head=HEAD_A,
                    formal_pass=_valid_pass(),
                    required_checks=(),
                    not_tested=NotTestedStatus(active=False),
                )
                self.assertFalse(decision.allowed)
                self.assertEqual(decision.code, 'REQUIRED_CHECK_MISSING')


class FormalPassTests(unittest.TestCase):
    def test_missing_not_passed_or_mismatched_pass_blocks_both_merges(self):
        cases = (
            (None, 'FORMAL_PASS_MISSING'),
            ('PASS', 'FORMAL_PASS_INVALID'),
            (FormalPass(passed=False, head=HEAD_A), 'FORMAL_PASS_NOT_PASSED'),
            (FormalPass(passed=1, head=HEAD_A), 'FORMAL_PASS_NOT_PASSED'),
            (FormalPass(passed=True, head=HEAD_B), 'FORMAL_PASS_HEAD_MISMATCH'),
            (FormalPass(passed=True, head=''), 'FORMAL_PASS_HEAD_MISMATCH'),
        )
        for formal_pass, expected_code in cases:
            for kind in (MERGE_KIND_AUTOMATIC, MERGE_KIND_MANUAL):
                with self.subTest(kind=kind, expected_code=expected_code):
                    decision = decide_merge_gate(
                        merge_kind=kind,
                        project=PROJECT_A,
                        head=HEAD_A,
                        formal_pass=formal_pass,
                        required_checks=(_passed_check(),),
                        not_tested=NotTestedStatus(active=False),
                    )
                    self.assertFalse(decision.allowed)
                    self.assertEqual(decision.code, expected_code)
                    self.assertNotIn(HEAD_B, repr(decision))


class RequiredCheckEvidenceTests(unittest.TestCase):
    def test_blocking_states_refuse_both_merges_even_with_acceptance(self):
        state_codes = (
            ('failed', 'REQUIRED_CHECK_FAILED'),
            ('pending', 'REQUIRED_CHECK_PENDING'),
            ('unavailable', 'REQUIRED_CHECK_UNAVAILABLE'),
            ('stale', 'REQUIRED_CHECK_STALE'),
            ('mismatched', 'REQUIRED_CHECK_MISMATCHED'),
            ('missing', 'REQUIRED_CHECK_MISSING'),
            ('unknown', 'REQUIRED_CHECK_UNKNOWN'),
            ('unrecognized-state', 'REQUIRED_CHECK_UNKNOWN'),
            ('PASSED', 'REQUIRED_CHECK_UNKNOWN'),
        )
        for state, expected_code in state_codes:
            for kind in (MERGE_KIND_AUTOMATIC, MERGE_KIND_MANUAL):
                with self.subTest(kind=kind, state=state):
                    decision = decide_merge_gate(
                        merge_kind=kind,
                        project=PROJECT_A,
                        head=HEAD_A,
                        formal_pass=_valid_pass(),
                        required_checks=(
                            _passed_check('unit'),
                            RequiredCheckEvidence(name='e2e', state=state),
                        ),
                        not_tested=NotTestedStatus(active=False),
                        human_acceptance=_valid_acceptance(),
                    )
                    self.assertFalse(decision.allowed)
                    self.assertEqual(decision.code, expected_code)
                    self.assertNotIn(state, decision.code)
                    self.assertNotIn(state, repr(decision))

    def test_mismatched_project_head_or_mode_blocks_both_merges(self):
        bad_checks = (
            (_passed_check(project=PROJECT_B), 'REQUIRED_CHECK_MISMATCHED', PROJECT_B),
            (_passed_check(head=HEAD_B), 'REQUIRED_CHECK_MISMATCHED', HEAD_B),
            (_passed_check(expected_mode='remote', recorded_mode='local'),
             'REQUIRED_CHECK_MISMATCHED', 'local'),
            (_passed_check(expected_mode='remote', recorded_mode=None),
             'REQUIRED_CHECK_MISMATCHED', 'remote'),
            (_passed_check(expected_mode='custom', recorded_mode='custom'),
             'REQUIRED_CHECK_UNKNOWN', 'custom'),
        )
        for bad_check, expected_code, sample in bad_checks:
            for kind in (MERGE_KIND_AUTOMATIC, MERGE_KIND_MANUAL):
                with self.subTest(kind=kind, sample=sample):
                    decision = decide_merge_gate(
                        merge_kind=kind,
                        project=PROJECT_A,
                        head=HEAD_A,
                        formal_pass=_valid_pass(),
                        required_checks=(bad_check,),
                        not_tested=NotTestedStatus(active=False),
                        human_acceptance=_valid_acceptance(),
                    )
                    self.assertFalse(decision.allowed)
                    self.assertEqual(decision.code, expected_code)
                    self.assertNotIn(sample, repr(decision))

    def test_invalid_required_checks_container_or_duplicates_refused(self):
        for bad_checks, expected_code in (
            ('unit', 'REQUIRED_CHECKS_INVALID'),
            (None, 'REQUIRED_CHECKS_INVALID'),
            ((_passed_check('unit'), _passed_check('unit')), 'REQUIRED_CHECKS_INVALID'),
            (('unit',), 'REQUIRED_CHECK_UNKNOWN'),
        ):
            with self.subTest(expected_code=expected_code):
                decision = decide_merge_gate(
                    merge_kind=MERGE_KIND_MANUAL,
                    project=PROJECT_A,
                    head=HEAD_A,
                    formal_pass=_valid_pass(),
                    required_checks=bad_checks,
                    not_tested=NotTestedStatus(active=False),
                )
                self.assertFalse(decision.allowed)
                self.assertEqual(decision.code, expected_code)


class NotTestedAndAcceptanceTests(unittest.TestCase):
    def test_automatic_merge_of_not_tested_is_always_refused(self):
        decision = decide_merge_gate(
            merge_kind=MERGE_KIND_AUTOMATIC,
            project=PROJECT_A,
            head=HEAD_A,
            formal_pass=_valid_pass(),
            required_checks=(),
            not_tested=NotTestedStatus(
                active=True,
                scope='docs',
                reason='zero automated checks configured',
            ),
            human_acceptance=_valid_acceptance(),
        )
        self.assertFalse(decision.allowed)
        self.assertEqual(decision.code, 'NOT_TESTED_AUTO_MERGE_FORBIDDEN')

    def test_manual_not_tested_merge_allowed_with_bound_acceptance_and_pass(self):
        decision = decide_merge_gate(
            merge_kind=MERGE_KIND_MANUAL,
            project=PROJECT_A,
            head=HEAD_A,
            formal_pass=_valid_pass(),
            required_checks=(),
            not_tested=NotTestedStatus(
                active=True,
                scope='docs',
                reason='zero automated checks configured',
            ),
            human_acceptance=_valid_acceptance(),
        )
        self.assertEqual(
            decision,
            MergeGateDecision(allowed=True, code=MERGE_ALLOWED),
        )

    def test_manual_not_tested_requires_valid_bound_human_acceptance(self):
        cases = (
            (None, 'HUMAN_ACCEPTANCE_MISSING', None),
            ('accepted', 'HUMAN_ACCEPTANCE_INVALID', 'accepted'),
            (HumanAcceptance(accepted=False, project=PROJECT_A, head=HEAD_A),
             'HUMAN_ACCEPTANCE_NOT_ACCEPTED', None),
            (_valid_acceptance(authorized=False),
             'HUMAN_ACCEPTANCE_UNAUTHORIZED', None),
            (_valid_acceptance(project=PROJECT_B),
             'HUMAN_ACCEPTANCE_PROJECT_MISMATCH', PROJECT_B),
            (_valid_acceptance(head=HEAD_B),
             'HUMAN_ACCEPTANCE_HEAD_MISMATCH', HEAD_B),
        )
        for acceptance, expected_code, sample in cases:
            with self.subTest(expected_code=expected_code):
                decision = decide_merge_gate(
                    merge_kind=MERGE_KIND_MANUAL,
                    project=PROJECT_A,
                    head=HEAD_A,
                    formal_pass=_valid_pass(),
                    required_checks=(),
                    not_tested=NotTestedStatus(active=True),
                    human_acceptance=acceptance,
                )
                self.assertFalse(decision.allowed)
                self.assertEqual(decision.code, expected_code)
                if sample is not None:
                    self.assertNotIn(sample, repr(decision))

    def test_acceptance_never_overrides_failed_or_missing_check_on_not_tested(self):
        for state, expected_code in (
            ('failed', 'REQUIRED_CHECK_FAILED'),
            ('missing', 'REQUIRED_CHECK_MISSING'),
            ('pending', 'REQUIRED_CHECK_PENDING'),
        ):
            with self.subTest(state=state):
                decision = decide_merge_gate(
                    merge_kind=MERGE_KIND_MANUAL,
                    project=PROJECT_A,
                    head=HEAD_A,
                    formal_pass=_valid_pass(),
                    required_checks=(
                        RequiredCheckEvidence(name='unit', state=state),
                    ),
                    not_tested=NotTestedStatus(active=True),
                    human_acceptance=_valid_acceptance(),
                )
                self.assertFalse(decision.allowed)
                self.assertEqual(decision.code, expected_code)


class InputValidationAndNoLeakTests(unittest.TestCase):
    def test_invalid_merge_kind_project_head_or_not_tested_refused_without_value(self):
        permissive_kind = type('Kind', (), {
            '__eq__': lambda self, other: other == MERGE_KIND_AUTOMATIC,
        })()
        for kwargs, expected_code, sample in (
            ({'merge_kind': 'auto'}, 'MERGE_KIND_INVALID', 'auto'),
            ({'merge_kind': permissive_kind}, 'MERGE_KIND_INVALID', 'Kind'),
            ({'project': '  example/bad  '}, 'TARGET_PROJECT_INVALID', 'example/bad'),
            ({'project': ''}, 'TARGET_PROJECT_INVALID', None),
            ({'head': '  badhead'}, 'TARGET_HEAD_INVALID', 'badhead'),
            ({'not_tested': True}, 'NOT_TESTED_STATUS_INVALID', None),
        ):
            params = {
                'merge_kind': MERGE_KIND_AUTOMATIC,
                'project': PROJECT_A,
                'head': HEAD_A,
                'formal_pass': _valid_pass(),
                'required_checks': (_passed_check(),),
                'not_tested': NotTestedStatus(active=False),
            }
            params.update(kwargs)
            with self.subTest(expected_code=expected_code):
                decision = decide_merge_gate(**params)
                self.assertFalse(decision.allowed)
                self.assertEqual(decision.code, expected_code)
                self.assertEqual(decision.code, decision.code.upper())
                if sample is not None:
                    self.assertNotIn(sample, repr(decision))


if __name__ == '__main__':
    unittest.main()
