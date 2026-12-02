"""#3218: task_advance overlap gate uses shard job logs when aggregate output is null."""

import copy
import hashlib
import unittest
from unittest.mock import Mock, patch

from llmtool import ci_failure_overlap
from llmtool import task_advance
from llmtool.task_store import _json_bytes


HEAD = 'a' * 40
NUMBER = 3218
TASK_ID = '1' * 32
LINUX_CHECK = 'check (Linux 3.14)'
WORKFLOW_RUN_ID = 5001
AGGREGATE_JOB_ID = 77
SHARD_JOB_ID = 88


def _remote_pass_receipt(record, modules):
    receipt = {
        'task_id': record['task_id'],
        'run_id': record['run_id'],
        'executor_task': 'executor-1',
        'source_sha': HEAD,
        'result': 'PASS',
        'modules': list(modules),
        'ran_total': 1,
        'elapsed_s': 0.01,
        'final': ['OK'],
        'failures': [],
    }
    receipt['receipt_digest'] = hashlib.sha256(_json_bytes(receipt)).hexdigest()
    return receipt


def _base_record(*, modules=('test_task_store',)):
    record = {
        'task_id': TASK_ID,
        'run_id': '2' * 32,
        'developer': {'state': 'DEVELOPER_RESPONDED', 'provider_profile': 'custom'},
        'completion': {
            'executor_task_id': 'executor-1',
            'state': 'WAITING_REVIEW',
            'evidence': {'result': {'result_head': HEAD}},
        },
        'review_dispatch_claim': [],
        'review_repair_claims': [],
        'completion_events': [],
        'remote_test_outcomes': [],
    }
    record['remote_test_receipts'] = [_remote_pass_receipt(record, modules)]
    return record


def _d6_snapshot():
    return {
        'root': '/repo/task',
        'task_id': 'executor-1',
        'result_head': HEAD,
        'recorded_result_head': HEAD,
        'registered_result_head': HEAD,
        'dirty': False,
        'state': 'CLEAN',
    }


class _FakeStore:
    def __init__(self, record):
        self.record = record

    def get(self, _task_id):
        return copy.deepcopy(self.record)

    def task_ids(self):
        return [self.record['task_id']]


def _sharded_failed_run(*, output=None):
    return {
        'id': AGGREGATE_JOB_ID,
        'name': LINUX_CHECK,
        'head_sha': HEAD,
        'status': 'completed',
        'conclusion': 'failure',
        'details_url': f'https://github.com/owner/repo/actions/runs/{WORKFLOW_RUN_ID}/job/{AGGREGATE_JOB_ID}',
        'output': output,
    }


def _make_github(files, check_run, *, shard_jobs=None):
    if shard_jobs is None:
        shard_jobs = [
            {
                'id': AGGREGATE_JOB_ID,
                'run_id': WORKFLOW_RUN_ID,
                'run_attempt': 1,
                'head_sha': HEAD,
                'name': LINUX_CHECK,
                'status': 'completed',
                'conclusion': 'failure',
            },
            {
                'id': SHARD_JOB_ID,
                'run_id': WORKFLOW_RUN_ID,
                'run_attempt': 1,
                'head_sha': HEAD,
                'name': 'linux shard 1/3 (3.14)',
                'status': 'completed',
                'conclusion': 'failure',
            },
        ]

    def get(path):
        if path == f'pulls/{NUMBER}':
            return {
                'number': NUMBER,
                'head': {'sha': HEAD},
                'state': 'open',
                'merged': False,
                'changed_files': len(files),
            }
        if path == f'pulls/{NUMBER}/files?per_page=100':
            return files
        if path == f'commits/{HEAD}/check-runs?per_page=100':
            return {'total_count': 1, 'check_runs': [check_run]}
        if path == f'check-runs/{AGGREGATE_JOB_ID}':
            return check_run
        if path == f'actions/runs/{WORKFLOW_RUN_ID}/jobs?per_page=100':
            return {'total_count': len(shard_jobs), 'jobs': shard_jobs}
        return []

    return get


class CiOverlapShardTests(unittest.TestCase):
    def _advance(self, record, github_get, job_log_fetch):
        repair = Mock(return_value={'repair_task_id': '3' * 32, 'state': 'DISPATCHED'})
        dispatch = Mock(return_value={'state': 'DISPATCHED'})
        with patch.object(task_advance, '_d6_snapshot', return_value=_d6_snapshot()):
            result = task_advance.advance(
                task_id=TASK_ID,
                store=_FakeStore(record),
                pr_number=NUMBER,
                github_get=github_get,
                dispatch_review_call=dispatch,
                repair_review_call=repair,
                job_log_fetch=job_log_fetch,
            )
        return result, repair, dispatch

    def test_null_output_shard_log_no_overlap_waits_without_repair_claim(self):
        files = [
            {'filename': 'tools/llmtool/llmtool/task_store.py', 'status': 'modified'},
            {'filename': 'tools/llmtool/tests/test_task_store.py', 'status': 'modified'},
        ]
        run = _sharded_failed_run(output=None)
        log = (
            '2026-12-02T00:00:00.0000000Z '
            'FAIL: test_unrelated (test_llmtool_monitor.MonitorTests)\n'
            '2026-12-02T00:00:01.0000000Z AssertionError\n'
        )
        record = _base_record()
        result, repair, dispatch = self._advance(
            record, _make_github(files, run), lambda job_id: log if job_id == SHARD_JOB_ID else None)

        self.assertEqual(result['step'], 'WAITING_ENV')
        self.assertEqual(result['codes'], ['CI_FAILURE_OUTSIDE_PR_SCOPE'])
        self.assertEqual(result['result']['failing_modules'], ['test_llmtool_monitor'])
        self.assertEqual(record['review_repair_claims'], [])
        repair.assert_not_called()
        dispatch.assert_not_called()

    def test_null_output_shard_log_overlap_reaches_counted_repair(self):
        files = [{'filename': 'tools/llmtool/llmtool/task_store.py', 'status': 'modified'}]
        run = _sharded_failed_run(output={'title': None, 'summary': None, 'text': None})
        log = (
            '2026-12-02T00:00:00.0000000Z '
            'FAIL: test_save (test_task_store.TaskStoreTests)\n'
            '2026-12-02T00:00:01.0000000Z AssertionError\n'
        )
        result, repair, dispatch = self._advance(
            _base_record(), _make_github(files, run),
            lambda job_id: log if job_id == SHARD_JOB_ID else None)

        self.assertEqual(result['step'], 'CI_FAILED')
        self.assertEqual(result['codes'], [])
        repair.assert_called_once()
        self.assertEqual(repair.call_args.kwargs['ci_failure']['job_id'], SHARD_JOB_ID)
        dispatch.assert_not_called()

    def test_aggregate_output_present_skips_shard_log_fetch(self):
        files = [{'filename': 'tools/llmtool/llmtool/task_store.py', 'status': 'modified'}]
        run = _sharded_failed_run(
            output={'title': 'Linux CI failure',
                    'summary': 'FAIL: test_unrelated (test_llmtool_monitor.MonitorTests)\nAssertionError'})
        log_fetch = Mock(return_value=None)
        result, repair, dispatch = self._advance(
            _base_record(), _make_github(files, run), log_fetch)

        self.assertEqual(result['step'], 'WAITING_ENV')
        self.assertEqual(result['codes'], ['CI_FAILURE_OUTSIDE_PR_SCOPE'])
        self.assertEqual(result['result']['failing_modules'], ['test_llmtool_monitor'])
        log_fetch.assert_not_called()
        repair.assert_not_called()
        dispatch.assert_not_called()

    def test_neither_source_names_module_stays_unknown(self):
        files = [{'filename': 'tools/llmtool/llmtool/task_store.py', 'status': 'modified'}]
        run = _sharded_failed_run(output=None)
        log = '2026-12-02T00:00:00.0000000Z FAIL: test_example\nAssertionError\n'
        github_get = _make_github(files, run)
        status, modules = task_advance._ci_failure_overlap_status(
            run, _base_record(), NUMBER, github_get,
            shard_job_ids=[SHARD_JOB_ID],
            job_log_fetch=lambda job_id: log if job_id == SHARD_JOB_ID else None)
        self.assertEqual(status, ci_failure_overlap.UNKNOWN)
        self.assertEqual(modules, [])

        result, repair, dispatch = self._advance(
            _base_record(), github_get, lambda job_id: log if job_id == SHARD_JOB_ID else None)
        self.assertEqual(result['step'], 'CI_FAILED')
        self.assertEqual(result['codes'], [])
        repair.assert_called_once()
        dispatch.assert_not_called()

    def test_shard_log_fetched_once_and_skips_unreadable_first_shard(self):
        files = [{'filename': 'tools/llmtool/llmtool/task_store.py', 'status': 'modified'}]
        run = _sharded_failed_run(output=None)
        second_shard_id = SHARD_JOB_ID + 1
        shard_jobs = [
            {
                'id': AGGREGATE_JOB_ID,
                'run_id': WORKFLOW_RUN_ID,
                'run_attempt': 1,
                'head_sha': HEAD,
                'name': LINUX_CHECK,
                'status': 'completed',
                'conclusion': 'failure',
            },
            {
                'id': SHARD_JOB_ID,
                'run_id': WORKFLOW_RUN_ID,
                'run_attempt': 1,
                'head_sha': HEAD,
                'name': 'linux shard 1/3 (3.14)',
                'status': 'completed',
                'conclusion': 'failure',
            },
            {
                'id': second_shard_id,
                'run_id': WORKFLOW_RUN_ID,
                'run_attempt': 1,
                'head_sha': HEAD,
                'name': 'linux shard 2/3 (3.14)',
                'status': 'completed',
                'conclusion': 'failure',
            },
        ]
        log = (
            '2026-12-02T00:00:00.0000000Z '
            'FAIL: test_save (test_task_store.TaskStoreTests)\n'
            '2026-12-02T00:00:01.0000000Z AssertionError\n'
        )
        fetched = []

        def fetch(job_id):
            fetched.append(job_id)
            return log if job_id == second_shard_id else None

        result, repair, dispatch = self._advance(
            _base_record(), _make_github(files, run, shard_jobs=shard_jobs), fetch)

        self.assertEqual(result['step'], 'CI_FAILED')
        self.assertEqual(result['codes'], [])
        self.assertEqual(fetched, [SHARD_JOB_ID, second_shard_id])
        repair.assert_called_once()
        self.assertEqual(repair.call_args.kwargs['ci_failure']['job_id'], second_shard_id)
        dispatch.assert_not_called()


if __name__ == '__main__':
    unittest.main()
