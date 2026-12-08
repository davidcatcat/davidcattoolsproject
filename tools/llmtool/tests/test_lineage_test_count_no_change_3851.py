"""#3851: test_fails skips proven no-change BLOCKED test-repair runs and fails closed."""

import copy
import unittest
from unittest.mock import patch

from llmtool import high_debug, lineage_counts, repair_policy, task_advance
from llmtool.errors import LLMToolError

HEAD = 'a' * 40
OLD_HEAD = 'b' * 40
OTHER_HEAD = 'c' * 40
NEW_HEAD = 'd' * 40
AT = '2026-12-08T00:00:00Z'
EXECUTOR = 'executor-1'
PR_SNAPSHOT = {'number': 17, 'head': {'sha': HEAD}, 'merged': False}


def tid(number):
    return f'{number:032x}'


def ec2_claim(family, head, *, pr=17, attempt=1, repair=None, state='FAILED'):
    return {
        'executor_task': EXECUTOR, 'pr': pr, 'head_sha': head,
        'version': attempt, 'attempt': attempt, 'family': family, 'state': state,
        'repair_task_id': repair or tid(900 + attempt), 'comment_id': None,
        'packet_sha256': 'f' * 64, 'claimed_at': AT,
    }


def review_claim(family, head, *, pr=17, attempt=1, repair=None, state='FAILED'):
    return {
        'executor_task': EXECUTOR, 'pr': pr, 'head_sha': head,
        'version': attempt, 'attempt': attempt, 'family': family, 'state': state,
        'repair_task_id': repair or tid(800 + attempt), 'comment_id': 9,
        'packet_sha256': 'f' * 64, 'claimed_at': AT,
    }


def blocked_no_change_task(task_id, *, profile='agy', error_code='AGY_BLOCKED',
                           cleanup_status='CONFIRMED', artifact=None,
                           artifact_sha256=None, changed_files=None,
                           result_head=None, progress=None,
                           execution_status=None):
    if execution_status is None:
        execution_status = 'DONE' if (profile == 'agy' and
                                      error_code == 'AGY_BLOCKED') else 'BLOCKED'
    developer = {
        'provider_profile': profile,
        'backend_session_semantics': 'CLI_REPORTED_SESSION_ID',
        'state': 'BLOCKED',
        'error_code': error_code,
        'source_sha': HEAD,
        'artifact': artifact,
        'artifact_sha256': artifact_sha256,
        'execution': {
            'status': execution_status,
            'native_session_id': None,
            'process_exit_code': 1,
            'stdout_sha256': None,
            'elapsed_ms': 1,
            'cleanup_status': cleanup_status,
        },
        'created_at': AT,
    }
    if changed_files is not None:
        developer['changed_files'] = changed_files
    if progress is not None:
        developer['progress'] = progress
    return {
        'task_id': task_id,
        'developer': developer,
        'completion': {
            'state': 'WAITING_EXECUTOR',
            'executor_task_id': EXECUTOR,
            'evidence': {'source_sha': HEAD, 'result_head': result_head},
        },
    }


def effective_repair_task(task_id, *, result_head=NEW_HEAD):
    return {
        'task_id': task_id,
        'developer': {
            'provider_profile': 'agy',
            'backend_session_semantics': 'CLI_REPORTED_SESSION_ID',
            'state': 'DEVELOPER_RESPONDED',
            'error_code': None,
            'source_sha': HEAD,
            'artifact': 'diff --git a/x.py b/x.py\n',
            'artifact_sha256': '1' * 64,
            'execution': {
                'status': 'DONE',
                'native_session_id': 'session-1234',
                'process_exit_code': 0,
                'stdout_sha256': '2' * 64,
                'elapsed_ms': 1,
                'cleanup_status': 'CONFIRMED',
            },
            'created_at': AT,
        },
        'completion': {
            'state': 'WAITING_REVIEW',
            'executor_task_id': EXECUTOR,
            'evidence': {'source_sha': HEAD, 'result_head': result_head},
        },
    }


class DictStore:
    """In-memory read-only Task store fake keyed by Task ID."""

    def __init__(self, *records, failing=()):
        self.records = {record['task_id']: copy.deepcopy(record) for record in records}
        self.failing = set(failing)

    def get(self, task_id):
        if task_id in self.failing:
            raise OSError('unreadable')
        if task_id not in self.records:
            raise KeyError(task_id)
        return copy.deepcopy(self.records[task_id])

    def task_ids(self):
        return sorted(self.records)


def _advance_record(task_id, *, continues=None, claims=()):
    record = {
        'task_id': task_id,
        'run_id': '2' * 32,
        'developer': {'state': 'DEVELOPER_RESPONDED'},
        'completion': {
            'executor_task_id': EXECUTOR,
            'state': 'WAITING_REVIEW',
            'evidence': {'result': {'result_head': HEAD}},
        },
        'review_dispatch_claim': [],
        'review_repair_claims': list(claims),
        'completion_events': [],
        'remote_test_outcomes': [{
            'result': 'ADMISSION_DENIED',
            'code': 'MODULE_NOT_ADMITTED',
            'executor_task': EXECUTOR,
            'sha': HEAD,
            'modules': [],
        }],
    }
    if continues is not None:
        record['continues'] = continues
    return record


def _d6():
    return {
        'root': '/repo/task', 'task_id': EXECUTOR, 'result_head': HEAD,
        'recorded_result_head': HEAD, 'registered_result_head': HEAD, 'dirty': False,
    }


def _linux_failure_get():
    run = {
        'id': 1, 'head_sha': HEAD, 'name': 'check (Linux 3.14)',
        'status': 'completed', 'conclusion': 'failure',
    }

    def github_get(path):
        if path.startswith('commits/'):
            return {'total_count': 1, 'check_runs': [run]}
        if path.startswith('check-runs/'):
            return dict(run, output={'title': 'Tests failed', 'summary': 'FAIL: test_example'})
        if path.endswith('/files?per_page=100'):
            return [{'filename': 'src/app.py'}]
        return PR_SNAPSHOT

    return github_get


class TestLineageTestCountNoChange(unittest.TestCase):
    def test_five_test_claims_with_two_proven_no_change_count_three_and_advance(self):
        # Three effective test repairs + two proven no-change BLOCKED runs
        # (AGY_BLOCKED and CLAUDE_NO_CHANGES) across a 3-Task continuation chain.
        r1, r2, r3, r4, r5 = tid(101), tid(102), tid(103), tid(104), tid(105)
        t1 = {
            'task_id': tid(1),
            'review_repair_claims': [
                ec2_claim('pr-15-ec2', OLD_HEAD, pr=15, attempt=1, repair=r1),
                ec2_claim('pr-15-ec2', OTHER_HEAD, pr=15, attempt=2, repair=r2),
            ],
        }
        t2 = {
            'task_id': tid(2),
            'continues': tid(1),
            'review_repair_claims': [
                ec2_claim('pr-16-ec2', OLD_HEAD, pr=16, attempt=1, repair=r3),
                ec2_claim('pr-16-ec2', HEAD, pr=16, attempt=2, repair=r4),
            ],
        }
        t3 = _advance_record(
            tid(3), continues=tid(2),
            claims=[ec2_claim('pr-17-ec2', OLD_HEAD, pr=17, attempt=1, repair=r5, state='FAILED')],
        )
        store = DictStore(
            t1, t2, t3,
            effective_repair_task(r1),
            blocked_no_change_task(r2, profile='agy', error_code='AGY_BLOCKED',
                                   execution_status='DONE'),
            effective_repair_task(r3),
            blocked_no_change_task(r4, profile='claude', error_code='CLAUDE_NO_CHANGES'),
            effective_repair_task(r5),
        )
        counts = lineage_counts.lineage_counts(
            store, store.get(tid(3)), base_family='pr-17', include_successors=True)
        self.assertEqual(counts['test_fails'], 3)
        self.assertEqual(task_advance._test_fail_count(store.get(tid(3)), 17, store), 3)

        repaired = []
        with patch.object(task_advance, '_d6_snapshot', return_value=_d6()), \
             patch.object(task_advance, '_review_outcomes', return_value=[]):
            result = task_advance.advance(
                task_id=tid(3), store=store, pr_number=17,
                github_get=_linux_failure_get(),
                dispatch_review_call=lambda **_kw: self.fail('no review'),
                repair_review_call=lambda **kw: repaired.append(kw) or {'r': 1},
            )
        self.assertEqual((result['step'], result['codes']), ('CI_FAILED', []))
        self.assertEqual(len(repaired), 1)

    def test_missing_unreadable_or_unproven_repair_outcomes_still_count(self):
        unreadable_id = tid(202)
        wrong_id_key = tid(203)
        not_dict_key = tid(204)
        undelegated_id = tid(205)
        with_diff_id = tid(206)
        with_sha_id = tid(207)
        with_changed_files_id = tid(208)
        with_unconfirmed_cleanup_id = tid(209)
        with_committed_head_id = tid(210)
        unavailable_id = tid(211)
        output_rejected_id = tid(212)
        outcome_unknown_id = tid(213)
        none_cleanup_id = tid(214)
        missing_execution_id = tid(215)
        done_execution_id = tid(216)
        failed_agy_execution_id = tid(217)

        wrong_id_record = blocked_no_change_task(tid(299))
        undelegated_record = {'task_id': undelegated_id, 'developer': None, 'completion': None}
        unavailable_record = {
            'task_id': unavailable_id,
            'developer': {
                'provider_profile': 'gw-agent', 'state': 'DEVELOPER_UNAVAILABLE',
                'error_code': 'CONTEXT_EXHAUSTED', 'artifact': None, 'artifact_sha256': None,
                'execution': {'status': 'UNAVAILABLE', 'cleanup_status': 'CONFIRMED'},
            },
            'completion': {'state': 'WAITING_EXECUTOR', 'executor_task_id': EXECUTOR,
                           'evidence': {'source_sha': HEAD, 'result_head': None}},
        }
        output_rejected_record = {
            'task_id': output_rejected_id,
            'developer': {
                'provider_profile': 'agy', 'state': 'DEVELOPER_OUTPUT_REJECTED',
                'error_code': 'AGY_OUTPUT_INVALID', 'artifact': None, 'artifact_sha256': None,
                'execution': {'status': 'DONE', 'cleanup_status': 'CONFIRMED'},
            },
            'completion': {'state': 'WAITING_EXECUTOR', 'executor_task_id': EXECUTOR,
                           'evidence': {'source_sha': HEAD, 'result_head': None}},
        }
        outcome_unknown_record = blocked_no_change_task(
            outcome_unknown_id, profile='codex', error_code='CODEX_BLOCKED')
        outcome_unknown_record['developer']['state'] = 'DEVELOPER_OUTCOME_UNKNOWN'
        missing_execution_record = blocked_no_change_task(missing_execution_id)
        missing_execution_record['developer']['execution'] = None
        done_execution_record = blocked_no_change_task(
            done_execution_id, profile='agy', error_code='AGY_QUOTA_EXHAUSTED',
            execution_status='DONE')
        failed_agy_execution_record = blocked_no_change_task(
            failed_agy_execution_id, profile='agy', error_code='AGY_BLOCKED',
            execution_status='FAILED')

        cases = [
            ('missing repair_task_id in claim', {'executor_task': EXECUTOR, 'pr': 17,
             'head_sha': HEAD, 'version': 1, 'attempt': 1, 'family': 'pr-17-ec2',
             'state': 'FAILED', 'comment_id': None, 'packet_sha256': 'f' * 64,
             'claimed_at': AT}, ()),
            ('missing repair Task in store', ec2_claim('pr-17-ec2', HEAD, repair=tid(201)), ()),
            ('unreadable repair Task', ec2_claim('pr-17-ec2', HEAD, repair=unreadable_id), ()),
            ('mismatched task_id on repair Task', ec2_claim('pr-17-ec2', HEAD, repair=wrong_id_key), ()),
            ('non-dict repair Task', ec2_claim('pr-17-ec2', HEAD, repair=not_dict_key), ()),
            ('undelegated repair Task', ec2_claim('pr-17-ec2', HEAD, repair=undelegated_id),
             (undelegated_record,)),
            ('BLOCKED with diff artifact', ec2_claim('pr-17-ec2', HEAD, repair=with_diff_id),
             (blocked_no_change_task(with_diff_id, artifact='diff --git a/a b/a\n'),)),
            ('BLOCKED with artifact_sha256', ec2_claim('pr-17-ec2', HEAD, repair=with_sha_id),
             (blocked_no_change_task(with_sha_id, artifact_sha256='3' * 64),)),
            ('BLOCKED with changed_files', ec2_claim('pr-17-ec2', HEAD, repair=with_changed_files_id),
             (blocked_no_change_task(with_changed_files_id, changed_files=['a.py']),)),
            ('BLOCKED with unconfirmed cleanup',
             ec2_claim('pr-17-ec2', HEAD, repair=with_unconfirmed_cleanup_id),
             (blocked_no_change_task(with_unconfirmed_cleanup_id, cleanup_status='UNKNOWN'),)),
            ('BLOCKED with None cleanup',
             ec2_claim('pr-17-ec2', HEAD, repair=none_cleanup_id),
             (blocked_no_change_task(none_cleanup_id, cleanup_status=None),)),
            ('BLOCKED with missing execution',
             ec2_claim('pr-17-ec2', HEAD, repair=missing_execution_id),
             (missing_execution_record,)),
            ('BLOCKED with DONE execution status',
             ec2_claim('pr-17-ec2', HEAD, repair=done_execution_id),
             (done_execution_record,)),
            ('AGY_BLOCKED with FAILED execution status',
             ec2_claim('pr-17-ec2', HEAD, repair=failed_agy_execution_id),
             (failed_agy_execution_record,)),
            ('UNAVAILABLE repair outcome', ec2_claim('pr-17-ec2', HEAD, repair=unavailable_id),
             (unavailable_record,)),
            ('OUTPUT_REJECTED repair outcome', ec2_claim('pr-17-ec2', HEAD, repair=output_rejected_id),
             (output_rejected_record,)),
            ('DEVELOPER_OUTCOME_UNKNOWN repair outcome',
             ec2_claim('pr-17-ec2', HEAD, repair=outcome_unknown_id),
             (outcome_unknown_record,)),
        ]
        for label, item, extra_records in cases:
            with self.subTest(case=label):
                task = {'task_id': tid(1), 'review_repair_claims': [item]}
                store = DictStore(task, *extra_records, failing=(unreadable_id,))
                store.records[wrong_id_key] = wrong_id_record
                store.records[not_dict_key] = ['not', 'a', 'dict']
                counts = lineage_counts.lineage_counts(store, task, base_family='pr-17')
                self.assertEqual(counts['test_fails'], 1)

        # Without a store, even a claim pointing to a repair_task_id fails closed.
        solo = {'task_id': tid(1),
                'review_repair_claims': [ec2_claim('pr-17-ec2', HEAD, repair=tid(250))]}
        self.assertEqual(
            lineage_counts.lineage_counts(None, solo, base_family='pr-17')['test_fails'], 1)

    def test_review_count_debug_count_and_limits_are_unchanged(self):
        rev_blocked = tid(301)
        test_blocked = tid(302)
        legacy_blocked = tid(303)
        t1 = {
            'task_id': tid(1),
            'high_debug': [{'status': 'RCA_CONFIRMED'}],
            'review_repair_claims': [
                review_claim('pr-15', OLD_HEAD, pr=15, attempt=1, repair=rev_blocked),
                ec2_claim('pr-15-ec2', OTHER_HEAD, pr=15, attempt=2, repair=test_blocked),
            ],
        }
        t2 = {
            'task_id': tid(2),
            'continues': tid(1),
            'review_repair_claims': [
                # Legacy EC2 claim (base family, comment_id None): counts on review_repairs,
                # skipped on test_fails when its repair Task proves no-change BLOCKED.
                ec2_claim('pr-17', HEAD, pr=17, attempt=1, repair=legacy_blocked),
            ],
        }
        store = DictStore(
            t1, t2,
            blocked_no_change_task(rev_blocked, profile='agy', error_code='AGY_BLOCKED'),
            blocked_no_change_task(test_blocked, profile='claude', error_code='CLAUDE_NO_CHANGES'),
            blocked_no_change_task(legacy_blocked, profile='agy', error_code='AGY_BLOCKED'),
        )
        counts = lineage_counts.lineage_counts(
            store, store.get(tid(2)), base_family='pr-17', include_successors=True)
        self.assertEqual(counts['review_repairs'], 2)
        self.assertEqual(counts['review_heads'], {OLD_HEAD: 'FAIL', HEAD: 'FAIL'})
        self.assertEqual(counts['test_fails'], 0)
        self.assertEqual(lineage_counts.chain_review_repairs(store, store.get(tid(2))), 2)

        debug_used = lineage_counts.chain_debug_used(
            store, store.get(tid(2)), store.get(tid(2)).get('high_debug', []),
            high_debug._debug_entry_used)
        self.assertEqual(debug_used, (1, 1))

        policy = repair_policy.load_policy()
        self.assertEqual((policy['repair_max'], policy['test_fail_max']), (5, 5))


if __name__ == '__main__':
    unittest.main()
