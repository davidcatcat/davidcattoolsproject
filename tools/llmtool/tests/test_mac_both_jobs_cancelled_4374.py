"""Unit tests for Mac CI capacity cancel when both select and Mac job are cancelled (#4374)."""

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


class _DummyStore:
    def __init__(self, record):
        self.record = record

    def get(self, _task_id):
        return self.record

    def task_ids(self):
        return [self.record['task_id']]


def _make_run(run_id=1, name=MAC_CHECK, conclusion='cancelled', details_url=DETAILS_URL, head=HEAD):
    run = {
        'id': run_id,
        'name': name,
        'conclusion': conclusion,
        'head_sha': head,
    }
    if details_url is not None:
        run['details_url'] = details_url
    return run


def _make_job(name, conclusion='cancelled', *, status='completed', runner_name=None,
              steps=None, head=HEAD, job_id=JOB_ID):
    job = {
        'name': name,
        'status': status,
        'conclusion': conclusion,
        'head_sha': head,
    }
    if job_id is not None:
        job['id'] = job_id
    if runner_name is not None:
        job['runner_name'] = runner_name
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


class TestMacBothJobsCancelled4374(unittest.TestCase):
    def test_select_cancelled_and_mac_cancelled_no_runner_no_steps_is_capacity(self):
        run = _make_run()
        jobs = [
            _make_job('select', conclusion='cancelled', job_id=500),
            _make_job('shards (1/2)', conclusion='skipped', job_id=501),
            _make_job(MAC_CHECK, conclusion='cancelled', runner_name='', steps=[]),
        ]
        github_get = _make_fake_github_get(jobs)

        direct = task_advance._mac_capacity_cancel(run, HEAD, github_get, NUMBER)
        self.assertIsNotNone(direct)
        step, codes, evidence = direct
        self.assertEqual(step, 'WAITING_ENV')
        self.assertEqual(codes, ['CI_ENV_MAC_CAPACITY_CANCELLED'])
        self.assertEqual(
            set(evidence.keys()),
            {'check', 'check_run_id', 'head', 'workflow_run_id', 'jobs'},
        )
        self.assertEqual(evidence['check'], MAC_CHECK)
        self.assertEqual(evidence['check_run_id'], run['id'])
        self.assertEqual(evidence['head'], HEAD)
        self.assertEqual(evidence['workflow_run_id'], WORKFLOW_RUN_ID)
        self.assertEqual(
            evidence['jobs'],
            {'select': 'cancelled', 'shards (1/2)': 'skipped', MAC_CHECK: 'cancelled'},
        )

        repair_calls = []
        routed = _call_route(run, github_get, repair_calls)
        self.assertEqual(repair_calls, [])
        self.assertEqual(routed, direct)

    def test_select_cancelled_and_mac_cancelled_absent_runner_and_steps_is_capacity(self):
        run = _make_run()
        jobs = [
            _make_job('select', conclusion='cancelled', job_id=500),
            _make_job(MAC_CHECK, conclusion='cancelled'),
        ]
        github_get = _make_fake_github_get(jobs)

        direct = task_advance._mac_capacity_cancel(run, HEAD, github_get, NUMBER)
        self.assertIsNotNone(direct)
        step, codes, evidence = direct
        self.assertEqual(step, 'WAITING_ENV')
        self.assertEqual(codes, ['CI_ENV_MAC_CAPACITY_CANCELLED'])
        self.assertEqual(evidence['jobs'], {'select': 'cancelled', MAC_CHECK: 'cancelled'})

    def test_none_when_another_job_failed(self):
        run = _make_run()
        jobs = [
            _make_job('select', conclusion='cancelled', job_id=500),
            _make_job('shards (1/2)', conclusion='failure', job_id=501),
            _make_job(MAC_CHECK, conclusion='cancelled', runner_name='', steps=[]),
        ]
        github_get = _make_fake_github_get(jobs)

        self.assertIsNone(task_advance._mac_capacity_cancel(run, HEAD, github_get, NUMBER))

        repair_calls = []
        routed = _call_route(run, github_get, repair_calls)
        self.assertEqual(repair_calls, [])
        self.assertEqual(routed[0], 'WAITING_ENV')
        self.assertEqual(routed[1], ['CI_ENV_CANCELLED'])

    def test_none_when_another_job_timed_out(self):
        run = _make_run()
        jobs = [
            _make_job('select', conclusion='cancelled', job_id=500),
            _make_job('shards (1/2)', conclusion='timed_out', job_id=501),
            _make_job(MAC_CHECK, conclusion='cancelled', runner_name='', steps=[]),
        ]
        github_get = _make_fake_github_get(jobs)

        self.assertIsNone(task_advance._mac_capacity_cancel(run, HEAD, github_get, NUMBER))

        repair_calls = []
        routed = _call_route(run, github_get, repair_calls)
        self.assertEqual(repair_calls, [])
        self.assertEqual(routed[0], 'WAITING_ENV')
        self.assertEqual(routed[1], ['CI_ENV_CANCELLED'])

    def test_none_when_select_timed_out_or_failed(self):
        run = _make_run()
        for conclusion in ('timed_out', 'failure', 'skipped'):
            with self.subTest(select_conclusion=conclusion):
                jobs = [
                    _make_job('select', conclusion=conclusion, job_id=500),
                    _make_job(MAC_CHECK, conclusion='cancelled', runner_name='', steps=[]),
                ]
                github_get = _make_fake_github_get(jobs)
                self.assertIsNone(task_advance._mac_capacity_cancel(run, HEAD, github_get, NUMBER))

    def test_none_when_mac_job_has_runner_name(self):
        run = _make_run()
        jobs = [
            _make_job('select', conclusion='cancelled', job_id=500),
            _make_job(MAC_CHECK, conclusion='cancelled', runner_name='mac-runner-1', steps=[]),
        ]
        github_get = _make_fake_github_get(jobs)

        self.assertIsNone(task_advance._mac_capacity_cancel(run, HEAD, github_get, NUMBER))

        repair_calls = []
        routed = _call_route(run, github_get, repair_calls)
        self.assertEqual(repair_calls, [])
        self.assertEqual(routed[0], 'WAITING_ENV')
        self.assertEqual(routed[1], ['CI_ENV_CANCELLED'])

    def test_none_when_mac_job_has_steps(self):
        run = _make_run()
        jobs = [
            _make_job('select', conclusion='cancelled', job_id=500),
            _make_job(
                MAC_CHECK,
                conclusion='cancelled',
                runner_name='',
                steps=[{'name': 'Set up job', 'conclusion': 'success'}],
            ),
        ]
        github_get = _make_fake_github_get(jobs)

        self.assertIsNone(task_advance._mac_capacity_cancel(run, HEAD, github_get, NUMBER))

    def test_none_when_pr_changes_workflow_directory(self):
        run = _make_run()
        jobs = [
            _make_job('select', conclusion='cancelled', job_id=500),
            _make_job(MAC_CHECK, conclusion='cancelled', runner_name='', steps=[]),
        ]
        files = [{'filename': MAC_WORKFLOW}]
        github_get = _make_fake_github_get(jobs, files=files)

        self.assertIsNone(task_advance._mac_capacity_cancel(run, HEAD, github_get, NUMBER))

    def test_none_when_workflow_run_path_or_head_differs(self):
        run = _make_run()
        jobs = [
            _make_job('select', conclusion='cancelled', job_id=500),
            _make_job(MAC_CHECK, conclusion='cancelled', runner_name='', steps=[]),
        ]
        for workflow_run in (
            {'head_sha': HEAD, 'path': '.github/workflows/other.yml'},
            {'head_sha': 'b' * 40, 'path': MAC_WORKFLOW},
        ):
            with self.subTest(workflow_run=workflow_run):
                github_get = _make_fake_github_get(jobs, workflow_run=workflow_run)
                self.assertIsNone(task_advance._mac_capacity_cancel(run, HEAD, github_get, NUMBER))

    def test_none_when_details_url_job_id_differs(self):
        run = _make_run()
        jobs = [
            _make_job('select', conclusion='cancelled', job_id=500),
            _make_job(MAC_CHECK, conclusion='cancelled', runner_name='', steps=[], job_id=999),
        ]
        github_get = _make_fake_github_get(jobs)

        self.assertIsNone(task_advance._mac_capacity_cancel(run, HEAD, github_get, NUMBER))


if __name__ == '__main__':
    unittest.main()
