"""Unit tests for a live Mac rerun whose job list lacks select or the Mac job (#4503)."""

from __future__ import annotations

from pathlib import Path
import sys
import unittest

_ROOT = Path(__file__).resolve().parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from llmtool import task_advance

HEAD = 'a' * 40
WORKFLOW_RUN_ID = 101
JOB_ID = 202
NUMBER = 17
DETAILS_URL = f'https://example.test/actions/runs/{WORKFLOW_RUN_ID}/job/{JOB_ID}'
MAC_CHECK = 'check (macOS 3.13)'
MAC_WORKFLOW = '.github/workflows/llmtool-mac-ci.yml'
LIVE_STATUSES = ('queued', 'in_progress', 'waiting', 'pending', 'requested')


class _DummyStore:
    def __init__(self, record):
        self.record = record

    def get(self, _task_id):
        return self.record

    def task_ids(self):
        return [self.record['task_id']]


def _make_run(run_id=1, name=MAC_CHECK, conclusion='failure', details_url=DETAILS_URL, head=HEAD):
    run = {
        'id': run_id,
        'name': name,
        'conclusion': conclusion,
        'head_sha': head,
    }
    if details_url is not None:
        run['details_url'] = details_url
    return run


def _make_job(name, conclusion='success', *, status='completed', steps=None, head=HEAD, job_id=JOB_ID):
    job = {
        'name': name,
        'status': status,
        'conclusion': conclusion,
        'head_sha': head,
    }
    if job_id is not None:
        job['id'] = job_id
    if steps is not None:
        job['steps'] = steps
    return job


def _make_fake_github_get(jobs, files=None, workflow_run=None, number=NUMBER):
    if files is None:
        files = [{'filename': 'tools/llmtool/llmtool/task_advance.py'}]
    if workflow_run is None:
        workflow_run = {'head_sha': HEAD, 'path': MAC_WORKFLOW}
    payload = {'total_count': len(jobs), 'jobs': jobs}

    def fake_github_get(path):
        if path == f'pulls/{number}/files?per_page=100':
            return files
        if path == f'actions/runs/{WORKFLOW_RUN_ID}':
            return workflow_run
        if path == f'actions/runs/{WORKFLOW_RUN_ID}/jobs?per_page=100':
            return payload
        raise AssertionError(f'Unexpected github_get path: {path}')

    return fake_github_get


def _call_route(run, github_get, repair_calls, number=NUMBER):
    record = {
        'task_id': '1' * 32,
        'run_id': '2' * 32,
        'developer': {'provider_profile': 'custom'},
        'review_repair_claims': [],
    }
    d6 = {'result_head': HEAD, 'root': '/synthetic/worktree'}
    return task_advance._route_ci_failure(
        store=_DummyStore(record),
        record=record,
        task_id=record['task_id'],
        executor_task='exec-1',
        number=number,
        d6=d6,
        related={},
        run=run,
        fail_code='MAC_CI_FAILED',
        github_get=github_get,
        repair_review_call=lambda **kw: repair_calls.append(kw) or {'repair': 'sent'},
    )


class TestMacRerunJobsNotListed4503(unittest.TestCase):
    def _job_lists(self):
        return {
            'empty': [],
            'no_select': [_make_job('shards (1/2)', conclusion='skipped', job_id=501)],
            'no_mac': [_make_job('select', conclusion='success', job_id=500)],
        }

    def test_live_workflow_with_unlisted_jobs_waits_without_repair(self):
        run = _make_run()
        for status in LIVE_STATUSES:
            for label, jobs in self._job_lists().items():
                with self.subTest(status=status, job_list=label):
                    workflow_run = {
                        'head_sha': HEAD,
                        'path': MAC_WORKFLOW,
                        'status': status,
                    }
                    github_get = _make_fake_github_get(jobs, workflow_run=workflow_run)
                    direct = task_advance._mac_capacity_cancel(run, HEAD, github_get, NUMBER)
                    self.assertEqual(direct, ('WAITING_CI', ['MAC_CI_RERUN_PENDING'], None))
                    repairs = []
                    routed = _call_route(run, github_get, repairs)
                    self.assertEqual(repairs, [])
                    self.assertEqual(routed, direct)

    def test_completed_workflow_with_unlisted_jobs_goes_to_repair_as_on_main(self):
        run = _make_run()
        for label, jobs in self._job_lists().items():
            with self.subTest(job_list=label):
                workflow_run = {
                    'head_sha': HEAD,
                    'path': MAC_WORKFLOW,
                    'status': 'completed',
                }
                github_get = _make_fake_github_get(jobs, workflow_run=workflow_run)
                self.assertIsNone(
                    task_advance._mac_capacity_cancel(run, HEAD, github_get, NUMBER))
                repairs = []
                routed = _call_route(run, github_get, repairs)
                self.assertEqual(len(repairs), 1)
                self.assertEqual(routed[0], 'CI_FAILED')

    def test_workflow_without_status_with_unlisted_jobs_goes_to_repair_as_on_main(self):
        run = _make_run()
        for label, jobs in self._job_lists().items():
            with self.subTest(job_list=label):
                workflow_run = {'head_sha': HEAD, 'path': MAC_WORKFLOW}
                github_get = _make_fake_github_get(jobs, workflow_run=workflow_run)
                self.assertIsNone(
                    task_advance._mac_capacity_cancel(run, HEAD, github_get, NUMBER))
                repairs = []
                routed = _call_route(run, github_get, repairs)
                self.assertEqual(len(repairs), 1)
                self.assertEqual(routed[0], 'CI_FAILED')


if __name__ == '__main__':
    unittest.main()
