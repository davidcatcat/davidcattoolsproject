"""Tests for pending CI jobs without runner metadata (#3418)."""

from __future__ import annotations

from pathlib import Path
import sys
import unittest
from unittest import mock

_ROOT = Path(__file__).resolve().parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from llmtool import task_completion
from llmtool.errors import LLMToolError

_SLUG = 'example-org/example-repo'
_SHA = '0123456789abcdef0123456789abcdef01234567'
_WORKFLOW_PATH = '.github/workflows/ci.yml'
_WORKFLOW_NAME = 'Example CI'
_CHECK_NAME = 'check (Linux 3.14)'
_WORKFLOW_ID = 101
_PR_NUMBER = 42
_RUN_ID = 2001
_CHECK_ID = 4001
_APP_ID = task_completion._GITHUB_ACTIONS_APP_ID


def _make_run(*, status='completed', conclusion='success'):
    return {
        'id': _RUN_ID,
        'run_number': 10,
        'run_attempt': 1,
        'workflow_id': _WORKFLOW_ID,
        'path': _WORKFLOW_PATH,
        'event': 'pull_request',
        'head_sha': _SHA,
        'status': status,
        'conclusion': conclusion,
        'pull_requests': [{'number': _PR_NUMBER, 'head': {'sha': _SHA}}],
    }


def _make_job(
    *,
    job_id=3001,
    run_id=_RUN_ID,
    status='completed',
    conclusion='success',
    runner_group_name='GitHub Actions',
    runner_name=None,
    labels=None,
    check_run_url=f'https://api.github.com/repos/{_SLUG}/check-runs/{_CHECK_ID}',
):
    return {
        'id': job_id,
        'run_id': run_id,
        'name': _CHECK_NAME,
        'status': status,
        'conclusion': conclusion,
        'check_run_url': check_run_url,
        'runner_group_name': runner_group_name,
        'runner_name': runner_name,
        'labels': ['ubuntu-24.04'] if labels is None else labels,
    }


def _make_check(*, status='completed', conclusion='success'):
    return {
        'id': _CHECK_ID,
        'name': _CHECK_NAME,
        'head_sha': _SHA,
        'status': status,
        'conclusion': conclusion,
        'app': {
            'id': _APP_ID,
            'slug': 'github-actions',
            'name': 'GitHub Actions',
        },
    }


def _collect(
    *,
    run,
    job,
    check,
    mode='github-hosted',
    runner_names=None,
    runner_labels=('ubuntu-24.04',),
):
    workflow_data = {
        'id': _WORKFLOW_ID,
        'path': _WORKFLOW_PATH,
        'name': _WORKFLOW_NAME,
        'state': 'active',
    }
    runs_data = {'total_count': 1, 'workflow_runs': [run]}
    jobs_data = {'total_count': 1, 'jobs': [job]}
    checks_data = {'total_count': 1, 'check_runs': [check]}

    def fake_get(path):
        if path == f'actions/workflows/{_WORKFLOW_PATH.rsplit("/", 1)[-1]}':
            return workflow_data
        if path == f'actions/workflows/{_WORKFLOW_ID}/runs?head_sha={_SHA}&event=pull_request&per_page=100':
            return runs_data
        if path == f'actions/runs/{_RUN_ID}/attempts/1/jobs?per_page=100':
            return jobs_data
        if path == f'commits/{_SHA}/check-runs?per_page=100':
            return checks_data
        raise AssertionError(f'Unexpected GitHub API path: {path}')

    with mock.patch.object(task_completion, '_trusted_slug', return_value=_SLUG), \
            mock.patch.object(task_completion, '_github_get', side_effect=fake_get):
        return task_completion._collect_one_ci_workflow(
            pr_number=_PR_NUMBER,
            result_sha=_SHA,
            workflow_path=_WORKFLOW_PATH,
            workflow_name=_WORKFLOW_NAME,
            check_name=_CHECK_NAME,
            runner_names=runner_names,
            runner_labels=runner_labels,
            mode=mode,
            app_id=_APP_ID,
        )


class TestPendingJobWithoutRunner3418(unittest.TestCase):
    def test_queued_github_hosted_job_without_runner_group_returns_pending(self):
        result = _collect(
            run=_make_run(status='queued', conclusion=None),
            job=_make_job(
                status='queued',
                conclusion=None,
                runner_group_name=None,
                runner_name=None,
                labels=[],
            ),
            check=_make_check(status='queued', conclusion=None),
        )
        self.assertEqual(result['check_outcomes'], {_CHECK_NAME: 'PENDING'})
        self.assertEqual(result['successful_checks'], [])
        self.assertEqual(result['check_ids'], {})

    def test_in_progress_github_hosted_job_without_runner_group_returns_pending(self):
        result = _collect(
            run=_make_run(status='in_progress', conclusion=None),
            job=_make_job(
                status='in_progress',
                conclusion=None,
                runner_group_name=None,
                runner_name=None,
                labels=[],
            ),
            check=_make_check(status='in_progress', conclusion=None),
        )
        self.assertEqual(result['check_outcomes'], {_CHECK_NAME: 'PENDING'})
        self.assertEqual(result['successful_checks'], [])
        self.assertEqual(result['check_ids'], {})

    def test_queued_self_hosted_job_without_runner_name_returns_pending(self):
        result = _collect(
            run=_make_run(status='queued', conclusion=None),
            job=_make_job(
                status='queued',
                conclusion=None,
                runner_group_name=None,
                runner_name=None,
                labels=[],
            ),
            check=_make_check(status='queued', conclusion=None),
            mode='self-hosted',
            runner_names=('runner-1',),
            runner_labels=None,
        )
        self.assertEqual(result['check_outcomes'], {_CHECK_NAME: 'PENDING'})
        self.assertEqual(result['successful_checks'], [])
        self.assertEqual(result['check_ids'], {})

    def test_completed_github_hosted_job_without_runner_group_stops_invalid(self):
        with self.assertRaises(LLMToolError) as raised:
            _collect(
                run=_make_run(),
                job=_make_job(runner_group_name=None, labels=['ubuntu-24.04']),
                check=_make_check(),
            )
        self.assertEqual(raised.exception.completion_code, 'CI_WORKFLOW_JOBS_INVALID')

    def test_completed_github_hosted_job_wrong_runner_group_stops_invalid(self):
        with self.assertRaises(LLMToolError) as raised:
            _collect(
                run=_make_run(),
                job=_make_job(runner_group_name='Default', labels=['ubuntu-24.04']),
                check=_make_check(),
            )
        self.assertEqual(raised.exception.completion_code, 'CI_WORKFLOW_JOBS_INVALID')

    def test_completed_github_hosted_job_wrong_labels_stops_invalid(self):
        with self.assertRaises(LLMToolError) as raised:
            _collect(
                run=_make_run(),
                job=_make_job(runner_group_name='GitHub Actions', labels=['ubuntu-22.04']),
                check=_make_check(),
            )
        self.assertEqual(raised.exception.completion_code, 'CI_WORKFLOW_JOBS_INVALID')

    def test_completed_self_hosted_job_untrusted_runner_stops_invalid(self):
        with self.assertRaises(LLMToolError) as raised:
            _collect(
                run=_make_run(),
                job=_make_job(runner_group_name=None, runner_name='untrusted-runner', labels=[]),
                check=_make_check(),
                mode='self-hosted',
                runner_names=('runner-1',),
                runner_labels=None,
            )
        self.assertEqual(raised.exception.completion_code, 'CI_WORKFLOW_JOBS_INVALID')

    def test_completed_trusted_success_unchanged(self):
        hosted = _collect(
            run=_make_run(),
            job=_make_job(runner_group_name='GitHub Actions', labels=['ubuntu-24.04']),
            check=_make_check(),
        )
        self.assertEqual(hosted['check_outcomes'], {_CHECK_NAME: 'SUCCESS'})
        self.assertEqual(hosted['successful_checks'], [_CHECK_NAME])
        self.assertEqual(hosted['check_ids'], {_CHECK_NAME: _CHECK_ID})

        self_hosted = _collect(
            run=_make_run(),
            job=_make_job(runner_group_name=None, runner_name='runner-1', labels=[]),
            check=_make_check(),
            mode='self-hosted',
            runner_names=('runner-1',),
            runner_labels=None,
        )
        self.assertEqual(self_hosted['check_outcomes'], {_CHECK_NAME: 'SUCCESS'})
        self.assertEqual(self_hosted['successful_checks'], [_CHECK_NAME])
        self.assertEqual(self_hosted['check_ids'], {_CHECK_NAME: _CHECK_ID})

    def test_queued_job_still_validates_run_id_and_check_run_url(self):
        with self.assertRaises(LLMToolError) as raised_run:
            _collect(
                run=_make_run(status='queued', conclusion=None),
                job=_make_job(
                    run_id=_RUN_ID + 1,
                    status='queued',
                    conclusion=None,
                    runner_group_name=None,
                    labels=[],
                ),
                check=_make_check(status='queued', conclusion=None),
            )
        self.assertEqual(raised_run.exception.completion_code, 'CI_WORKFLOW_JOBS_INVALID')

        with self.assertRaises(LLMToolError) as raised_url:
            _collect(
                run=_make_run(status='queued', conclusion=None),
                job=_make_job(
                    status='queued',
                    conclusion=None,
                    runner_group_name=None,
                    labels=[],
                    check_run_url='https://api.github.com/repos/other/repo/check-runs/1',
                ),
                check=_make_check(status='queued', conclusion=None),
            )
        self.assertEqual(raised_url.exception.completion_code, 'CI_WORKFLOW_JOBS_INVALID')


if __name__ == '__main__':
    unittest.main()
