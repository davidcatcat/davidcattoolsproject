"""#2793 A13.2: remote check result -> merge gate evidence, fail closed.

Every project, commit and check name here is synthetic.
"""

import unittest
from unittest import mock

from llmtool import evidence_binding
from llmtool import local_check_gate
from llmtool import remote_check_gate
from llmtool.local_check_runner import (
    STATUS_EXITED,
    STATUS_TIMEOUT,
    LocalCheckResult,
    StreamDigest,
)
from llmtool.merge_gate_decision import (
    MERGE_ALLOWED,
    ConfiguredCheck,
    FormalPass,
    NotTestedStatus,
    RequiredCheckEvidence,
    TestOutcome as Outcome,
    decide_merge_gate,
)

PROJECT = 'project-key'
HEAD = 'a' * 40
NAME = 'remote-check'
_EMPTY_DIGEST = StreamDigest(
    sha256='0' * 64, bytes_seen=0, bytes_read=0, bytes_truncated=0)


def _result(status=STATUS_EXITED, exit_code=0, execution_mode='remote'):
    return LocalCheckResult(
        status=status, exit_code=exit_code, duration_seconds=0.1,
        stdout=_EMPTY_DIGEST, stderr=_EMPTY_DIGEST,
        execution_mode=execution_mode)


def _check(name=NAME, mode='remote', tests=(NAME,)):
    return ConfiguredCheck(name=name, mode=mode, tests=tests)


def _build(project=PROJECT, head=HEAD, check=None, result=None):
    return remote_check_gate.build_required_check_evidence(
        project, head, check or _check(),
        _result() if result is None else result)


def _decide(evidence):
    return decide_merge_gate(
        merge_kind='automatic', project=PROJECT, head=HEAD,
        formal_pass=FormalPass(passed=True, head=HEAD),
        configured_checks=(_check(),), required_checks=(evidence,),
        not_tested=NotTestedStatus(active=False))


class RemoteCheckGateTests(unittest.TestCase):
    def test_exit_code_and_time_limit_decide_the_check(self):
        cases = (
            (_result(), 'passed', MERGE_ALLOWED),
            (_result(exit_code=1), 'failed', 'REQUIRED_CHECK_FAILED'),
            (_result(status=STATUS_TIMEOUT, exit_code=None),
             'failed', 'REQUIRED_CHECK_FAILED'),
        )
        for result, state, code in cases:
            with self.subTest(status=result.status, exit_code=result.exit_code):
                evidence = _build(result=result)
                self.assertEqual(evidence, RequiredCheckEvidence(
                    name=NAME, state=state, project=PROJECT, head=HEAD,
                    recorded_mode='remote', selected_tests=(NAME,),
                    test_outcomes=(Outcome(name=NAME, outcome=state),)))
                self.assertEqual(_decide(evidence).code, code)

    def test_every_other_input_is_unknown(self):
        cases = (
            ('local result', dict(result=_result(execution_mode='local'))),
            ('github result', dict(result=_result(execution_mode='github'))),
            ('unknown status', dict(result=_result(status='PENDING'))),
            ('no exit code', dict(result=_result(exit_code=None))),
            ('bool exit code', dict(result=_result(exit_code=False))),
            ('no result object', dict(result=ValueError('synthetic'))),
            ('local check', dict(check=_check(mode='local'))),
            ('short head', dict(head='a' * 39)),
            ('uppercase head', dict(head='A' * 40)),
            ('empty project', dict(project='')),
        )
        for label, values in cases:
            with self.subTest(case=label):
                evidence = _build(**values)
                self.assertEqual(
                    evidence, RequiredCheckEvidence(name=NAME, state='unknown'))
                self.assertEqual(_decide(evidence).code,
                                 'REQUIRED_CHECK_UNKNOWN')

    def test_evidence_of_another_project_or_head_is_refused(self):
        for values in (dict(project='other-project'), dict(head='b' * 40)):
            with self.subTest(values=values):
                self.assertEqual(_decide(_build(**values)).code,
                                 'REQUIRED_CHECK_MISMATCHED')

    def test_selection_must_be_exactly_the_check_name(self):
        for tests in ((), ('other-check',), (NAME, 'other-check'), NAME, None):
            with self.subTest(tests=tests):
                self.assertEqual(
                    _build(check=_check(tests=tests)),
                    RequiredCheckEvidence(name=NAME, state='mismatched'))

    def test_evidence_is_bound_with_the_mode_remote_before_it_is_returned(self):
        with mock.patch.object(
                remote_check_gate, 'evidence_binding_status',
                wraps=evidence_binding.evidence_binding_status) as binding:
            self.assertEqual(_build().state, 'passed')
        binding.assert_called_once_with(
            {'project': PROJECT, 'commit': HEAD, 'mode': 'remote',
             'results': {NAME: 'PASS'}},
            expected={'project': PROJECT, 'commit': HEAD, 'mode': 'remote',
                      'selection': (NAME,)})
        with mock.patch.object(remote_check_gate, 'evidence_binding_status',
                               return_value=(False, 'EVIDENCE_UNVERIFIED')):
            self.assertEqual(
                _build(), RequiredCheckEvidence(name=NAME, state='unknown'))

    def test_local_gate_still_refuses_a_remote_result(self):
        evidence = local_check_gate.build_required_check_evidence(
            PROJECT, HEAD, _check(mode='local'), _result())
        self.assertEqual(
            evidence, RequiredCheckEvidence(name=NAME, state='unknown'))


if __name__ == '__main__':
    unittest.main()
