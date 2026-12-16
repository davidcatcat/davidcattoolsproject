"""Unit tests for mixed-shard Mac CI capacity cancel with no-runner shard (#4396)."""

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


def _make_job(name, conclusion='success', *, status='completed', runner_name=None,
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


def _make_mac_job():
    return _make_job(
        MAC_CHECK,
        conclusion='failure',
        steps=[
            {'name': 'Source revision', 'conclusion': 'success'},
            {'name': 'Shard results', 'conclusion': 'failure'},
        ],
    )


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


class TestMacShardNoRunner4396(unittest.TestCase):
    def test_select_and_some_shards_success_one_shard_cancelled_no_runner_no_steps_is_capacity(self):
        run = _make_run()
        jobs = [
            _make_job('select', conclusion='success', job_id=500),
            _make_job('shards (1/3)', conclusion='success', runner_name='mac-runner-1', job_id=501),
            _make_job('shards (2/3)', conclusion='skipped', job_id=502),
            _make_job('shards (3/3)', conclusion='cancelled', runner_name='', steps=[], job_id=503),
            _make_mac_job(),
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
            {
                'select': 'success',
                'shards (1/3)': 'success',
                'shards (2/3)': 'skipped',
                'shards (3/3)': 'cancelled',
                MAC_CHECK: 'failure',
            },
        )

        repair_calls = []
        routed = _call_route(run, github_get, repair_calls)
        self.assertEqual(repair_calls, [])
        self.assertEqual(routed, direct)

    def test_cancelled_shard_lacking_runner_and_steps_fields_is_capacity(self):
        run = _make_run()
        jobs = [
            _make_job('select', conclusion='success', job_id=500),
            _make_job('shards (1/2)', conclusion='success', runner_name='mac-runner-1', job_id=501),
            _make_job('shards (2/2)', conclusion='cancelled', job_id=502),
            _make_mac_job(),
        ]
        github_get = _make_fake_github_get(jobs)

        direct = task_advance._mac_capacity_cancel(run, HEAD, github_get, NUMBER)
        self.assertIsNotNone(direct)
        step, codes, _evidence = direct
        self.assertEqual(step, 'WAITING_ENV')
        self.assertEqual(codes, ['CI_ENV_MAC_CAPACITY_CANCELLED'])

        repair_calls = []
        routed = _call_route(run, github_get, repair_calls)
        self.assertEqual(repair_calls, [])
        self.assertEqual(routed, direct)

    def test_another_shard_failed_opens_repair(self):
        run = _make_run()
        jobs = [
            _make_job('select', conclusion='success', job_id=500),
            _make_job('shards (1/3)', conclusion='success', runner_name='mac-runner-1', job_id=501),
            _make_job('shards (2/3)', conclusion='failure', runner_name='mac-runner-2', job_id=502),
            _make_job('shards (3/3)', conclusion='cancelled', runner_name='', steps=[], job_id=503),
            _make_mac_job(),
        ]
        github_get = _make_fake_github_get(jobs)

        self.assertIsNone(task_advance._mac_capacity_cancel(run, HEAD, github_get, NUMBER))

        repair_calls = []
        routed = _call_route(run, github_get, repair_calls)
        self.assertEqual(len(repair_calls), 1)
        self.assertEqual(routed[0], 'CI_FAILED')

    def test_another_shard_timed_out_opens_repair(self):
        run = _make_run()
        jobs = [
            _make_job('select', conclusion='success', job_id=500),
            _make_job('shards (1/3)', conclusion='success', runner_name='mac-runner-1', job_id=501),
            _make_job('shards (2/3)', conclusion='timed_out', runner_name='mac-runner-2', job_id=502),
            _make_job('shards (3/3)', conclusion='cancelled', runner_name='', steps=[], job_id=503),
            _make_mac_job(),
        ]
        github_get = _make_fake_github_get(jobs)

        self.assertIsNone(task_advance._mac_capacity_cancel(run, HEAD, github_get, NUMBER))

        repair_calls = []
        routed = _call_route(run, github_get, repair_calls)
        self.assertEqual(len(repair_calls), 1)
        self.assertEqual(routed[0], 'CI_FAILED')

    def test_cancelled_shard_with_runner_opens_repair(self):
        run = _make_run()
        jobs = [
            _make_job('select', conclusion='success', job_id=500),
            _make_job('shards (1/2)', conclusion='success', runner_name='mac-runner-1', job_id=501),
            _make_job('shards (2/2)', conclusion='cancelled', runner_name='mac-runner-2', steps=[], job_id=502),
            _make_mac_job(),
        ]
        github_get = _make_fake_github_get(jobs)

        self.assertIsNone(task_advance._mac_capacity_cancel(run, HEAD, github_get, NUMBER))

        repair_calls = []
        routed = _call_route(run, github_get, repair_calls)
        self.assertEqual(len(repair_calls), 1)
        self.assertEqual(routed[0], 'CI_FAILED')

    def test_cancelled_shard_with_steps_opens_repair(self):
        run = _make_run()
        jobs = [
            _make_job('select', conclusion='success', job_id=500),
            _make_job('shards (1/2)', conclusion='success', runner_name='mac-runner-1', job_id=501),
            _make_job(
                'shards (2/2)',
                conclusion='cancelled',
                runner_name='',
                steps=[{'name': 'Set up job', 'conclusion': 'success'}],
                job_id=502,
            ),
            _make_mac_job(),
        ]
        github_get = _make_fake_github_get(jobs)

        self.assertIsNone(task_advance._mac_capacity_cancel(run, HEAD, github_get, NUMBER))

        repair_calls = []
        routed = _call_route(run, github_get, repair_calls)
        self.assertEqual(len(repair_calls), 1)
        self.assertEqual(routed[0], 'CI_FAILED')


if __name__ == '__main__':
    unittest.main()
