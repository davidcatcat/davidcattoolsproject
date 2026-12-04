"""#3490, #3494: permanent WAITING_EXECUTOR completion refusals stop task_drive.

All Task records, GitHub reads and completion calls here are synthetic: no
real tests, Git writes or network calls happen.
"""

import contextlib
import copy
import unittest
from unittest.mock import patch

from llmtool import task_advance
from llmtool import task_drive


TASK = '1' * 32
HEAD = 'a' * 40
PR_NUMBER = 17

_code_tree_patch = None


def setUpModule():
    global _code_tree_patch
    _code_tree_patch = patch('llmtool.source_freshness.code_tree', return_value='d' * 64)
    _code_tree_patch.start()


def tearDownModule():
    global _code_tree_patch
    if _code_tree_patch is not None:
        _code_tree_patch.stop()


def _quota_ok():
    return {
        'core': {'remaining': 5000, 'reset': 1700000100},
        'graphql': {'remaining': 5000, 'reset': 1700000200},
    }


def _d6():
    return {
        'root': '/repo/task',
        'common_dir': '/repo/.git',
        'branch': 'feat/task',
        'task_id': 'executor-1',
        'result_head': HEAD,
        'recorded_result_head': HEAD,
        'registered_result_head': HEAD,
        'dirty': False,
        'state': 'CLEAN',
    }


def _base_record():
    return {
        'task_id': TASK,
        'run_id': '2' * 32,
        'record_sha256': 'f' * 64,
        'developer': {'state': 'DEVELOPER_RESPONDED'},
        'completion': {
            'executor_task_id': 'executor-1',
            'state': 'WAITING_REVIEW',
            'evidence': {'result': {'result_head': HEAD}},
        },
        'review_dispatch_claim': [{
            'pr': PR_NUMBER,
            'head_sha': HEAD,
            'version': 1,
            'state': 'COMPLETED',
            'review_result': {'verdict': 'PASS'},
        }],
        'review_repair_claims': [],
        'completion_events': [{
            'event_id': '4' * 32,
            'source': 'REVIEWER',
            'source_sha': HEAD,
            'version': 1,
            'outcome': 'REVIEW_PASS',
        }],
        'remote_test_outcomes': [{
            'result': 'ADMISSION_DENIED',
            'code': 'MODULE_NOT_ADMITTED',
            'executor_task': 'executor-1',
            'sha': HEAD,
            'modules': [],
        }],
        'published_pr': {'pr': PR_NUMBER, 'head_sha': HEAD},
    }


class _StubStore:
    def __init__(self, record=None):
        self.record = copy.deepcopy(_base_record() if record is None else record)

    def get(self, task_id):
        if task_id != self.record['task_id']:
            raise KeyError(task_id)
        return self.record

    def advance_lease(self, _task_id):
        return contextlib.nullcontext()

    def check_external_action(self, _task_id):
        return None


def _github_get(path):
    if path == f'pulls/{PR_NUMBER}':
        return {
            'number': PR_NUMBER,
            'head': {'sha': HEAD},
            'state': 'open',
            'merged': False,
            'mergeable': True,
            'labels': [],
        }
    if path == f'pulls/{PR_NUMBER}/files?per_page=100':
        return [{'filename': 'tools/llmtool/llmtool/task_drive.py'}]
    if path == f'commits/{HEAD}/check-runs?per_page=100':
        return {
            'total_count': 1,
            'check_runs': [{
                'id': 1,
                'name': 'check (Linux 3.14)',
                'head_sha': HEAD,
                'status': 'completed',
                'conclusion': 'success',
            }],
        }
    if path == 'branches/main':
        return {'commit': {'sha': 'e' * 40}}
    if path.startswith('compare/'):
        return {'status': 'ahead'}
    return []


class TaskDrivePermanentStopTests(unittest.TestCase):
    def adapter(self, results):
        calls = []

        def advance(**kwargs):
            calls.append(kwargs)
            return results.pop(0)

        return advance, calls

    def test_permanent_executor_codes_name_each_refusal_with_reason(self):
        for code in ('DEVELOPER_ARTIFACT_CHAIN_INVALID', 'TEST_FAILED'):
            with self.subTest(code=code):
                reason = task_drive._PERMANENT_EXECUTOR_CODES.get(code)
                self.assertIsInstance(reason, str)
                self.assertTrue(reason.strip())

    def test_permanent_completion_refusals_stop_after_one_step(self):
        for code in ('DEVELOPER_ARTIFACT_CHAIN_INVALID', 'TEST_FAILED'):
            with self.subTest(code=code):
                pauses = []
                advance, calls = self.adapter([
                    {'task_id': 't', 'step': 'WAITING_EXECUTOR', 'codes': [code]},
                    {'task_id': 't', 'step': 'MERGED', 'codes': []},
                ])
                result = task_drive.drive(
                    task_id='t',
                    merge=True,
                    max_steps=5,
                    poll_seconds=1,
                    advance_call=advance,
                    quota_read=lambda: self.fail('permanent stop must not check quota'),
                    sleep=pauses.append,
                )
                self.assertEqual(result['step'], 'WAITING_EXECUTOR')
                self.assertEqual(result['codes'], [code])
                self.assertEqual(result['steps'], 1)
                self.assertEqual(len(calls), 1)
                self.assertEqual(pauses, [])

    def test_advance_completion_refusal_stops_drive_and_allows_by_hand_retry(self):
        for code in ('DEVELOPER_ARTIFACT_CHAIN_INVALID', 'TEST_FAILED'):
            with self.subTest(code=code):
                store = _StubStore()
                complete_calls = []

                def complete(_args, *, store, code=code):
                    complete_calls.append(code)
                    store.record['completion']['state'] = 'WAITING_EXECUTOR'
                    store.record['completion']['missing_gates'] = [code]
                    return 1

                runner = lambda _root, _args: type('R', (), {'returncode': 0, 'stdout': b''})()
                with patch.object(task_advance, '_d6_snapshot', return_value=_d6()), \
                        patch.object(task_advance, '_review_outcomes', return_value=[]), \
                        patch.object(task_advance, '_pr_changed_test_modules',
                                     return_value=((), None)):
                    single = task_advance.advance(
                        task_id=TASK,
                        store=store,
                        pr_number=PR_NUMBER,
                        github_get=_github_get,
                        run_task_complete_call=complete,
                        publish_git_runner=runner,
                        publish_gh_runner=runner,
                        merge_gh_runner=runner,
                        dispatch_review_call=lambda **_kwargs: {'state': 'DISPATCHED'},
                    )
                    self.assertEqual(single['step'], 'WAITING_EXECUTOR')
                    self.assertEqual(single['codes'], [code])
                    self.assertEqual(len(complete_calls), 1)

                    driven = task_drive.drive(
                        task_id=TASK,
                        store=store,
                        pr_number=PR_NUMBER,
                        max_steps=5,
                        poll_seconds=0,
                        github_get=_github_get,
                        run_task_complete_call=complete,
                        publish_git_runner=runner,
                        publish_gh_runner=runner,
                        merge_gh_runner=runner,
                        dispatch_review_call=lambda **_kwargs: {'state': 'DISPATCHED'},
                        quota_read=_quota_ok,
                        sleep=lambda _seconds: self.fail('permanent stop must not sleep'),
                    )
                    self.assertEqual(driven['step'], 'WAITING_EXECUTOR')
                    self.assertEqual(driven['codes'], [code])
                    self.assertEqual(driven['steps'], 1)
                    self.assertEqual(len(complete_calls), 2)

                    # A by-hand advance still retries the completion step.
                    retried = task_advance.advance(
                        task_id=TASK,
                        store=store,
                        pr_number=PR_NUMBER,
                        github_get=_github_get,
                        run_task_complete_call=complete,
                        publish_git_runner=runner,
                        publish_gh_runner=runner,
                        merge_gh_runner=runner,
                        dispatch_review_call=lambda **_kwargs: {'state': 'DISPATCHED'},
                    )
                    self.assertEqual(retried['step'], 'WAITING_EXECUTOR')
                    self.assertEqual(retried['codes'], [code])
                    self.assertEqual(len(complete_calls), 3)

    def test_waiting_executor_without_permanent_code_still_waits(self):
        for codes in ([], ['WAITING_EXECUTOR'], ['REMOTE_TEST_MISSING']):
            with self.subTest(codes=codes):
                pauses = []
                advance, calls = self.adapter([
                    {'task_id': 't', 'step': 'WAITING_EXECUTOR', 'codes': list(codes)},
                    {'task_id': 't', 'step': 'READY_FOR_INTEGRATION', 'codes': []},
                ])
                result = task_drive.drive(
                    task_id='t',
                    max_steps=5,
                    poll_seconds=1,
                    advance_call=advance,
                    quota_read=_quota_ok,
                    sleep=pauses.append,
                )
                self.assertEqual(result['step'], 'READY_FOR_INTEGRATION')
                self.assertEqual(result['steps'], 1)
                self.assertEqual(len(calls), 2)
                self.assertEqual(pauses, [1])

    def test_ci_gate_still_waits(self):
        for codes in (['WAITING_CI'], ['REQUIRED_CI_PENDING'], ['CI_WORKFLOW_JOBS_INVALID']):
            with self.subTest(codes=codes):
                pauses = []
                advance, calls = self.adapter([
                    {'task_id': 't', 'step': 'WAITING_CI', 'codes': list(codes)},
                    {'task_id': 't', 'step': 'READY_FOR_INTEGRATION', 'codes': []},
                ])
                result = task_drive.drive(
                    task_id='t',
                    max_steps=5,
                    poll_seconds=2,
                    advance_call=advance,
                    quota_read=_quota_ok,
                    sleep=pauses.append,
                )
                self.assertEqual(result['step'], 'READY_FOR_INTEGRATION')
                self.assertEqual(result['steps'], 1)
                self.assertEqual(len(calls), 2)
                self.assertEqual(pauses, [2])


if __name__ == '__main__':
    unittest.main()
