"""#2793 A13.2: unit tests for pure merge-gate decision (synthetic values only)."""
import unittest

from llmtool.merge_gate_decision import (
    MERGE_ALLOWED,
    MERGE_KIND_AUTOMATIC,
    MERGE_KIND_MANUAL,
    ConfiguredCheck,
    FormalPass,
    HumanAcceptance,
    MergeGateDecision,
    NotTestedStatus,
    RequiredCheckEvidence,
    TestOutcome,
    decide_merge_gate,
    is_full_commit_head,
)

PROJECT_A = 'example/project-alpha'
PROJECT_B = 'example/project-beta'
HEAD_A = '1111111111111111111111111111111111111111'
HEAD_B = '2222222222222222222222222222222222222222'


def _valid_pass(head=HEAD_A):
    return FormalPass(passed=True, head=head)


def _configured_check(
    name='unit',
    mode='remote',
    tests=('test_one',),
):
    return ConfiguredCheck(name=name, mode=mode, tests=tests)


def _passed_check(
    name='unit',
    project=PROJECT_A,
    head=HEAD_A,
    recorded_mode='remote',
    selected_tests=('test_one',),
    test_outcomes=(TestOutcome(name='test_one', outcome='passed'),),
):
    return RequiredCheckEvidence(
        name=name,
        state='passed',
        project=project,
        head=head,
        recorded_mode=recorded_mode,
        selected_tests=selected_tests,
        test_outcomes=test_outcomes,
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
        configured = (
            _configured_check('unit', mode='remote', tests=('test_one', 'test_two')),
            _configured_check('lint', mode='github', tests=('test_lint',)),
        )
        checks = (
            _passed_check(
                'unit',
                recorded_mode='remote',
                selected_tests=('test_one', 'test_two'),
                test_outcomes=(
                    TestOutcome(name='test_one', outcome='passed'),
                    TestOutcome(name='test_two', outcome='passed'),
                ),
            ),
            _passed_check(
                'lint',
                recorded_mode='github',
                selected_tests=('test_lint',),
                test_outcomes=(TestOutcome(name='test_lint', outcome='passed'),),
            ),
        )
        for kind in (MERGE_KIND_AUTOMATIC, MERGE_KIND_MANUAL):
            with self.subTest(kind=kind):
                decision = decide_merge_gate(
                    merge_kind=kind,
                    project=PROJECT_A,
                    head=HEAD_A,
                    formal_pass=_valid_pass(),
                    configured_checks=configured,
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
                    configured_checks=(),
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
                        configured_checks=(_configured_check('unit'),),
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
                        configured_checks=(_configured_check('unit'), _configured_check('e2e')),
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
            (_passed_check(recorded_mode='local'), 'REQUIRED_CHECK_MISMATCHED', 'local'),
            (_passed_check(recorded_mode='github'), 'REQUIRED_CHECK_MISMATCHED', 'github'),
            (_passed_check(recorded_mode='custom'), 'REQUIRED_CHECK_UNKNOWN', 'custom'),
        )
        for bad_check, expected_code, sample in bad_checks:
            for kind in (MERGE_KIND_AUTOMATIC, MERGE_KIND_MANUAL):
                with self.subTest(kind=kind, sample=sample):
                    decision = decide_merge_gate(
                        merge_kind=kind,
                        project=PROJECT_A,
                        head=HEAD_A,
                        formal_pass=_valid_pass(),
                        configured_checks=(_configured_check('unit', mode='remote'),),
                        required_checks=(bad_check,),
                        not_tested=NotTestedStatus(active=False),
                        human_acceptance=_valid_acceptance(),
                    )
                    self.assertFalse(decision.allowed)
                    self.assertEqual(decision.code, expected_code)
                    self.assertNotIn(sample, repr(decision))

    def test_missing_evidence_bindings_block_both_merges(self):
        unbound_checks = (
            (RequiredCheckEvidence(name='unit', state='passed'), 'REQUIRED_CHECK_MISSING'),
            (_passed_check(project=None), 'REQUIRED_CHECK_MISSING'),
            (_passed_check(head=None), 'REQUIRED_CHECK_MISSING'),
            (_passed_check(recorded_mode=None), 'REQUIRED_CHECK_MISSING'),
            (_passed_check(selected_tests=None), 'REQUIRED_CHECK_MISSING'),
            (_passed_check(selected_tests=()), 'REQUIRED_CHECK_MISSING'),
            (_passed_check(test_outcomes=None), 'REQUIRED_CHECK_MISSING'),
            (_passed_check(test_outcomes=()), 'REQUIRED_CHECK_MISSING'),
        )
        for bad_check, expected_code in unbound_checks:
            for kind in (MERGE_KIND_AUTOMATIC, MERGE_KIND_MANUAL):
                with self.subTest(kind=kind, bad_check=bad_check):
                    decision = decide_merge_gate(
                        merge_kind=kind,
                        project=PROJECT_A,
                        head=HEAD_A,
                        formal_pass=_valid_pass(),
                        configured_checks=(_configured_check('unit'),),
                        required_checks=(bad_check,),
                        not_tested=NotTestedStatus(active=False),
                        human_acceptance=_valid_acceptance(),
                    )
                    self.assertFalse(decision.allowed)
                    self.assertEqual(decision.code, expected_code)

    def test_test_selection_and_outcome_mismatches_or_failures_block_both_merges(self):
        cases = (
            (
                _passed_check(
                    selected_tests=('test_one', 'test_two'),
                    test_outcomes=(TestOutcome(name='test_one', outcome='passed'),),
                ),
                'REQUIRED_CHECK_MISMATCHED',
                'test_two',
            ),
            (
                _passed_check(
                    selected_tests=('test_one',),
                    test_outcomes=(
                        TestOutcome(name='test_one', outcome='passed'),
                        TestOutcome(name='test_extra', outcome='passed'),
                    ),
                ),
                'REQUIRED_CHECK_MISMATCHED',
                'test_extra',
            ),
            (
                _passed_check(
                    selected_tests=('test_dup', 'test_dup'),
                    test_outcomes=(TestOutcome(name='test_dup', outcome='passed'),),
                ),
                'REQUIRED_CHECK_MISMATCHED',
                'test_dup',
            ),
            (
                _passed_check(
                    selected_tests=('test_one',),
                    test_outcomes=(
                        TestOutcome(name='test_one', outcome='passed'),
                        TestOutcome(name='test_one', outcome='passed'),
                    ),
                ),
                'REQUIRED_CHECK_MISMATCHED',
                'test_one',
            ),
            (
                _passed_check(
                    selected_tests=('test_one',),
                    test_outcomes=(TestOutcome(name='test_one', outcome='failed'),),
                ),
                'REQUIRED_CHECK_FAILED',
                'failed',
            ),
            (
                _passed_check(
                    selected_tests=('test_one',),
                    test_outcomes=(TestOutcome(name='test_one', outcome='skipped'),),
                ),
                'REQUIRED_CHECK_FAILED',
                'skipped',
            ),
            (
                _passed_check(
                    selected_tests=('test_one',),
                    test_outcomes=(TestOutcome(name='test_one', outcome='bogus_result'),),
                ),
                'REQUIRED_CHECK_UNKNOWN',
                'bogus_result',
            ),
        )
        for bad_check, expected_code, sample in cases:
            for kind in (MERGE_KIND_AUTOMATIC, MERGE_KIND_MANUAL):
                with self.subTest(kind=kind, expected_code=expected_code, sample=sample):
                    decision = decide_merge_gate(
                        merge_kind=kind,
                        project=PROJECT_A,
                        head=HEAD_A,
                        formal_pass=_valid_pass(),
                        configured_checks=(_configured_check('unit'),),
                        required_checks=(bad_check,),
                        not_tested=NotTestedStatus(active=False),
                        human_acceptance=_valid_acceptance(),
                    )
                    self.assertFalse(decision.allowed)
                    self.assertEqual(decision.code, expected_code)
                    self.assertNotIn(sample, repr(decision))

    def test_configured_mode_and_test_selection_mismatch_blocks_both_merges(self):
        configured = (
            _configured_check(
                name='unit',
                mode='github',
                tests=('test_one', 'test_two'),
            ),
        )
        cases = (
            (
                _passed_check(
                    name='unit',
                    recorded_mode='remote',
                    selected_tests=('test_one',),
                    test_outcomes=(TestOutcome(name='test_one', outcome='passed'),),
                ),
                'REQUIRED_CHECK_MISMATCHED',
                'remote',
            ),
            (
                _passed_check(
                    name='unit',
                    recorded_mode='github',
                    selected_tests=('test_one',),
                    test_outcomes=(TestOutcome(name='test_one', outcome='passed'),),
                ),
                'REQUIRED_CHECK_MISMATCHED',
                'test_two',
            ),
            (
                _passed_check(
                    name='unit',
                    recorded_mode='github',
                    selected_tests=('test_one', 'test_two', 'test_three'),
                    test_outcomes=(
                        TestOutcome(name='test_one', outcome='passed'),
                        TestOutcome(name='test_two', outcome='passed'),
                        TestOutcome(name='test_three', outcome='passed'),
                    ),
                ),
                'REQUIRED_CHECK_MISMATCHED',
                'test_three',
            ),
            (
                _passed_check(
                    name='unit',
                    recorded_mode='github',
                    selected_tests=('test_one', 'test_other'),
                    test_outcomes=(
                        TestOutcome(name='test_one', outcome='passed'),
                        TestOutcome(name='test_other', outcome='passed'),
                    ),
                ),
                'REQUIRED_CHECK_MISMATCHED',
                'test_other',
            ),
        )
        for bad_check, expected_code, sample in cases:
            for kind in (MERGE_KIND_AUTOMATIC, MERGE_KIND_MANUAL):
                with self.subTest(kind=kind, sample=sample):
                    decision = decide_merge_gate(
                        merge_kind=kind,
                        project=PROJECT_A,
                        head=HEAD_A,
                        formal_pass=_valid_pass(),
                        configured_checks=configured,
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
                    configured_checks=(_configured_check('unit'),),
                    required_checks=bad_checks,
                    not_tested=NotTestedStatus(active=False),
                )
                self.assertFalse(decision.allowed)
                self.assertEqual(decision.code, expected_code)

    def test_omitted_configured_check_blocks_both_merges_even_with_acceptance(self):
        for kind in (MERGE_KIND_AUTOMATIC, MERGE_KIND_MANUAL):
            with self.subTest(kind=kind):
                decision = decide_merge_gate(
                    merge_kind=kind,
                    project=PROJECT_A,
                    head=HEAD_A,
                    formal_pass=_valid_pass(),
                    configured_checks=(_configured_check('unit'), _configured_check('lint')),
                    required_checks=(_passed_check('unit'),),
                    not_tested=NotTestedStatus(active=False),
                    human_acceptance=_valid_acceptance(),
                )
                self.assertFalse(decision.allowed)
                self.assertEqual(decision.code, 'REQUIRED_CHECK_MISSING')
                self.assertNotIn('lint', repr(decision))

    def test_unconfigured_extra_check_blocks_both_merges(self):
        cases = (
            ((_configured_check('unit'),), (_passed_check('unit'), _passed_check('extra')), 'extra'),
            ((), (_passed_check('extra'),), 'extra'),
        )
        for configured, supplied, sample in cases:
            for kind in (MERGE_KIND_AUTOMATIC, MERGE_KIND_MANUAL):
                with self.subTest(kind=kind, configured=configured):
                    decision = decide_merge_gate(
                        merge_kind=kind,
                        project=PROJECT_A,
                        head=HEAD_A,
                        formal_pass=_valid_pass(),
                        configured_checks=configured,
                        required_checks=supplied,
                        not_tested=NotTestedStatus(active=False),
                        human_acceptance=_valid_acceptance(),
                    )
                    self.assertFalse(decision.allowed)
                    self.assertEqual(decision.code, 'REQUIRED_CHECK_MISMATCHED')
                    self.assertNotIn(sample, repr(decision))


class NotTestedAndAcceptanceTests(unittest.TestCase):
    def test_automatic_merge_of_not_tested_is_always_refused(self):
        decision = decide_merge_gate(
            merge_kind=MERGE_KIND_AUTOMATIC,
            project=PROJECT_A,
            head=HEAD_A,
            formal_pass=_valid_pass(),
            configured_checks=(),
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
            configured_checks=(),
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

    def test_manual_not_tested_refuses_omitted_authorization(self):
        decision = decide_merge_gate(
            merge_kind=MERGE_KIND_MANUAL,
            project=PROJECT_A,
            head=HEAD_A,
            formal_pass=_valid_pass(),
            configured_checks=(),
            required_checks=(),
            not_tested=NotTestedStatus(
                active=True,
                scope='docs',
                reason='zero automated checks configured',
            ),
            human_acceptance=HumanAcceptance(
                accepted=True,
                project=PROJECT_A,
                head=HEAD_A,
            ),
        )
        self.assertFalse(decision.allowed)
        self.assertEqual(decision.code, 'HUMAN_ACCEPTANCE_UNAUTHORIZED')

    def test_manual_not_tested_requires_valid_bound_human_acceptance(self):
        cases = (
            (None, 'HUMAN_ACCEPTANCE_MISSING', None),
            ('accepted', 'HUMAN_ACCEPTANCE_INVALID', 'accepted'),
            (HumanAcceptance(accepted=False, project=PROJECT_A, head=HEAD_A),
             'HUMAN_ACCEPTANCE_NOT_ACCEPTED', None),
            (HumanAcceptance(accepted=True, project=PROJECT_A, head=HEAD_A),
             'HUMAN_ACCEPTANCE_UNAUTHORIZED', None),
            (_valid_acceptance(authorized=False),
             'HUMAN_ACCEPTANCE_UNAUTHORIZED', None),
            (_valid_acceptance(authorized=None),
             'HUMAN_ACCEPTANCE_UNAUTHORIZED', None),
            (_valid_acceptance(authorized=1),
             'HUMAN_ACCEPTANCE_UNAUTHORIZED', None),
            (_valid_acceptance(authorized='true'),
             'HUMAN_ACCEPTANCE_UNAUTHORIZED', 'true'),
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
                    configured_checks=(),
                    required_checks=(),
                    not_tested=NotTestedStatus(
                        active=True,
                        scope='docs',
                        reason='zero automated checks configured',
                    ),
                    human_acceptance=acceptance,
                )
                self.assertFalse(decision.allowed)
                self.assertEqual(decision.code, expected_code)
                if sample is not None:
                    self.assertNotIn(sample, repr(decision))

    def test_manual_not_tested_requires_scope_reason_and_zero_checks(self):
        cases = (
            (
                (),
                NotTestedStatus(active=True, scope=None, reason='zero checks'),
                'NOT_TESTED_SCOPE_MISSING',
                None,
            ),
            (
                (),
                NotTestedStatus(active=True, scope='  docs  ', reason='zero checks'),
                'NOT_TESTED_SCOPE_MISSING',
                'docs',
            ),
            (
                (),
                NotTestedStatus(active=True, scope='docs', reason=None),
                'NOT_TESTED_REASON_MISSING',
                None,
            ),
            (
                (),
                NotTestedStatus(active=True, scope='docs', reason=''),
                'NOT_TESTED_REASON_MISSING',
                None,
            ),
            (
                (_passed_check(),),
                NotTestedStatus(active=True, scope='docs', reason='zero checks'),
                'NOT_TESTED_WITH_REQUIRED_CHECKS',
                None,
            ),
        )
        for checks, not_tested, expected_code, sample in cases:
            configured = (_configured_check('unit'),) if checks else ()
            with self.subTest(expected_code=expected_code, sample=sample):
                decision = decide_merge_gate(
                    merge_kind=MERGE_KIND_MANUAL,
                    project=PROJECT_A,
                    head=HEAD_A,
                    formal_pass=_valid_pass(),
                    configured_checks=configured,
                    required_checks=checks,
                    not_tested=not_tested,
                    human_acceptance=_valid_acceptance(),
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
                    configured_checks=(_configured_check('unit'),),
                    required_checks=(
                        RequiredCheckEvidence(name='unit', state=state),
                    ),
                    not_tested=NotTestedStatus(active=True),
                    human_acceptance=_valid_acceptance(),
                )
                self.assertFalse(decision.allowed)
                self.assertEqual(decision.code, expected_code)

    def test_manual_not_tested_refused_when_configured_check_is_omitted(self):
        decision = decide_merge_gate(
            merge_kind=MERGE_KIND_MANUAL,
            project=PROJECT_A,
            head=HEAD_A,
            formal_pass=_valid_pass(),
            configured_checks=(_configured_check('unit'),),
            required_checks=(),
            not_tested=NotTestedStatus(
                active=True,
                scope='docs',
                reason='zero automated checks configured',
            ),
            human_acceptance=_valid_acceptance(),
        )
        self.assertFalse(decision.allowed)
        self.assertEqual(decision.code, 'REQUIRED_CHECK_MISSING')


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
            ({'configured_checks': None}, 'CONFIGURED_CHECKS_INVALID', None),
            ({'configured_checks': 'unit'}, 'CONFIGURED_CHECKS_INVALID', 'unit'),
            ({'configured_checks': {'unit'}}, 'CONFIGURED_CHECKS_INVALID', 'unit'),
            ({'configured_checks': ('unit',)}, 'CONFIGURED_CHECKS_INVALID', 'unit'),
            ({'configured_checks': (_configured_check('  unit  '),)},
             'CONFIGURED_CHECKS_INVALID', 'unit'),
            ({'configured_checks': (_configured_check('unit'), _configured_check('unit'))},
             'CONFIGURED_CHECKS_INVALID', 'unit'),
            ({'configured_checks': (_configured_check('unit', mode='custom'),)},
             'CONFIGURED_CHECKS_INVALID', 'custom'),
            ({'configured_checks': (_configured_check('unit', mode=None),)},
             'CONFIGURED_CHECKS_INVALID', None),
            ({'configured_checks': (_configured_check('unit', tests=()),)},
             'CONFIGURED_CHECKS_INVALID', None),
            ({'configured_checks': (_configured_check('unit', tests='test_one'),)},
             'CONFIGURED_CHECKS_INVALID', 'test_one'),
            ({'configured_checks': (_configured_check('unit', tests=('  test_one  ',)),)},
             'CONFIGURED_CHECKS_INVALID', 'test_one'),
            ({'configured_checks': (_configured_check('unit', tests=('test_dup', 'test_dup')),)},
             'CONFIGURED_CHECKS_INVALID', 'test_dup'),
        ):
            params = {
                'merge_kind': MERGE_KIND_AUTOMATIC,
                'project': PROJECT_A,
                'head': HEAD_A,
                'formal_pass': _valid_pass(),
                'configured_checks': (_configured_check('unit'),),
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

    def test_invalid_target_head_rejected_even_when_all_evidence_matches(self):
        invalid_heads = (
            ('x', 'x'),
            ('1111111', '1111111'),
            ('a' * 39, 'a' * 39),
            ('a' * 41, 'a' * 41),
            ('a' * 12, 'a' * 12),
            ('A' * 40, 'A' * 40),
            ('g' * 40, 'g' * 40),
            (HEAD_A + '\n', HEAD_A),
            (' ' + HEAD_A, HEAD_A),
            (HEAD_A + ' ', HEAD_A),
            ('', None),
            (None, None),
            (12345, '12345'),
        )
        for bad_head, sample in invalid_heads:
            for kind in (MERGE_KIND_AUTOMATIC, MERGE_KIND_MANUAL):
                with self.subTest(kind=kind, bad_head=bad_head):
                    decision = decide_merge_gate(
                        merge_kind=kind,
                        project=PROJECT_A,
                        head=bad_head,
                        formal_pass=_valid_pass(head=bad_head),
                        configured_checks=(_configured_check('unit'),),
                        required_checks=(_passed_check(head=bad_head),),
                        not_tested=NotTestedStatus(active=False),
                    )
                    self.assertFalse(decision.allowed)
                    self.assertEqual(decision.code, 'TARGET_HEAD_INVALID')
                    if sample is not None:
                        self.assertNotIn(sample, repr(decision))

            with self.subTest(kind='manual_not_tested', bad_head=bad_head):
                decision = decide_merge_gate(
                    merge_kind=MERGE_KIND_MANUAL,
                    project=PROJECT_A,
                    head=bad_head,
                    formal_pass=_valid_pass(head=bad_head),
                    configured_checks=(),
                    required_checks=(),
                    not_tested=NotTestedStatus(
                        active=True,
                        scope='docs',
                        reason='zero automated checks configured',
                    ),
                    human_acceptance=_valid_acceptance(head=bad_head),
                )
                self.assertFalse(decision.allowed)
                self.assertEqual(decision.code, 'TARGET_HEAD_INVALID')
                if sample is not None:
                    self.assertNotIn(sample, repr(decision))


class FullCommitHeadCheckTests(unittest.TestCase):
    def test_public_check_accepts_only_a_full_lowercase_hex_commit(self):
        self.assertTrue(is_full_commit_head(HEAD_A))
        refused = (
            'A' * 40,
            'a' * 39,
            'a' * 41,
            'a' * 12,
            HEAD_A + '\n',
            None,
            12345,
        )
        for value in refused:
            with self.subTest(value=value):
                self.assertFalse(is_full_commit_head(value))


if __name__ == '__main__':
    unittest.main()
