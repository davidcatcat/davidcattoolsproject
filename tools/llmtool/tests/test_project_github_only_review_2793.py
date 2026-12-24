"""#2793: GitHub-only project review starts only after exact-head checks pass."""

from contextlib import contextmanager
import io
import json
import os
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import ANY, Mock, patch

from llmtool import (
    ai_github_exec,
    project_check_store as checks,
    project_merge_decision,
    review_dispatch,
    task_advance,
    task_completion,
    trust,
)
from llmtool.project_checks import validate_project_checks

PROJECT = 'sample-project'
TASK = 'a' * 32
EXECUTOR = '4' * 32
HEAD = 'c' * 40
DIGEST = '1' * 64
PR = 17
GITHUB = {'name': 'ci', 'mode': 'github', 'github_check': 'build'}
CI = {
    'mode': 'github-hosted',
    'github_actions_app_id': 15368,
    'not_run_checks': [],
    'workflows': [{
        'name': 'example.yml',
        'path': '.github/workflows/example.yml',
        'runner_names': None,
        'runner_labels': ['ubuntu-latest'],
        'code_check': 'build',
        'docs_check': None,
    }],
}
REQUIRED = review_dispatch.REVIEW_REMOTE_TEST_REQUIRED
UNREADABLE = review_dispatch.REVIEW_REMOTE_TEST_INPUT_UNREADABLE


class _GhProcess:
    def __init__(self, returncode, stdout, stderr=b''):
        self.stdout = io.BytesIO(stdout)
        self.stderr = io.BytesIO(stderr)
        self._returncode = returncode

    def wait(self, timeout=None):
        return self._returncode

    def kill(self):
        pass


class _FakeGh:
    def __init__(self, answer):
        self._answer = answer
        self.calls = []

    def __call__(self, argv, **kwargs):
        self.calls.append((list(argv), kwargs))
        return _GhProcess(*self._answer(argv[-1]))


class _Store:
    def __init__(self, record):
        self.record = record

    def get(self, task_id):
        return dict(self.record)


def _task_record(**changes):
    record = {
        'task_id': TASK,
        'project_id': PROJECT,
        'published_pr': {'pr': PR, 'head_sha': HEAD},
        'completion': {
            'executor_task_id': EXECUTOR,
            'evidence': {'common_dir': '/fixture/.git'},
        },
        'review_dispatch_claim': [],
    }
    record.update(changes)
    return record


class GithubOnlyReviewTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name).resolve()
        environment = patch.dict(os.environ, {
            'HOME': str(self.home),
            'CLAUDE_CODE_SESSION_ID': '',
            'CODEX_THREAD_ID': '',
            trust.PROJECT_ENV: PROJECT,
        })
        environment.start()
        self.addCleanup(environment.stop)
        os.environ.pop('XDG_CONFIG_HOME', None)
        os.environ.pop('XDG_STATE_HOME', None)
        self.project = task_advance.ProjectMode(
            PROJECT, 'example/sample', ['https://github.com/example/sample.git'],
            str(self.home), 'main', {'pull_request_write': True},
            declared_checks=validate_project_checks([GITHUB], ci_trust=CI),
            trust_digest=DIGEST, ci_trust=CI,
        )

    def _answer(self, state):
        if state == 'unreadable':
            return lambda _path: (1, b'', b'synthetic read failure\n')
        if state == 'auth':
            return lambda _path: (4, b'', b'')
        if state in ('403', '404', '500'):
            return lambda _path: (
                1, b'{"message":"synthetic refusal"}',
                f'(HTTP {state})'.encode('ascii'))
        if state == 'non_object':
            return lambda _path: (0, b'[]', b'')
        if state == 'failed':
            status, conclusion = 'completed', 'failure'
        elif state == 'running':
            status, conclusion = 'in_progress', None
        else:
            status, conclusion = 'completed', 'success'
        check_runs = [] if state == 'missing' else [{
            'id': 7, 'name': 'build', 'head_sha': HEAD,
            'status': status, 'conclusion': conclusion,
            'app': {'id': 15368}, 'check_suite': {'id': 9001},
        }]
        workflow_runs = [{
            'id': 501, 'check_suite_id': 9001, 'head_sha': HEAD,
            'event': 'push', 'path': '.github/workflows/example.yml',
            'repository': {'full_name': 'example/sample'},
            'head_repository': {'full_name': 'example/sample'},
        }]

        def answer(path):
            if 'check-runs' in path:
                payload = {'total_count': len(check_runs), 'check_runs': check_runs}
            else:
                payload = {'total_count': len(workflow_runs),
                           'workflow_runs': workflow_runs}
            return 0, json.dumps(payload).encode('utf-8'), b''

        return answer

    @contextmanager
    def _github(self, state):
        gh_bin = self.home / 'bin'
        gh_bin.mkdir(exist_ok=True)
        gh_program = gh_bin / 'gh'
        gh_program.write_text('#!/bin/sh\nexit 1\n', encoding='utf-8')
        gh_program.chmod(0o755)
        fake = _FakeGh(self._answer(state))
        with patch.object(
                ai_github_exec, 'verified_ai_env',
                return_value={
                    'GH_CONFIG_DIR': str(self.home / 'gh-config'),
                    'PATH': str(gh_bin),
                }), patch.object(
                    project_merge_decision.subprocess, 'Popen',
                    side_effect=fake):
            yield fake

    def _gate(self):
        with patch.object(
                task_completion, 'read_d6_registration',
                return_value=SimpleNamespace(result_sha=HEAD)), \
                patch.object(task_advance, '_load_project',
                             return_value=self.project):
            return review_dispatch.cli_test_gate_refusal(
                store=_Store(_task_record()), task_id=TASK,
                executor_task=EXECUTOR, pr_number=PR, version=1,
            )

    def _advance(self, *, plan=False, record=None):
        record = _task_record() if record is None else record
        dispatch = Mock(return_value={'state': 'DISPATCHED'})
        step, passed = task_advance._advance_project_review(
            self.project, record, _Store(record), plan, dispatch, Mock())
        return step, passed, dispatch

    def test_review_gate_starts_only_after_passed_github_check(self):
        expected = {
            'passed': None,
            'running': REQUIRED,
            'failed': REQUIRED,
            'missing': REQUIRED,
            'unreadable': UNREADABLE,
            'auth': UNREADABLE,
            '403': UNREADABLE,
            '404': UNREADABLE,
            '500': UNREADABLE,
            'non_object': UNREADABLE,
        }
        for state, code in expected.items():
            with self.subTest(state=state), self._github(state) as fake:
                self.assertEqual(self._gate(), code)
                self.assertTrue(fake.calls)

    def test_task_advance_starts_only_after_passed_github_check(self):
        expected = {
            'passed': None,
            'running': 'REQUIRED_CHECK_PENDING',
            'failed': 'REQUIRED_CHECK_FAILED',
            'missing': 'REQUIRED_CHECK_MISSING',
            'unreadable': 'REQUIRED_CHECK_UNKNOWN',
            'auth': 'REQUIRED_CHECK_UNKNOWN',
            '403': 'REQUIRED_CHECK_UNKNOWN',
            '404': 'REQUIRED_CHECK_UNKNOWN',
            '500': 'REQUIRED_CHECK_UNKNOWN',
            'non_object': 'REQUIRED_CHECK_UNKNOWN',
        }
        for state, code in expected.items():
            with self.subTest(state=state), self._github(state) as fake:
                step, passed, dispatch = self._advance()
                self.assertTrue(fake.calls)
                self.assertIsNone(passed)
                if code is None:
                    self.assertEqual(step['step'], 'DISPATCH_REVIEW')
                    dispatch.assert_called_once_with(
                        store=ANY, task_id=TASK, executor_task=EXECUTOR,
                        pr_number=PR, version=1)
                else:
                    self.assertEqual(step['codes'], [code])
                    dispatch.assert_not_called()

    def test_plan_option_reads_checks_and_starts_nothing(self):
        with self.subTest(state='passed'), self._github('passed') as fake:
            step, passed, dispatch = self._advance(plan=True)
            self.assertEqual(step['step'], 'DISPATCH_REVIEW')
            self.assertIsNone(passed)
            dispatch.assert_not_called()
            self.assertTrue(fake.calls)
        with self.subTest(state='failed'), self._github('failed') as fake:
            step, passed, dispatch = self._advance(plan=True)
            self.assertEqual(step['codes'], ['REQUIRED_CHECK_FAILED'])
            self.assertIsNone(passed)
            dispatch.assert_not_called()
            self.assertTrue(fake.calls)

    def test_repair_after_fail_needs_no_passed_check(self):
        run, contract = 'b' * 32, 'd' * 64
        text = (
            '<!-- activity: type=review_verdict actor=Codex target=PM status=FIX -->\n'
            f'Verdict: FAIL | Version: v1 | HEAD: {HEAD}\n'
            f'LLMTOOL-REVIEW-BINDING v1 task={TASK} run={run} '
            f'contract={contract} head={HEAD}'
        )
        claim = {
            'executor_task': EXECUTOR, 'pr': PR, 'head_sha': HEAD,
            'state': 'COMPLETED', 'version': 1, 'review_kind': 'formal',
            'updated_at': '2026-12-19T00:00:00Z',
            'review_result': {
                'task_id': TASK, 'run_id': run, 'contract_digest': contract,
                'head': HEAD, 'verdict': 'FAIL', 'review_text': text,
            },
        }
        record = _task_record(
            run_id=run, task_binding={'contract_digest': contract},
            developer={'provider_profile': 'claude'},
            review_dispatch_claim=[claim],
        )
        repair = Mock(return_value={'step': 'REPAIR_REVIEW', 'codes': []})
        dispatch = Mock()
        with patch.object(task_advance, '_advance_project_repair', repair), \
                patch.object(
                    project_merge_decision, 'decide_project_github_only_checks',
                    side_effect=AssertionError('GitHub check read')):
            step, passed = task_advance._advance_project_review(
                self.project, record, _Store(record), False, dispatch, repair)
        self.assertEqual(step, {'step': 'REPAIR_REVIEW', 'codes': []})
        self.assertIsNone(passed)
        repair.assert_called_once()
        dispatch.assert_not_called()

    def test_stored_local_or_remote_record_refuses_as_at_merge(self):
        for mode in ('local', 'remote'):
            with self.subTest(mode=mode):
                use_dir = tempfile.TemporaryDirectory()
                self.addCleanup(use_dir.cleanup)
                with patch.dict(os.environ, {'HOME': use_dir.name}):
                    os.environ.pop('XDG_CONFIG_HOME', None)
                    os.environ.pop('XDG_STATE_HOME', None)
                    if mode == 'local':
                        checks.claim_project_check_record(
                            PROJECT, TASK, HEAD, DIGEST, ['unit'])
                        checks.save_project_check_outcome(
                            PROJECT, TASK, HEAD, DIGEST, 'unit', checks.OUTCOME_PASS)
                        checks.save_project_check_decision(
                            PROJECT, TASK, HEAD, DIGEST, checks.DECISION_PASSED)
                    else:
                        checks.claim_project_remote_check_record(
                            PROJECT, TASK, HEAD, DIGEST, ['device'])
                        checks.save_project_remote_check_outcome(
                            PROJECT, TASK, HEAD, DIGEST, 'device',
                            checks.OUTCOME_PASS)
                        checks.save_project_remote_check_decision(
                            PROJECT, TASK, HEAD, DIGEST, checks.DECISION_PASSED)
                    with patch.object(
                            ai_github_exec, 'verified_ai_env',
                            side_effect=AssertionError('GitHub read')), \
                            patch.object(
                                project_merge_decision.subprocess, 'Popen',
                                side_effect=AssertionError('gh start')):
                        self.assertEqual(self._gate(), REQUIRED)
                        step, passed, dispatch = self._advance()
                    self.assertEqual(
                        step['codes'], [project_merge_decision.PROJECT_MERGE_RECORD_INVALID])
                    self.assertIsNone(passed)
                    dispatch.assert_not_called()


if __name__ == '__main__':
    unittest.main()
