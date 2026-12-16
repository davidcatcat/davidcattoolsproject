"""Unit tests for unread/unsettled Mac CI evidence waiting without opening a repair."""

from __future__ import annotations

import contextlib
from pathlib import Path
import sys
import types
import unittest
from unittest import mock

_ROOT = Path(__file__).resolve().parent.parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from llmtool import ci_profile, task_advance  # noqa: E402

HEAD = 'a' * 40
NUMBER = 17
TASK_ID = '1' * 32
WORKFLOW_RUN_ID = 101
JOB_ID = 202
CHECK_RUN_ID = 303
DETAILS_URL = f'https://example.test/actions/runs/{WORKFLOW_RUN_ID}/job/{JOB_ID}'
DEFAULTS = ci_profile.default_profile()
MAC_CHECK = DEFAULTS.macos_check
MAC_WORKFLOW = f'.github/workflows/{DEFAULTS.macos_workflow_file}'


class _DummyStore:
    def __init__(self, record):
        self.record = record

    def get(self, _task_id):
        return self.record

    def task_ids(self):
        return [self.record['task_id']]


def _make_check_run(*, conclusion='failure'):
    return {
        'id': CHECK_RUN_ID,
        'name': MAC_CHECK,
        'status': 'completed',
        'conclusion': conclusion,
        'head_sha': HEAD,
        'details_url': DETAILS_URL,
        'output': {'summary': ''},
    }


def _make_job(name, conclusion='success', *, status='completed', steps=None, head=HEAD, job_id=JOB_ID):
    job = {
        'id': job_id,
        'name': name,
        'status': status,
        'conclusion': conclusion,
        'head_sha': head,
    }
    if steps is not None:
        job['steps'] = steps
    return job


def _make_github_get(*, files=None, workflow_run=None, jobs_payload=None, check_run=None):
    if check_run is None:
        check_run = _make_check_run()
    if files is None:
        files = [{'filename': 'tools/llmtool/llmtool/task_advance.py'}]
    if workflow_run is None:
        workflow_run = {'head_sha': HEAD, 'path': MAC_WORKFLOW, 'status': 'completed'}
    if jobs_payload is None:
        jobs = [
            _make_job('select', conclusion='cancelled', job_id=500),
            _make_job('shards (1/2)', conclusion='skipped', job_id=501),
            _make_job(
                MAC_CHECK,
                conclusion='failure',
                steps=[{'name': 'Shard results', 'conclusion': 'failure'}],
            ),
        ]
        jobs_payload = {'total_count': len(jobs), 'jobs': jobs}

    def github_get(path):
        if path == f'pulls/{NUMBER}':
            return {
                'number': NUMBER,
                'state': 'open',
                'merged': False,
                'mergeable': True,
                'head': {'sha': HEAD},
            }
        if path == f'commits/{HEAD}/check-runs?per_page=100':
            return {'total_count': 1, 'check_runs': [check_run]}
        if path == f'check-runs/{CHECK_RUN_ID}':
            return check_run
        if path == f'pulls/{NUMBER}/files?per_page=100':
            if isinstance(files, Exception):
                raise files
            return files
        if path == f'actions/runs/{WORKFLOW_RUN_ID}':
            if isinstance(workflow_run, Exception):
                raise workflow_run
            return workflow_run
        if path == f'actions/runs/{WORKFLOW_RUN_ID}/jobs?per_page=100':
            if isinstance(jobs_payload, Exception):
                raise jobs_payload
            return jobs_payload
        raise AssertionError(f'Unexpected github_get path: {path}')

    return github_get


def _advance_merge(github_get, *, record=None):
    if record is None:
        record = {
            'task_id': TASK_ID,
            'run_id': '2' * 32,
            'developer': {
                'state': 'DEVELOPER_RESPONDED',
                'provider_profile': 'custom',
                'read_paths': ['tools/llmtool/llmtool/task_advance.py'],
                'write_paths': ['tools/llmtool/llmtool/task_advance.py'],
            },
            'completion': {'executor_task_id': 'exec-1'},
            'review_repair_claims': [],
            'completion_events': [],
        }
    store = _DummyStore(record)
    d6 = {
        'task_id': 'exec-1',
        'result_head': HEAD,
        'recorded_result_head': HEAD,
        'dirty': False,
        'root': '/synthetic/worktree',
        'branch': 'task/test',
    }
    repair_calls = []
    gh = lambda *_args: types.SimpleNamespace(returncode=0, stdout='', stderr='')
    with contextlib.ExitStack() as stack:
        stack.enter_context(mock.patch.object(task_advance, '_d6_snapshot', return_value=d6))
        stack.enter_context(mock.patch.object(task_advance, '_review_outcomes', return_value=[]))
        stack.enter_context(mock.patch.object(task_advance, '_merged_review_target', return_value=None))
        stack.enter_context(
            mock.patch.object(
                task_advance,
                '_merge_once',
                return_value={'step': 'MERGE_REFUSED', 'codes': ['MERGE_CHECKS_NOT_GREEN'], 'result': None},
            )
        )
        result = task_advance.advance(
            task_id=TASK_ID,
            store=store,
            pr_number=NUMBER,
            merge=True,
            github_get=github_get,
            repair_review_call=lambda **kw: repair_calls.append(kw) or {'repair': 'sent'},
            ci_job_log_fetch=lambda _job_id: None,
            publish_gh_runner=gh,
            merge_gh_runner=gh,
        )
    return result, repair_calls, record


def _advance_ordinary(github_get, *, record=None):
    if record is None:
        record = {
            'task_id': TASK_ID,
            'run_id': '2' * 32,
            'developer': {
                'state': 'DEVELOPER_RESPONDED',
                'provider_profile': 'custom',
                'read_paths': ['tools/llmtool/llmtool/task_advance.py'],
                'write_paths': ['tools/llmtool/llmtool/task_advance.py'],
            },
            'review_dispatch_claim': [
                {
                    'pr': NUMBER,
                    'head_sha': HEAD,
                    'version': 1,
                    'state': 'DISPATCHED',
                    'reviewer_task': 'reviewer-1',
                }
            ],
            'completion': {'executor_task_id': 'exec-1'},
            'review_repair_claims': [],
            'completion_events': [],
        }
    store = _DummyStore(record)
    d6 = {
        'task_id': 'exec-1',
        'result_head': HEAD,
        'recorded_result_head': HEAD,
        'dirty': False,
        'root': '/synthetic/worktree',
        'branch': 'task/test',
    }
    repair_calls = []
    gh = lambda *_args: types.SimpleNamespace(returncode=0, stdout='', stderr='')

    def complete(_args, *, store):
        store.record['completion'] = dict(
            store.record.get('completion') or {},
            missing_gates=['REQUIRED_CI_FAILED'],
        )
        return 1

    with contextlib.ExitStack() as stack:
        stack.enter_context(mock.patch.object(task_advance, '_d6_snapshot', return_value=d6))
        stack.enter_context(
            mock.patch.object(
                task_advance,
                '_review_outcomes',
                return_value=[
                    {
                        'source': 'REVIEWER',
                        'source_sha': HEAD,
                        'version': 1,
                        'outcome': 'REVIEW_PASS',
                    }
                ],
            )
        )
        stack.enter_context(mock.patch.object(task_advance, '_merged_review_target', return_value=None))
        result = task_advance.advance(
            task_id=TASK_ID,
            store=store,
            pr_number=NUMBER,
            merge=False,
            github_get=github_get,
            run_task_complete_call=complete,
            repair_review_call=lambda **kw: repair_calls.append(kw) or {'repair': 'sent'},
            ci_job_log_fetch=lambda _job_id: None,
            publish_gh_runner=gh,
            merge_gh_runner=gh,
        )
    return result, repair_calls, record


class TestMacEvidenceUnreadNoRepair(unittest.TestCase):
    def test_unread_or_unusable_sources_wait_without_repair(self):
        cases = (
            ('pr_files_error', {'files': RuntimeError('files read failed')}),
            ('pr_files_unusable', {'files': {'unexpected': True}}),
            ('workflow_run_error', {'workflow_run': RuntimeError('workflow run failed')}),
            ('workflow_run_unusable', {'workflow_run': 'not-a-dict'}),
            ('workflow_run_missing_fields', {'workflow_run': {'status': 'completed'}}),
            ('jobs_error', {'jobs_payload': RuntimeError('jobs read failed')}),
            ('jobs_unusable', {'jobs_payload': {'total_count': 'bad', 'jobs': []}}),
            (
                'jobs_count_mismatch',
                {
                    'jobs_payload': {
                        'total_count': 99,
                        'jobs': [_make_job('select', conclusion='cancelled', job_id=500)],
                    }
                },
            ),
            (
                'jobs_unsettled_live_while_run_completed',
                {
                    'workflow_run': {'head_sha': HEAD, 'path': MAC_WORKFLOW, 'status': 'completed'},
                    'jobs_payload': {
                        'total_count': 2,
                        'jobs': [
                            _make_job('select', conclusion='cancelled', job_id=500),
                            _make_job('shards (1/2)', conclusion=None, status='in_progress', job_id=501),
                        ],
                    },
                },
            ),
        )
        for name, kwargs in cases:
            with self.subTest(case=name):
                result, repair_calls, record = _advance_merge(_make_github_get(**kwargs))
                self.assertEqual(result['step'], 'WAITING_CI')
                self.assertEqual(result['codes'], [task_advance.MAC_CI_EVIDENCE_UNAVAILABLE])
                self.assertEqual(repair_calls, [])
                self.assertEqual(record['review_repair_claims'], [])

    def test_next_advance_reads_again_and_classifies_capacity_cancel(self):
        first_get = _make_github_get(jobs_payload=RuntimeError('transient error'))
        first_result, first_repairs, record = _advance_merge(first_get)
        self.assertEqual(first_result['step'], 'WAITING_CI')
        self.assertEqual(first_result['codes'], [task_advance.MAC_CI_EVIDENCE_UNAVAILABLE])
        self.assertEqual(first_repairs, [])
        self.assertEqual(record['review_repair_claims'], [])

        second_get = _make_github_get()
        second_result, second_repairs, _ = _advance_merge(second_get, record=record)
        self.assertEqual(second_result['step'], 'WAITING_ENV')
        self.assertEqual(second_result['codes'], ['CI_ENV_MAC_CAPACITY_CANCELLED'])
        self.assertEqual(second_repairs, [])

    def test_complete_non_capacity_failure_opens_repair(self):
        jobs = [
            _make_job('select', conclusion='success', job_id=500),
            _make_job('shards (1/2)', conclusion='failure', job_id=501),
            _make_job(
                MAC_CHECK,
                conclusion='failure',
                steps=[{'name': 'Shard results', 'conclusion': 'failure'}],
            ),
        ]
        github_get = _make_github_get(jobs_payload={'total_count': len(jobs), 'jobs': jobs})
        result, repair_calls, _ = _advance_merge(github_get)
        self.assertEqual(result['step'], 'CI_FAILED')
        self.assertEqual(len(repair_calls), 1)

    def test_trust_refusals_keep_ordinary_routing_and_open_repair(self):
        cases = (
            ('pr_changes_workflow', {'files': [{'filename': MAC_WORKFLOW}]}),
            ('workflow_run_wrong_head', {'workflow_run': {'head_sha': 'b' * 40, 'path': MAC_WORKFLOW}}),
            (
                'workflow_run_wrong_path',
                {'workflow_run': {'head_sha': HEAD, 'path': '.github/workflows/other.yml'}},
            ),
            (
                'job_identity_mismatch',
                {
                    'jobs_payload': {
                        'total_count': 2,
                        'jobs': [
                            _make_job('select', conclusion='cancelled', job_id=500),
                            _make_job(
                                MAC_CHECK,
                                conclusion='failure',
                                job_id=999,
                                steps=[{'name': 'Shard results', 'conclusion': 'failure'}],
                            ),
                        ],
                    }
                },
            ),
        )
        for name, kwargs in cases:
            with self.subTest(case=name):
                result, repair_calls, _ = _advance_merge(_make_github_get(**kwargs))
                self.assertEqual(result['step'], 'CI_FAILED')
                self.assertEqual(len(repair_calls), 1)


class TestMacEvidenceUnreadOrdinaryAdvanceNoRepair(unittest.TestCase):
    def test_unread_or_unusable_sources_wait_without_repair(self):
        cases = (
            ('pr_files_error', {'files': RuntimeError('files read failed')}),
            ('pr_files_unusable', {'files': {'unexpected': True}}),
            ('workflow_run_error', {'workflow_run': RuntimeError('workflow run failed')}),
            ('workflow_run_unusable', {'workflow_run': 'not-a-dict'}),
            ('workflow_run_missing_fields', {'workflow_run': {'status': 'completed'}}),
            ('jobs_error', {'jobs_payload': RuntimeError('jobs read failed')}),
            ('jobs_unusable', {'jobs_payload': {'total_count': 'bad', 'jobs': []}}),
            (
                'jobs_count_mismatch',
                {
                    'jobs_payload': {
                        'total_count': 99,
                        'jobs': [_make_job('select', conclusion='cancelled', job_id=500)],
                    }
                },
            ),
            (
                'jobs_unsettled_live_while_run_completed',
                {
                    'workflow_run': {'head_sha': HEAD, 'path': MAC_WORKFLOW, 'status': 'completed'},
                    'jobs_payload': {
                        'total_count': 2,
                        'jobs': [
                            _make_job('select', conclusion='cancelled', job_id=500),
                            _make_job('shards (1/2)', conclusion=None, status='in_progress', job_id=501),
                        ],
                    },
                },
            ),
        )
        for name, kwargs in cases:
            with self.subTest(case=name):
                result, repair_calls, record = _advance_ordinary(_make_github_get(**kwargs))
                self.assertEqual(result['step'], 'WAITING_CI')
                self.assertEqual(result['codes'], [task_advance.MAC_CI_EVIDENCE_UNAVAILABLE])
                self.assertEqual(repair_calls, [])
                self.assertEqual(record['review_repair_claims'], [])

    def test_next_advance_reads_again_and_classifies_capacity_cancel(self):
        first_get = _make_github_get(jobs_payload=RuntimeError('transient error'))
        first_result, first_repairs, record = _advance_ordinary(first_get)
        self.assertEqual(first_result['step'], 'WAITING_CI')
        self.assertEqual(first_result['codes'], [task_advance.MAC_CI_EVIDENCE_UNAVAILABLE])
        self.assertEqual(first_repairs, [])
        self.assertEqual(record['review_repair_claims'], [])

        second_get = _make_github_get()
        second_result, second_repairs, _ = _advance_ordinary(second_get, record=record)
        self.assertEqual(second_result['step'], 'WAITING_ENV')
        self.assertEqual(second_result['codes'], ['CI_ENV_MAC_CAPACITY_CANCELLED'])
        self.assertEqual(second_repairs, [])

    def test_complete_non_capacity_failure_opens_repair(self):
        jobs = [
            _make_job('select', conclusion='success', job_id=500),
            _make_job('shards (1/2)', conclusion='failure', job_id=501),
            _make_job(
                MAC_CHECK,
                conclusion='failure',
                steps=[{'name': 'Shard results', 'conclusion': 'failure'}],
            ),
        ]
        github_get = _make_github_get(jobs_payload={'total_count': len(jobs), 'jobs': jobs})
        result, repair_calls, _ = _advance_ordinary(github_get)
        self.assertEqual(result['step'], 'CI_FAILED')
        self.assertEqual(len(repair_calls), 1)

    def test_trust_refusals_keep_ordinary_routing_and_open_repair(self):
        cases = (
            ('pr_changes_workflow', {'files': [{'filename': MAC_WORKFLOW}]}),
            ('workflow_run_wrong_head', {'workflow_run': {'head_sha': 'b' * 40, 'path': MAC_WORKFLOW}}),
            (
                'workflow_run_wrong_path',
                {'workflow_run': {'head_sha': HEAD, 'path': '.github/workflows/other.yml'}},
            ),
            (
                'job_identity_mismatch',
                {
                    'jobs_payload': {
                        'total_count': 2,
                        'jobs': [
                            _make_job('select', conclusion='cancelled', job_id=500),
                            _make_job(
                                MAC_CHECK,
                                conclusion='failure',
                                job_id=999,
                                steps=[{'name': 'Shard results', 'conclusion': 'failure'}],
                            ),
                        ],
                    }
                },
            ),
        )
        for name, kwargs in cases:
            with self.subTest(case=name):
                result, repair_calls, _ = _advance_ordinary(_make_github_get(**kwargs))
                self.assertEqual(result['step'], 'CI_FAILED')
                self.assertEqual(len(repair_calls), 1)


if __name__ == '__main__':
    unittest.main()
