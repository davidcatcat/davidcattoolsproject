"""#2793 A13.2: local check result -> merge gate evidence, fail closed."""

import unittest
from unittest import mock

from llmtool import evidence_binding
from llmtool import local_check_gate
from llmtool.local_check_runner import (
    LOCAL_CHECK_ARGV_INVALID,
    LOCAL_EXECUTION_MODE,
    STATUS_EXITED,
    STATUS_TIMEOUT,
    LocalCheckError,
    LocalCheckResult,
    StreamDigest,
)
from llmtool.merge_gate_decision import (
    MERGE_ALLOWED,
    ConfiguredCheck,
    FormalPass,
    NotTestedStatus,
    RequiredCheckEvidence,
    decide_merge_gate,
)

PROJECT = 'project-key'
HEAD = 'a' * 40
CHECK_NAME = 'local-check'
_DEFAULT = object()
_EMPTY_DIGEST = StreamDigest(
    sha256='0' * 64,
    bytes_seen=0,
    bytes_read=0,
    bytes_truncated=0,
)


def synthetic_result(
    status=STATUS_EXITED,
    exit_code=0,
    execution_mode=LOCAL_EXECUTION_MODE,
):
    return LocalCheckResult(
        status=status,
        exit_code=exit_code,
        duration_seconds=0.1,
        stdout=_EMPTY_DIGEST,
        stderr=_EMPTY_DIGEST,
        execution_mode=execution_mode,
    )


def configured(name=CHECK_NAME, mode=LOCAL_EXECUTION_MODE, tests=(CHECK_NAME,)):
    return ConfiguredCheck(name=name, mode=mode, tests=tests)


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


class LocalCheckGateTests(unittest.TestCase):
    def test_every_check_result_feeds_the_merge_gate(self):
        table = (
            (synthetic_result(STATUS_EXITED, 0),
             'passed', MERGE_ALLOWED, True),
            (synthetic_result(STATUS_EXITED, 1),
             'failed', 'REQUIRED_CHECK_FAILED', False),
            (synthetic_result(STATUS_EXITED, 7),
             'failed', 'REQUIRED_CHECK_FAILED', False),
            (synthetic_result(STATUS_TIMEOUT, None),
             'failed', 'REQUIRED_CHECK_FAILED', False),
            (synthetic_result(STATUS_TIMEOUT, 0),
             'failed', 'REQUIRED_CHECK_FAILED', False),
        )
        for result, state, code, allowed in table:
            with self.subTest(status=result.status, exit_code=result.exit_code):
                evidence = local_check_gate.build_required_check_evidence(
                    PROJECT, HEAD, configured(), result
                )
                self.assertIs(type(evidence), RequiredCheckEvidence)
                self.assertEqual(evidence.name, CHECK_NAME)
                self.assertEqual(evidence.state, state)
                self.assertEqual(evidence.project, PROJECT)
                self.assertEqual(evidence.head, HEAD)
                self.assertEqual(evidence.recorded_mode, LOCAL_EXECUTION_MODE)
                self.assertEqual(evidence.selected_tests, (CHECK_NAME,))
                self.assertEqual(
                    [(outcome.name, outcome.outcome)
                     for outcome in evidence.test_outcomes],
                    [(CHECK_NAME, state)],
                )

                decision = decide(evidence)
                self.assertEqual(decision.allowed, allowed)
                self.assertEqual(decision.code, code)

    def test_passed_path_checks_evidence_binding_before_returning(self):
        with mock.patch.object(
            local_check_gate,
            'evidence_binding_status',
            wraps=evidence_binding.evidence_binding_status,
        ) as binding_spy:
            evidence = local_check_gate.build_required_check_evidence(
                PROJECT, HEAD, configured(), synthetic_result(STATUS_EXITED, 0)
            )
        self.assertEqual(evidence.state, 'passed')
        self.assertEqual(binding_spy.call_count, 1)
        binding_spy.assert_called_once_with(
            {
                'project': PROJECT,
                'commit': HEAD,
                'mode': LOCAL_EXECUTION_MODE,
                'results': {CHECK_NAME: 'PASS'},
            },
            expected={
                'project': PROJECT,
                'commit': HEAD,
                'mode': LOCAL_EXECUTION_MODE,
                'selection': (CHECK_NAME,),
            },
        )

    def test_timeout_records_non_pass_binding_outcome(self):
        with mock.patch.object(
            local_check_gate,
            'evidence_binding_status',
            wraps=evidence_binding.evidence_binding_status,
        ) as binding_spy:
            evidence = local_check_gate.build_required_check_evidence(
                PROJECT, HEAD, configured(), synthetic_result(STATUS_TIMEOUT, None)
            )
        self.assertEqual(evidence.state, 'failed')
        self.assertEqual(binding_spy.call_count, 1)
        recorded_evidence = binding_spy.call_args.args[0]
        self.assertNotEqual(recorded_evidence['results'][CHECK_NAME], 'PASS')

    def test_only_pass_at_the_exact_head_with_formal_pass_is_allowed(self):
        evidence = local_check_gate.build_required_check_evidence(
            PROJECT, HEAD, configured(), synthetic_result(STATUS_EXITED, 0)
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
        other_evidence = local_check_gate.build_required_check_evidence(
            PROJECT, other_head, configured(), synthetic_result(STATUS_EXITED, 0)
        )
        mismatch = decide(other_evidence)
        self.assertFalse(mismatch.allowed)
        self.assertEqual(mismatch.code, 'REQUIRED_CHECK_MISMATCHED')

    def test_refusals_map_to_the_gate_fail_closed_state(self):
        cases = (
            ('non-local mode', PROJECT, HEAD,
             configured(mode='github'), synthetic_result()),
            ('short head', PROJECT, 'a' * 39,
             configured(), synthetic_result()),
            ('uppercase head', PROJECT, 'A' * 40,
             configured(), synthetic_result()),
            ('non-hex head', PROJECT, 'g' * 40,
             configured(), synthetic_result()),
            ('invalid name empty', PROJECT, HEAD,
             configured(name='', tests=('',)), synthetic_result()),
            ('invalid name whitespace', PROJECT, HEAD,
             configured(name=' ' + CHECK_NAME, tests=(' ' + CHECK_NAME,)),
             synthetic_result()),
            ('non-configured-check', PROJECT, HEAD,
             {'name': CHECK_NAME}, synthetic_result()),
            ('result refusal error', PROJECT, HEAD, configured(),
             LocalCheckError(LOCAL_CHECK_ARGV_INVALID)),
            ('unexpected result object', PROJECT, HEAD, configured(),
             ValueError('synthetic caller value')),
            ('result non-local execution_mode', PROJECT, HEAD, configured(),
             synthetic_result(execution_mode='github')),
            ('unknown status', PROJECT, HEAD, configured(),
             synthetic_result(status='PENDING', exit_code=None)),
            ('exited with None exit_code', PROJECT, HEAD, configured(),
             synthetic_result(status=STATUS_EXITED, exit_code=None)),
            ('exited with bool exit_code', PROJECT, HEAD, configured(),
             synthetic_result(status=STATUS_EXITED, exit_code=True)),
        )
        for label, project, head, check, result in cases:
            with self.subTest(label=label):
                evidence = local_check_gate.build_required_check_evidence(
                    project, head, check, result
                )
                self.assertEqual(evidence.state, 'unknown')
                self.assertNotEqual(evidence.state, 'passed')
                self.assertIsNone(evidence.project)
                self.assertIsNone(evidence.head)
                self.assertIsNone(evidence.recorded_mode)
                self.assertIsNone(evidence.selected_tests)
                self.assertIsNone(evidence.test_outcomes)

                if type(check) is ConfiguredCheck and check.name == CHECK_NAME:
                    decision = decide(evidence)
                    self.assertFalse(decision.allowed)
                    self.assertEqual(decision.code, 'REQUIRED_CHECK_UNKNOWN')

    def test_selection_must_be_exactly_the_check_name(self):
        for tests in (
            (),
            ('other-check',),
            (CHECK_NAME, 'other-check'),
            CHECK_NAME,
            None,
        ):
            with self.subTest(tests=tests):
                check = configured(tests=tests)
                evidence = local_check_gate.build_required_check_evidence(
                    PROJECT, HEAD, check, synthetic_result(STATUS_EXITED, 0)
                )
                self.assertEqual(evidence.state, 'mismatched')
                self.assertIsNone(evidence.selected_tests)
                self.assertIsNone(evidence.test_outcomes)

                if isinstance(tests, tuple) and tests:
                    decision = decide(evidence, check=check)
                    self.assertFalse(decision.allowed)
                    self.assertEqual(decision.code, 'REQUIRED_CHECK_MISMATCHED')

    def test_evidence_binding_refusal_maps_to_fail_closed(self):
        evidence = local_check_gate.build_required_check_evidence(
            '', HEAD, configured(), synthetic_result(STATUS_EXITED, 0)
        )
        self.assertEqual(evidence.state, 'unknown')
        self.assertNotEqual(evidence.state, 'passed')

        with mock.patch.object(
            local_check_gate,
            'evidence_binding_status',
            return_value=(False, 'EVIDENCE_UNVERIFIED'),
        ):
            refused = local_check_gate.build_required_check_evidence(
                PROJECT, HEAD, configured(), synthetic_result(STATUS_EXITED, 0)
            )
        self.assertEqual(refused.state, 'unknown')
        self.assertNotEqual(refused.state, 'passed')

    def test_function_performs_no_file_or_process_io(self):
        with mock.patch('builtins.open', side_effect=AssertionError('file I/O')):
            with mock.patch('subprocess.Popen', side_effect=AssertionError('process I/O')):
                evidence = local_check_gate.build_required_check_evidence(
                    PROJECT, HEAD, configured(), synthetic_result(STATUS_EXITED, 0)
                )
        self.assertEqual(evidence.state, 'passed')


if __name__ == '__main__':
    unittest.main()
