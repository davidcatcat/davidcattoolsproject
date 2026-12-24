"""#2793: a review of a project with GitHub checks beside others needs them passed."""

from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from llmtool import (
    ai_github_exec,
    formal_review_setting,
    project_check_store as checks,
    project_merge_decision,
    project_publish,
    review_dispatch,
    task_advance,
    task_completion,
)
from llmtool.project_checks import validate_project_checks

import test_project_github_only_review_2793 as base

LOCAL = {'name': 'unit', 'mode': 'local', 'command': ['example-unit']}
REMOTE = {'name': 'device', 'mode': 'remote', 'command': ['example-device']}
# One trust digest for each project, so each has its own stored record.
DIGESTS = {'local': '2' * 64, 'remote': '3' * 64}
# GitHub state: (code of the command, code of task advance).
STATES = {
    'passed': (None, None),
    'running': (base.REQUIRED, 'REQUIRED_CHECK_PENDING'),
    'failed': (base.REQUIRED, 'REQUIRED_CHECK_FAILED'),
    'missing': (base.REQUIRED, 'REQUIRED_CHECK_MISSING'),
    'unreadable': (base.UNREADABLE, 'REQUIRED_CHECK_UNKNOWN'),
}


def _store_record(mode, digest, *, passed=True):
    keys = (base.PROJECT, base.TASK, base.HEAD, digest)
    outcome = checks.OUTCOME_PASS if passed else checks.OUTCOME_FAIL
    decision = checks.DECISION_PASSED if passed else checks.DECISION_FAILED
    if mode == 'local':
        checks.claim_project_check_record(*keys, ['unit'])
        checks.save_project_check_outcome(*keys, 'unit', outcome)
        checks.save_project_check_decision(*keys, decision)
    else:
        checks.claim_project_remote_check_record(*keys, ['device'])
        checks.save_project_remote_check_outcome(*keys, 'device', outcome)
        checks.save_project_remote_check_decision(*keys, decision)


class MixedChecksReviewTests(unittest.TestCase):
    # The private home, the simulated GitHub and the start by task advance of
    # the GitHub-only tests.
    setUp = base.GithubOnlyReviewTests.setUp
    _answer = base.GithubOnlyReviewTests._answer
    _github = base.GithubOnlyReviewTests._github
    _advance = base.GithubOnlyReviewTests._advance

    def _select(self, mode, declared=None):
        """Select a project with the stored check of ``mode`` and a GitHub check."""
        if declared is None:
            declared = [base.GITHUB, LOCAL if mode == 'local' else REMOTE]
        self.project = task_advance.ProjectMode(
            base.PROJECT, 'example/sample', ['https://github.com/example/sample.git'],
            str(self.home), 'main', {'pull_request_write': True},
            declared_checks=validate_project_checks(declared, ci_trust=base.CI),
            trust_digest=DIGESTS[mode], ci_trust=base.CI)

    def _gate(self, version=1, record=None):
        """The answer of the command; version 91 is a security review."""
        record = base._task_record() if record is None else record
        with patch.object(task_completion, 'read_d6_registration',
                          return_value=SimpleNamespace(result_sha=base.HEAD)), \
                patch.object(task_advance, '_load_project', return_value=self.project):
            return review_dispatch.cli_test_gate_refusal(
                store=base._Store(record), task_id=base.TASK,
                executor_task=base.EXECUTOR, pr_number=base.PR, version=version)

    def _no_github(self):
        return patch.object(ai_github_exec, 'verified_ai_env',
                            side_effect=AssertionError('GitHub read'))

    def test_both_starts_need_each_github_check_passed(self):
        for mode in DIGESTS:
            self._select(mode)
            _store_record(mode, DIGESTS[mode])
            for state, (command_code, advance_code) in STATES.items():
                with self.subTest(mode=mode, state=state):
                    for version in (1, 91):
                        with self._github(state) as fake:
                            self.assertEqual(self._gate(version), command_code)
                            self.assertTrue(fake.calls)
                    with self._github(state) as fake:
                        step, passed, dispatch = self._advance()
                        self.assertTrue(fake.calls)
                    self.assertIsNone(passed)
                    if advance_code is None:
                        self.assertEqual(step['step'], 'DISPATCH_REVIEW')
                        dispatch.assert_called_once()
                    else:
                        self.assertEqual(step['codes'], [advance_code])
                        dispatch.assert_not_called()

    def test_refusing_stored_record_is_answered_before_github(self):
        for mode in DIGESTS:
            self._select(mode)
            for stored in ('missing', 'failed'):
                with self.subTest(mode=mode, stored=stored), self._no_github():
                    if stored == 'failed':
                        _store_record(mode, DIGESTS[mode], passed=False)
                    self.assertEqual(self._gate(), base.REQUIRED)
                    step, passed, dispatch = self._advance()
                    self.assertEqual(
                        step['codes'],
                        [project_merge_decision.PROJECT_MERGE_RECORD_INVALID])
                    self.assertIsNone(passed)
                    dispatch.assert_not_called()

    def test_whole_merge_step_starts_no_review_on_a_running_check(self):
        self._select('local')
        _store_record('local', DIGESTS['local'])
        record = base._task_record()
        for state, codes, starts in (
                ('running', ['REQUIRED_CHECK_PENDING'], 0), ('passed', [], 1)):
            dispatch = Mock(return_value={'state': 'DISPATCHED'})
            with self.subTest(state=state), self._github(state), \
                    patch.object(formal_review_setting, 'required', return_value=True), \
                    patch.object(project_publish, 'read_merged_pull_request',
                                 return_value=None):
                step = task_advance._advance_project_merge(
                    self.project, record, base._Store(record), Mock(), False,
                    dispatch, Mock(), Mock())
                self.assertEqual(step['codes'], codes)
                self.assertEqual(dispatch.call_count, starts)

    def test_finished_review_is_replayed_without_a_check(self):
        self._select('local')
        claim = {
            'executor_task': base.EXECUTOR, 'pr': base.PR, 'head_sha': base.HEAD,
            'state': 'COMPLETED', 'version': 1, 'review_kind': 'formal',
            'review_result': {'verdict': 'FAIL'},
        }
        record = base._task_record(review_dispatch_claim=[claim])
        repaired = {'step': 'REPAIR_REVIEW', 'codes': []}
        with self._no_github(), \
                patch.object(task_advance, '_advance_project_repair',
                             return_value=repaired):
            self.assertIsNone(self._gate(record=record))
            step, passed, dispatch = self._advance(record=record)
        self.assertEqual(step, repaired)
        self.assertIsNone(passed)
        dispatch.assert_not_called()

    def test_project_without_github_check_reads_no_github(self):
        for mode, check in (('local', LOCAL), ('remote', REMOTE)):
            with self.subTest(mode=mode), self._no_github():
                self._select(mode, [check])
                _store_record(mode, DIGESTS[mode])
                self.assertIsNone(self._gate())
                step, _passed, dispatch = self._advance()
                self.assertEqual(step['step'], 'DISPATCH_REVIEW')
                dispatch.assert_called_once()


if __name__ == '__main__':
    unittest.main()
