"""#3782: a required CI job cancelled with no runner is cancelled evidence.

The synthetic job list is a Mac subset run whose select job succeeded and whose
required Mac job completed cancelled after a long wait with no runner name and
no steps. Completion must read that as a cancelled outcome instead of
CI_WORKFLOW_JOBS_INVALID, and advance must classify it through the existing Mac
capacity path. A cancelled outcome never satisfies the merge gate.
"""

from __future__ import annotations

from pathlib import Path
import sys
import unittest
from unittest import mock

_ROOT = Path(__file__).resolve().parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from llmtool import task_advance
from llmtool import task_completion
from llmtool.errors import LLMToolError

_SLUG = 'example-org/example-repo'
_SHA = '0123456789abcdef0123456789abcdef01234567'
_WORKFLOW_PATH = '.github/workflows/example-ci.yml'
_WORKFLOW_NAME = 'Example CI'
_CHECK_NAME = 'check (macOS 3.13)'
_WORKFLOW_ID = 101
_PR_NUMBER = 42
_RUN_ID = 2001
_CHECK_ID = 4001
_APP_ID = task_completion._GITHUB_ACTIONS_APP_ID

_MAC_CHECK = 'check (macOS 3.13)'
_LINUX_CHECK = 'check (Linux 3.14)'
_MAC_WORKFLOW = '.github/workflows/llmtool-mac-ci.yml'


def _make_run(*, status='completed', conclusion='cancelled',
              event='pull_request', head_branch='feature/x'):
    return {
        'id': _RUN_ID,
        'run_number': 10,
        'run_attempt': 1,
        'workflow_id': _WORKFLOW_ID,
        'path': _WORKFLOW_PATH,
        'event': event,
        'head_sha': _SHA,
        'head_branch': head_branch,
        'status': status,
        'conclusion': conclusion,
        'pull_requests': [{'number': _PR_NUMBER, 'head': {'sha': _SHA}}],
    }


def _make_job(
    *,
    job_id=3001,
    name=_CHECK_NAME,
    status='completed',
    conclusion='cancelled',
    runner_name=None,
    steps=None,
    labels=None,
):
    job = {
        'id': job_id,
        'run_id': _RUN_ID,
        'name': name,
        'status': status,
        'conclusion': conclusion,
        'check_run_url': f'https://api.github.com/repos/{_SLUG}/check-runs/{_CHECK_ID}',
        'runner_group_name': None,
        'runner_name': runner_name,
        'labels': [] if labels is None else labels,
    }
    if steps is not None:
        job['steps'] = steps
    return job


def _make_check(*, status='completed', conclusion='cancelled'):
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


def _collect(*, run=None, jobs=None, check=None, dispatch_run=None,
             pull_request_runs=None, pr_head_ref=None):
    if pull_request_runs is None:
        run = _make_run() if run is None else run
        pull_request_runs = [run]
    jobs = ([_make_job(name='select', job_id=3000,
                       conclusion='success', runner_name='unused', steps=[]),
             _make_job()] if jobs is None else jobs)
    check = _make_check() if check is None else check
    workflow_data = {
        'id': _WORKFLOW_ID,
        'path': _WORKFLOW_PATH,
        'name': _WORKFLOW_NAME,
        'state': 'active',
    }
    runs_data = {'total_count': len(pull_request_runs),
                 'workflow_runs': list(pull_request_runs)}
    dispatch_data = ({'total_count': 1, 'workflow_runs': [dispatch_run]}
                     if dispatch_run is not None else
                     {'total_count': 0, 'workflow_runs': []})
    jobs_data = {'total_count': len(jobs), 'jobs': jobs}
    checks_data = {'total_count': 1, 'check_runs': [check]}

    def fake_get(path):
        if path == f'actions/workflows/{_WORKFLOW_PATH.rsplit("/", 1)[-1]}':
            return workflow_data
        if path == (f'actions/workflows/{_WORKFLOW_ID}/runs?head_sha={_SHA}'
                    '&event=pull_request&per_page=100'):
            return runs_data
        if path == (f'actions/workflows/{_WORKFLOW_ID}/runs?head_sha={_SHA}'
                    '&event=workflow_dispatch&per_page=100'):
            return dispatch_data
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
            runner_names=('runner-1',),
            runner_labels=None,
            mode='self-hosted',
            app_id=_APP_ID,
            pr_head_ref=pr_head_ref,
        )


class CompletionCancelledOutcomeTests(unittest.TestCase):
    def test_completed_cancelled_job_without_runner_or_steps_is_cancelled(self):
        result = _collect()
        self.assertEqual(result['check_outcomes'], {_CHECK_NAME: 'CANCELLED'})
        self.assertEqual(result['successful_checks'], [])
        self.assertEqual(result['check_ids'], {})

    def test_completed_cancelled_job_with_empty_runner_and_steps_is_cancelled(self):
        # The real API shape is an empty runner name and an empty steps list,
        # not just absent keys.
        result = _collect(jobs=[
            _make_job(name='select', job_id=3000, conclusion='success',
                      runner_name='unused', steps=[]),
            _make_job(runner_name='', steps=[]),
        ])
        self.assertEqual(result['check_outcomes'], {_CHECK_NAME: 'CANCELLED'})
        self.assertEqual(result['successful_checks'], [])
        self.assertEqual(result['check_ids'], {})

    def test_completed_cancelled_job_on_dispatch_fallback_is_cancelled(self):
        # A Mac run started by the mac-ci label can be the workflow_dispatch
        # fallback used after a merge; the never-assigned job is still cancelled.
        dispatch = _make_run(event='workflow_dispatch')
        result = _collect(dispatch_run=dispatch, pull_request_runs=[],
                          pr_head_ref='feature/x')
        self.assertEqual(result['check_outcomes'], {_CHECK_NAME: 'CANCELLED'})
        self.assertEqual(result['successful_checks'], [])
        self.assertEqual(result['check_ids'], {})

    def test_queued_job_without_runner_metadata_is_still_pending(self):
        result = _collect(
            run=_make_run(status='queued', conclusion=None),
            jobs=[_make_job(status='queued', conclusion=None)],
            check=_make_check(status='queued', conclusion=None),
        )
        self.assertEqual(result['check_outcomes'], {_CHECK_NAME: 'PENDING'})

    def test_untrusted_runner_name_is_still_refused(self):
        with self.assertRaises(LLMToolError) as raised:
            _collect(jobs=[_make_job(runner_name='untrusted-runner')])
        self.assertEqual(raised.exception.completion_code, 'CI_WORKFLOW_JOBS_INVALID')

    def test_job_with_steps_is_still_refused(self):
        with self.assertRaises(LLMToolError) as raised:
            _collect(jobs=[_make_job(steps=[
                {'name': 'Set up job', 'conclusion': 'success'},
            ])])
        self.assertEqual(raised.exception.completion_code, 'CI_WORKFLOW_JOBS_INVALID')

    def test_cancelled_job_with_a_runner_is_failed_not_cancelled(self):
        # A trusted-runner cancellation keeps the per-check FAILED outcome; only
        # the completed-but-never-assigned job is CANCELLED (#3782).
        with mock.patch.object(task_completion, '_trusted_ci_runner',
                               return_value=True):
            result = _collect(jobs=[_make_job(runner_name='runner-1')])
        self.assertEqual(result['check_outcomes'], {_CHECK_NAME: 'FAILED'})
        self.assertEqual(result['successful_checks'], [])

    def test_trusted_cancelled_job_without_runner_metadata_is_failed(self):
        # A job whose trusted-runner check passes keeps FAILED even when the
        # runner metadata is absent (a github-hosted job shape); the
        # never-assigned rule only replaces the trust refusal (#3782).
        with mock.patch.object(task_completion, '_trusted_ci_runner',
                               return_value=True):
            result = _collect(jobs=[_make_job(runner_name=None, steps=[])])
        self.assertEqual(result['check_outcomes'], {_CHECK_NAME: 'FAILED'})
        self.assertEqual(result['successful_checks'], [])


def _advance_run():
    return {
        'id': 1,
        'name': _MAC_CHECK,
        'conclusion': 'cancelled',
        'head_sha': _SHA,
        'details_url': f'https://example.test/actions/runs/{_RUN_ID}/job/202',
    }


def _advance_jobs(*, with_runner=False, steps=None):
    mac_job = {
        'id': 202,
        'name': _MAC_CHECK,
        'status': 'completed',
        'conclusion': 'cancelled',
        'head_sha': _SHA,
        # GitHub reports a job no runner took with an empty runner name and an
        # empty steps list.
        'runner_name': '',
        'steps': [],
    }
    if with_runner:
        mac_job['runner_name'] = 'untrusted-runner'
    if steps is not None:
        mac_job['steps'] = steps
    return [
        {'id': 500, 'name': 'select', 'status': 'completed',
         'conclusion': 'success', 'head_sha': _SHA},
        {'id': 501, 'name': 'shards (1/2)', 'status': 'completed',
         'conclusion': 'skipped', 'head_sha': _SHA},
        mac_job,
    ]


def _advance_get(jobs):
    def fake_get(path):
        if path == f'pulls/{_PR_NUMBER}/files?per_page=100':
            return [{'filename': 'tools/llmtool/llmtool/task_advance.py'}]
        if path == f'actions/runs/{_RUN_ID}':
            return {'head_sha': _SHA, 'path': _MAC_WORKFLOW}
        if path == f'actions/runs/{_RUN_ID}/jobs?per_page=100':
            return {'total_count': len(jobs), 'jobs': jobs}
        raise AssertionError(f'Unexpected github_get path: {path}')
    return fake_get


class _Store:
    def __init__(self, record):
        self.record = record

    def get(self, _task_id):
        return self.record

    def task_ids(self):
        return [self.record['task_id']]


def _route(run, github_get, repair_calls):
    record = {
        'task_id': '1' * 32,
        'run_id': '2' * 32,
        'developer': {'provider_profile': 'custom'},
        'review_repair_claims': [],
    }
    return task_advance._route_ci_failure(
        store=_Store(record),
        record=record,
        task_id=record['task_id'],
        executor_task='exec-1',
        number=_PR_NUMBER,
        d6={'result_head': _SHA, 'root': '/synthetic/worktree'},
        related={},
        run=run,
        fail_code='MAC_CI_FAILED',
        github_get=github_get,
        repair_review_call=lambda **kwargs: repair_calls.append(kwargs) or {'repair': 'sent'},
    )


class AdvanceMacCapacityCancelledTests(unittest.TestCase):
    def test_cancelled_never_assigned_job_is_mac_capacity(self):
        run = _advance_run()
        github_get = _advance_get(_advance_jobs())
        direct = task_advance._mac_capacity_cancel(
            run, _SHA, github_get, _PR_NUMBER)
        self.assertIsNotNone(direct)
        step, codes, evidence = direct
        self.assertEqual(step, 'WAITING_ENV')
        self.assertEqual(codes, ['CI_ENV_MAC_CAPACITY_CANCELLED'])
        self.assertEqual(set(evidence), {'check', 'check_run_id', 'head',
                                         'workflow_run_id', 'jobs'})
        self.assertEqual(evidence['check'], _MAC_CHECK)
        self.assertEqual(evidence['check_run_id'], run['id'])
        self.assertEqual(evidence['head'], _SHA)
        self.assertEqual(evidence['workflow_run_id'], _RUN_ID)
        self.assertEqual(evidence['jobs'], {
            'select': 'success', 'shards (1/2)': 'skipped', _MAC_CHECK: 'cancelled'})

        repair_calls = []
        routed = _route(run, github_get, repair_calls)
        self.assertEqual(repair_calls, [])
        self.assertEqual(routed, direct)

    def test_cancelled_job_with_a_runner_falls_back_to_generic_env(self):
        run = _advance_run()
        direct = task_advance._mac_capacity_cancel(
            run, _SHA, _advance_get(_advance_jobs(with_runner=True)), _PR_NUMBER)
        self.assertIsNone(direct)

        repair_calls = []
        routed = _route(run, _advance_get(_advance_jobs(with_runner=True)), repair_calls)
        self.assertEqual(repair_calls, [])
        self.assertEqual(routed[0], 'WAITING_ENV')
        self.assertEqual(routed[1], ['CI_ENV_CANCELLED'])

    def test_cancelled_job_with_steps_falls_back_to_generic_env(self):
        run = _advance_run()
        jobs = _advance_jobs(steps=[{'name': 'Set up job', 'conclusion': 'success'}])
        direct = task_advance._mac_capacity_cancel(
            run, _SHA, _advance_get(jobs), _PR_NUMBER)
        self.assertIsNone(direct)


class MergeGateCancelledTests(unittest.TestCase):
    def test_cancelled_required_check_never_satisfies_the_merge_gate(self):
        checks = {'total_count': 2, 'check_runs': [
            {'id': 1, 'name': _LINUX_CHECK, 'head_sha': _SHA,
             'status': 'completed', 'conclusion': 'success'},
            {'id': 2, 'name': _MAC_CHECK, 'head_sha': _SHA,
             'status': 'completed', 'conclusion': 'cancelled'},
        ]}

        def github_get(path):
            if path == f'commits/{_SHA}/check-runs?per_page=100':
                return checks
            if path == f'pulls/{_PR_NUMBER}/files?per_page=100':
                return [{'filename': 'tools/llmtool/llmtool/task_advance.py'}]
            raise AssertionError(f'Unexpected github_get path: {path}')

        pr = {'state': 'open', 'merged': False, 'mergeable': True}
        self.assertEqual(
            task_advance._merge_checks({}, _PR_NUMBER, _SHA, pr, github_get),
            'MERGE_CHECKS_NOT_GREEN')


if __name__ == '__main__':
    unittest.main()
