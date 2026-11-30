"""#2793 A13.2: GitHub check results must pass the evidence binding contract.

The GitHub check result reader output is turned into the evidence binding shape
and the existing status function decides. These tests are table-driven across
every reader result value and cover project, head and mode mismatches plus a
multi-test selection. They perform no file, Git, ``gh`` or network access.
"""

import unittest
from unittest import mock

from llmtool import evidence_binding
from llmtool import github_evidence_binding
from llmtool.github_check_result import (
    CHECK_RESULT_FAIL,
    CHECK_RESULT_NOT_RUN,
    CHECK_RESULT_PASS,
    CHECK_RESULT_PENDING,
    CheckResult,
)

PROJECT = 'example-org/example-repo'
OTHER_PROJECT = 'example-org/other-repo'
HEAD = 'a' * 40
OTHER_HEAD = 'b' * 40
ONE_TEST = ['tests/test_one.py']
TWO_TESTS = ['tests/test_one.py', 'tests/test_two.py']


def _check(**changes):
    value = {'name': 'ci/example', 'mode': 'github', 'selection': list(ONE_TEST)}
    value.update(changes)
    return value


class GithubEvidenceBindingStatusTest(unittest.TestCase):
    def _status(self, result, check=None, *, project=PROJECT, head=HEAD):
        if check is None:
            check = _check()
        return github_evidence_binding.github_evidence_binding_status(
            project, head, check, result)

    def test_each_check_result_value_maps_to_the_binding_status(self):
        cases = (
            ('pass', CHECK_RESULT_PASS, 1, (True, None)),
            ('fail', CHECK_RESULT_FAIL, 1, (True, None)),
            ('pending', CHECK_RESULT_PENDING, 1,
             (False, evidence_binding.EVIDENCE_MISSING)),
            ('not_run', CHECK_RESULT_NOT_RUN, None,
             (False, evidence_binding.EVIDENCE_MISSING)),
        )
        for label, status, run_id, expected in cases:
            with self.subTest(label):
                self.assertEqual(
                    self._status(CheckResult(status, run_id)), expected)

    def test_single_test_outcome_mapping(self):
        cases = (
            ('pass', CHECK_RESULT_PASS, {ONE_TEST[0]: 'PASS'}),
            ('fail', CHECK_RESULT_FAIL, {ONE_TEST[0]: 'FAIL'}),
            ('pending', CHECK_RESULT_PENDING, None),
            ('not_run', CHECK_RESULT_NOT_RUN, None),
        )
        for label, status, expected_results in cases:
            with self.subTest(label):
                with mock.patch.object(
                        evidence_binding, 'evidence_binding_status',
                        return_value=(True, None)) as status_fn:
                    self._status(CheckResult(status, 1))
                evidence = status_fn.call_args[0][0]
                self.assertEqual(evidence.get('results'), expected_results)

    def test_pending_and_not_run_never_yield_pass(self):
        for status, run_id in ((CHECK_RESULT_PENDING, 1),
                               (CHECK_RESULT_NOT_RUN, None)):
            with self.subTest(status):
                accepted, code = self._status(CheckResult(status, run_id))
                self.assertFalse(accepted)
                self.assertIsNotNone(code)
                self.assertNotEqual(code, 'PASS')

    def test_project_mismatch_is_refused(self):
        self.assertEqual(
            self._status(CheckResult(CHECK_RESULT_PASS, 1),
                         _check(project=OTHER_PROJECT)),
            (False, evidence_binding.EVIDENCE_PROJECT_MISMATCH))

    def test_head_mismatch_is_refused(self):
        self.assertEqual(
            self._status(CheckResult(CHECK_RESULT_PASS, 1),
                         _check(head=OTHER_HEAD)),
            (False, evidence_binding.EVIDENCE_COMMIT_MISMATCH))

    def test_mode_mismatch_is_refused(self):
        self.assertEqual(
            self._status(CheckResult(CHECK_RESULT_PASS, 1),
                         _check(mode='local')),
            (False, evidence_binding.EVIDENCE_MODE_MISMATCH))

    def test_multi_test_selection_never_invents_per_test_outcomes(self):
        for status, run_id in ((CHECK_RESULT_PASS, 1),
                               (CHECK_RESULT_FAIL, 1),
                               (CHECK_RESULT_PENDING, 1),
                               (CHECK_RESULT_NOT_RUN, None)):
            with self.subTest(status):
                self.assertEqual(
                    self._status(CheckResult(status, run_id),
                                 _check(selection=list(TWO_TESTS))),
                    (False, evidence_binding.EVIDENCE_SELECTION_MISMATCH))

    def test_status_function_result_is_returned_unchanged(self):
        sentinel = (False, 'SENTINEL')
        with mock.patch.object(
                evidence_binding, 'evidence_binding_status',
                return_value=sentinel) as status:
            actual = self._status(CheckResult(CHECK_RESULT_PASS, 1))
        self.assertIs(actual, sentinel)
        self.assertTrue(status.called)


if __name__ == '__main__':
    unittest.main()
