"""#4378: an abandoned repair Task with no outcome derives UNAVAILABLE."""

import hashlib
import unittest
from unittest.mock import patch

from llmtool import lineage_counts, task_advance
from llmtool.task_store import _json_bytes

HEAD = 'a' * 40
TASK_ID = '1' * 32
RUN_ID = '2' * 32
REPAIR_TASK_ID = '3' * 32
PR = {'number': 17, 'head': {'sha': HEAD}, 'merged': False}
ABANDONMENT = {
    'reason': 'start cut from outside',
    'abandoned_at': '2026-12-16T00:00:00Z',
    'pm_session_id': 'pm-test-4378',
}

_code_tree_patch = None


def setUpModule():
    global _code_tree_patch
    _code_tree_patch = patch('llmtool.source_freshness.code_tree', return_value='d' * 64)
    _code_tree_patch.start()


def tearDownModule():
    global _code_tree_patch
    if _code_tree_patch is not None:
        _code_tree_patch.stop()


def d6():
    return {
        'root': '/repo/task',
        'task_id': 'executor-1',
        'result_head': HEAD,
        'recorded_result_head': HEAD,
        'registered_result_head': HEAD,
        'dirty': False,
    }


def remote_fail_receipt():
    receipt = {
        'task_id': TASK_ID,
        'run_id': RUN_ID,
        'executor_task': 'executor-1',
        'source_sha': HEAD,
        'result': 'FAIL',
        'modules': ['test_task_advance'],
        'ran_total': 1,
        'elapsed_s': 0.01,
        'failure_excerpt': 'FAIL: test_example',
    }
    receipt['receipt_digest'] = hashlib.sha256(_json_bytes(receipt)).hexdigest()
    return receipt


def repair_claim(*, family='pr-17', comment_id=9, repair_task_id=REPAIR_TASK_ID):
    return {
        'executor_task': 'executor-1',
        'pr': 17,
        'head_sha': HEAD,
        'version': 1,
        'attempt': 1,
        'family': family,
        'state': 'DISPATCHED',
        'repair_task_id': repair_task_id,
        'comment_id': comment_id,
        'packet_sha256': 'f' * 64,
        'claimed_at': '2026-12-16T00:00:00Z',
    }


def original_test_repair_record():
    return {
        'task_id': TASK_ID,
        'run_id': RUN_ID,
        'developer': {'state': 'DEVELOPER_RESPONDED'},
        'completion': {
            'executor_task_id': 'executor-1',
            'state': 'WAITING_REVIEW',
            'evidence': {'result': {'result_head': HEAD}},
        },
        'review_dispatch_claim': [],
        'review_repair_claims': [repair_claim(family='pr-17-ec2', comment_id=None)],
        'completion_events': [],
        'remote_test_receipts': [remote_fail_receipt()],
    }


def original_review_repair_record():
    return {
        'task_id': TASK_ID,
        'run_id': RUN_ID,
        'developer': {'state': 'DEVELOPER_RESPONDED'},
        'completion': {
            'executor_task_id': 'executor-1',
            'state': 'WAITING_REVIEW',
            'evidence': {'result': {'result_head': HEAD}},
        },
        'review_dispatch_claim': [
            {'pr': 17, 'head_sha': HEAD, 'version': 1, 'state': 'DISPATCHED'}
        ],
        'review_repair_claims': [repair_claim(family='pr-17', comment_id=9)],
        'completion_events': [
            {'source': 'REVIEWER', 'source_sha': HEAD, 'version': 1, 'outcome': 'REVIEW_FAIL'}
        ],
        'remote_test_outcomes': [{
            'result': 'ADMISSION_DENIED',
            'code': 'MODULE_NOT_ADMITTED',
            'executor_task': 'executor-1',
            'sha': HEAD,
            'modules': [],
        }],
    }


def agy_quota_retry_pending_record():
    return {
        'task_id': REPAIR_TASK_ID,
        'state': 'PM_RESPONDED',
        'developer': {
            'provider_profile': 'agy',
            'state': 'DEVELOPER_PENDING',
            'assignment_id': '4' * 32,
            'source_sha': HEAD,
            'error_code': 'AGY_QUOTA_EXHAUSTED',
            'artifact': None,
            'artifact_sha256': None,
            'usage': None,
            'progress': {
                'state': 'QUOTA_EXHAUSTED',
                'head_sha': HEAD,
                'changed_files': [],
                'unfinished_checks': [],
                'session_id': 'agy-session-1',
            },
            'execution': {
                'status': 'BLOCKED',
                'native_session_id': None,
                'process_exit_code': None,
                'stdout_sha256': None,
                'cleanup_status': 'CONFIRMED',
            },
        },
    }


class _Store:
    def __init__(self, *records):
        self.records = {record['task_id']: record for record in records}

    def get(self, task_id):
        return self.records[task_id]

    def task_ids(self):
        return sorted(self.records)


class AbandonedRepairStateTests(unittest.TestCase):
    def test_abandoned_pending_or_dispatching_repair_derives_unavailable(self):
        cases = (
            ('pm_pending', {'task_id': REPAIR_TASK_ID, 'state': 'PM_PENDING'}, 'PENDING'),
            ('developer_pending_claude', {
                'task_id': REPAIR_TASK_ID,
                'state': 'PM_RESPONDED',
                'developer': {'provider_profile': 'claude', 'state': 'DEVELOPER_PENDING'},
            }, 'PENDING'),
            ('developer_dispatching_claude', {
                'task_id': REPAIR_TASK_ID,
                'state': 'PM_RESPONDED',
                'developer': {'provider_profile': 'claude', 'state': 'DEVELOPER_DISPATCHING'},
            }, 'RUNNING'),
            ('developer_dispatching_agy_launched', {
                'task_id': REPAIR_TASK_ID,
                'state': 'PM_RESPONDED',
                'developer': {
                    'provider_profile': 'agy',
                    'state': 'DEVELOPER_DISPATCHING',
                    'dispatch_boundary': 'LAUNCHED',
                },
            }, 'RUNNING'),
            ('agy_quota_retry_pending', agy_quota_retry_pending_record(), 'PENDING'),
        )
        for name, base, non_abandoned_state in cases:
            with self.subTest(case=name):
                self.assertEqual(task_advance.derive_repair_state(base), non_abandoned_state)
                self.assertEqual(task_advance.derive_advance_repair_state(base), non_abandoned_state)
                abandoned = dict(base, abandonment=ABANDONMENT)
                self.assertEqual(task_advance.derive_repair_state(abandoned), 'UNAVAILABLE')
                self.assertEqual(task_advance.derive_advance_repair_state(abandoned), 'UNAVAILABLE')

    def test_non_abandoned_and_outcome_bearing_abandoned_repairs_keep_main_readings(self):
        outcome_cases = (
            ('claude_no_changes', {
                'task_id': REPAIR_TASK_ID,
                'developer': {'state': 'BLOCKED', 'error_code': 'CLAUDE_NO_CHANGES'},
            }, 'BLOCKED'),
            ('agy_blocked', {
                'task_id': REPAIR_TASK_ID,
                'developer': {
                    'state': 'BLOCKED',
                    'error_code': 'AGY_BLOCKED',
                    'execution': {'cleanup_status': 'CONFIRMED'},
                },
            }, 'BLOCKED'),
            ('start_failed_claude', {
                'task_id': REPAIR_TASK_ID,
                'state': 'PM_RESPONDED',
                'developer': {
                    'state': 'BLOCKED',
                    'provider_profile': 'claude',
                    'backend_session_semantics': 'CLI_REPORTED_SESSION_ID',
                    'error_code': 'CLAUDE_CONFIG_INVALID',
                    'artifact': None,
                    'artifact_sha256': None,
                    'usage': None,
                    'execution': None,
                },
                'completion': {
                    'executor_task_id': 'executor-1',
                    'state': 'WAITING_EXECUTOR',
                    'evidence': {'result_head': None},
                },
                'completion_events': [],
                'review_repair_claims': [],
            }, 'START_FAILED'),
            ('recoverable_direct_agy_pending', {
                'task_id': REPAIR_TASK_ID,
                'developer': {'provider_profile': 'agy', 'state': 'DEVELOPER_PENDING'},
            }, 'RECOVERABLE_DIRECT'),
            ('recoverable_direct_opencode_prepared', {
                'task_id': REPAIR_TASK_ID,
                'developer': {
                    'provider_profile': 'opencode',
                    'state': 'DEVELOPER_DISPATCHING',
                    'dispatch_boundary': 'PREPARED',
                },
            }, 'RECOVERABLE_DIRECT'),
            ('recoverable_direct_agy_stopped', {
                'task_id': REPAIR_TASK_ID,
                'developer': {
                    'provider_profile': 'agy',
                    'state': 'DEVELOPER_OUTCOME_UNKNOWN',
                    'dispatch_boundary': 'STOPPED',
                },
            }, 'RECOVERABLE_DIRECT'),
            ('responded', {
                'task_id': REPAIR_TASK_ID,
                'developer': {
                    'state': 'DEVELOPER_RESPONDED',
                    'artifact_format': 'unified_diff',
                    'artifact': 'diff --git a/x b/x\n',
                },
            }, 'RESPONDED'),
            ('empty_direct_diff_blocked', {
                'task_id': REPAIR_TASK_ID,
                'developer': {
                    'state': 'DEVELOPER_RESPONDED',
                    'artifact_format': 'unified_diff',
                    'artifact': '',
                },
            }, 'BLOCKED'),
            ('output_rejected', {
                'task_id': REPAIR_TASK_ID,
                'developer': {'state': 'DEVELOPER_OUTPUT_REJECTED'},
            }, 'OUTPUT_REJECTED'),
            ('unavailable', {
                'task_id': REPAIR_TASK_ID,
                'developer': {'state': 'DEVELOPER_UNAVAILABLE'},
            }, 'UNAVAILABLE'),
            ('codex_blocked', {
                'task_id': REPAIR_TASK_ID,
                'developer': {'state': 'DEVELOPER_OUTCOME_UNKNOWN', 'error_code': 'CODEX_BLOCKED'},
            }, 'BLOCKED'),
            ('outcome_unknown', {
                'task_id': REPAIR_TASK_ID,
                'developer': {'state': 'DEVELOPER_OUTCOME_UNKNOWN'},
            }, 'UNKNOWN'),
        )
        for name, base, expected_state in outcome_cases:
            with self.subTest(case=name):
                self.assertEqual(task_advance.derive_repair_state(base), expected_state)
                abandoned = dict(base, abandonment=ABANDONMENT)
                # start_failure.record_checks rejects abandonment, so main reads an abandoned failed start as UNKNOWN.
                abandoned_expected = 'UNKNOWN' if name == 'start_failed_claude' else expected_state
                self.assertEqual(task_advance.derive_repair_state(abandoned), abandoned_expected)

    def test_advance_retries_abandoned_test_and_review_repairs_where_main_waits(self):
        repair_states = (
            ('pending', {'task_id': REPAIR_TASK_ID, 'state': 'PM_PENDING'}),
            ('dispatching', {
                'task_id': REPAIR_TASK_ID,
                'state': 'PM_RESPONDED',
                'developer': {'provider_profile': 'claude', 'state': 'DEVELOPER_DISPATCHING'},
            }),
        )
        for kind, make_original in (
            ('test_repair', original_test_repair_record),
            ('review_repair', original_review_repair_record),
        ):
            for state_name, repair_base in repair_states:
                with self.subTest(kind=kind, state=state_name):
                    original = make_original()
                    waiting_store = _Store(original, repair_base)
                    retry_calls = []
                    with patch.object(task_advance, '_d6_snapshot', return_value=d6()), \
                         patch.object(task_advance, '_pr_snapshot', return_value=PR), \
                         patch('llmtool.task_advance.shutil.which', return_value='/bin/claude'):
                        waiting_result = task_advance.advance(
                            task_id=TASK_ID,
                            store=waiting_store,
                            pr_number=17,
                            cwd='/repo/task',
                            repair_review_call=lambda **kwargs: retry_calls.append(kwargs) or {'state': 'DISPATCHED'},
                            github_get=lambda _path: [],
                        )
                    self.assertEqual(waiting_result['step'], 'WAITING_REPAIR')
                    self.assertEqual(retry_calls, [])

                    abandoned_repair = dict(repair_base, abandonment=ABANDONMENT)
                    retry_store = _Store(original, abandoned_repair)
                    with patch.object(task_advance, '_d6_snapshot', return_value=d6()), \
                         patch.object(task_advance, '_pr_snapshot', return_value=PR), \
                         patch('llmtool.task_advance.shutil.which', return_value='/bin/claude'):
                        retry_result = task_advance.advance(
                            task_id=TASK_ID,
                            store=retry_store,
                            pr_number=17,
                            cwd='/repo/task',
                            repair_review_call=lambda **kwargs: retry_calls.append(kwargs) or {'state': 'DISPATCHED'},
                            github_get=lambda _path: [],
                        )
                    self.assertEqual(retry_result['step'], 'REPAIR_RETRY')
                    self.assertEqual(len(retry_calls), 1)
                    self.assertEqual(retry_calls[0]['retry_claim_id'], REPAIR_TASK_ID)

    def test_lineage_counts_for_abandoned_repair_drops_only_test_repair(self):
        for kind, make_original in (
            ('test_repair', original_test_repair_record),
            ('review_repair', original_review_repair_record),
        ):
            with self.subTest(kind=kind):
                original = make_original()
                non_abandoned_repair = {
                    'task_id': REPAIR_TASK_ID,
                    'state': 'PM_RESPONDED',
                    'developer': {'provider_profile': 'claude', 'state': 'DEVELOPER_DISPATCHING'},
                }
                abandoned_repair = dict(non_abandoned_repair, abandonment=ABANDONMENT)
                before = lineage_counts.lineage_counts(
                    _Store(original, non_abandoned_repair), original, base_family='pr-17'
                )
                after = lineage_counts.lineage_counts(
                    _Store(original, abandoned_repair), original, base_family='pr-17'
                )
                # #4377: abandoned pending/dispatching test repairs with no work are not counted.
                if kind == 'test_repair':
                    expected = dict(before, test_fails=before['test_fails'] - 1)
                else:
                    expected = before
                self.assertEqual(after, expected)
