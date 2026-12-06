"""#3213: a bound dirty PR stops task advance and task drive before merge."""

import contextlib
import copy
import json
import unittest
from unittest.mock import patch

from llmtool import task_advance
from llmtool import task_drive
from llmtool import task_submission_cli


TASK = '1' * 32
HEAD = 'a' * 40
PR_NUMBER = 17
_ABSENT = object()


def base_record(**changes):
    record = {
        'task_id': TASK, 'run_id': '2' * 32, 'record_sha256': 'f' * 64,
        'developer': {'state': 'DEVELOPER_RESPONDED'},
        'completion': {'executor_task_id': 'executor-1', 'state': 'WAITING_REVIEW',
                       'evidence': {'result': {'result_head': HEAD}}},
        'review_dispatch_claim': [], 'review_repair_claims': [],
        'completion_events': [],
        'remote_test_outcomes': [{'result': 'ADMISSION_DENIED',
            'code': 'MODULE_NOT_ADMITTED', 'executor_task': 'executor-1',
            'sha': HEAD, 'modules': []}],
    }
    record.update(changes)
    return record


def completion_record():
    """A reviewed Task whose next step is RUN_TASK_COMPLETE."""
    claim = {'pr': PR_NUMBER, 'head_sha': HEAD, 'version': 1, 'state': 'COMPLETED',
             'review_result': {'verdict': 'PASS'}}
    event = {'event_id': '4' * 32, 'source': 'REVIEWER', 'source_sha': HEAD,
             'version': 1, 'outcome': 'REVIEW_PASS'}
    return base_record(review_dispatch_claim=[claim], completion_events=[event])


def bound(record):
    """The record once PUBLISH has recorded the PR at the result head."""
    record = copy.deepcopy(record)
    record['published_pr'] = {'pr': PR_NUMBER, 'head_sha': HEAD}
    return record


def d6():
    return {'root': '/repo/task', 'common_dir': '/repo/.git', 'branch': 'feat/task',
            'task_id': 'executor-1', 'result_head': HEAD,
            'recorded_result_head': HEAD, 'registered_result_head': HEAD,
            'dirty': False, 'state': 'CLEAN'}


def github_get(mergeable_state, *, checks_pending=False):
    pr = {'number': PR_NUMBER, 'head': {'sha': HEAD}, 'state': 'open',
          'merged': False, 'mergeable': True, 'labels': []}
    if mergeable_state is not _ABSENT:
        pr['mergeable_state'] = mergeable_state

    def get(path):
        if path == f'pulls/{PR_NUMBER}':
            return copy.deepcopy(pr)
        if path == f'pulls/{PR_NUMBER}/files?per_page=100':
            return [{'filename': 'src/module.py'}]
        if path == f'commits/{HEAD}/check-runs?per_page=100':
            if checks_pending:
                return {'total_count': 1, 'check_runs': [{
                    'id': 1, 'name': 'check (Linux 3.14)', 'head_sha': HEAD,
                    'status': 'in_progress', 'conclusion': None}]}
            return {'total_count': 1, 'check_runs': [{
                'id': 1, 'name': 'check (Linux 3.14)', 'head_sha': HEAD,
                'status': 'completed', 'conclusion': 'success'}]}
        if path == 'branches/main':
            return {'commit': {'sha': 'e' * 40}}
        if path.startswith('compare/'):
            return {'status': 'ahead'}
        if path.startswith('issues/'):
            return []
        return []
    return get


class Store:
    def __init__(self, record):
        self.record = copy.deepcopy(record)
        self.calls = []

    def get(self, task_id):
        if task_id != self.record['task_id']:
            raise KeyError(task_id)
        return self.record

    def advance_lease(self, _task_id):
        return contextlib.nullcontext()

    def check_external_action(self, _task_id):
        return None

    def compare_and_update(self, _task_id, *, expected, **changes):
        self.calls.append('store.compare_and_update')
        self.record.update(copy.deepcopy(changes))
        return self.record

    def record_published_pr(self, *_args):
        self.calls.append('store.record_published_pr')

    def record_completion_event(self, *_args, **_kwargs):
        self.calls.append('store.record_completion_event')
        return {'created': True}


class DirtyPullRequestTests(unittest.TestCase):
    def run_one(self, entry, record, *, mergeable_state, checks_pending=False,
                pr_number=PR_NUMBER, listed_head=None, **options):
        store = Store(record)
        gh_calls = []

        def gh_runner(_root, args):
            gh_calls.append(list(args))
            if listed_head is not None and list(args[:2]) == ['pr', 'list']:
                stdout = json.dumps([
                    {'number': PR_NUMBER, 'headRefOid': listed_head}]).encode()
                return type('R', (), {'returncode': 0, 'stdout': stdout})()
            return type('R', (), {'returncode': 0, 'stdout': b''})()

        def git_runner(_root, _args):
            return type('R', (), {'returncode': 0, 'stdout': b''})()

        with patch.object(task_advance, '_d6_snapshot', return_value=d6()), \
                patch.object(task_advance, '_review_outcomes', return_value=[]), \
                patch.object(task_advance, '_pr_changed_test_modules',
                             return_value=((), None)), \
                # #3662: synthetic fixture has no git repo for pinned-test discovery.
                patch.object(task_advance, '_extra_modules_for_head',
                             return_value=((), None)), \
                patch.object(task_submission_cli, 'run_task_complete', return_value=0), \
                patch.object(task_submission_cli, 'run_task_remote_test', return_value=0):
            result = entry(
                task_id=TASK, store=store, pr_number=pr_number,
                github_get=github_get(mergeable_state, checks_pending=checks_pending),
                publish_git_runner=git_runner, publish_gh_runner=gh_runner,
                merge_gh_runner=gh_runner,
                dispatch_review_call=lambda **_kwargs: {'state': 'DISPATCHED'},
                **options)
        return result, gh_calls, store

    def test_dirty_pr_stops_waiting_ci_and_adds_no_mac_ci_label(self):
        baseline, _, _ = self.run_one(
            task_advance.plan_advance, bound(base_record()),
            mergeable_state='clean', checks_pending=True)
        self.assertEqual(baseline['step'], 'WAITING_CI')

        result, gh_calls, _ = self.run_one(
            task_advance.advance, bound(base_record()),
            mergeable_state='dirty', checks_pending=True)

        self.assertEqual(result['step'], 'STOPPED')
        self.assertIn('MERGE_PR_CONFLICT', result['codes'])
        self.assertFalse(any('--add-label' in args and 'mac-ci' in args
                             for args in gh_calls))

    def test_dirty_pr_stops_run_task_complete_in_plan_and_real(self):
        planned, _, _ = self.run_one(
            task_advance.plan_advance, bound(completion_record()),
            mergeable_state='dirty')
        real, _, _ = self.run_one(
            task_advance.advance, bound(completion_record()), mergeable_state='dirty')

        self.assertEqual(planned['step'], 'STOPPED')
        self.assertEqual(real['step'], 'STOPPED')
        self.assertIn('MERGE_PR_CONFLICT', planned['codes'])
        self.assertIn('MERGE_PR_CONFLICT', real['codes'])

    def test_other_mergeable_states_keep_run_task_complete(self):
        for state in ('clean', 'behind', 'unknown', None, _ABSENT):
            with self.subTest(mergeable_state=state):
                planned, _, _ = self.run_one(
                    task_advance.plan_advance, bound(completion_record()),
                    mergeable_state=state)
                real, _, _ = self.run_one(
                    task_advance.advance, bound(completion_record()),
                    mergeable_state=state)
                self.assertEqual(planned['step'], 'RUN_TASK_COMPLETE')
                self.assertEqual(real['step'], 'RUN_TASK_COMPLETE')
                self.assertNotIn('MERGE_PR_CONFLICT', real['codes'])

    def test_pr_before_publish_is_unaffected(self):
        planned, _, _ = self.run_one(
            task_advance.plan_advance, base_record(),
            mergeable_state='dirty', pr_number=None)
        self.assertEqual(planned['step'], 'PUBLISH')

    def test_recovered_pr_is_bound_before_a_dirty_stop(self):
        # #3230 F1: a crash after GitHub created the PR leaves published_pr
        # absent. The dirty guard must not stop before record_published_pr.
        record = base_record()
        planned, _, _ = self.run_one(
            task_advance.plan_advance, record, mergeable_state='dirty',
            pr_number=None, listed_head=HEAD)
        real, _, store = self.run_one(
            task_advance.advance, record, mergeable_state='dirty',
            pr_number=None, listed_head=HEAD)

        self.assertNotEqual(planned['step'], 'STOPPED')
        self.assertNotEqual(real['step'], 'STOPPED')
        self.assertNotIn('MERGE_PR_CONFLICT', planned['codes'])
        self.assertNotIn('MERGE_PR_CONFLICT', real['codes'])
        self.assertIn('store.record_published_pr', store.calls)

    def test_stale_published_binding_is_not_a_dirty_stop(self):
        # #3230 F1: published_pr names an older head, so decide publishes this
        # new head. The dirty guard must not pre-empt that PUBLISH step.
        record = completion_record()
        record['published_pr'] = {'pr': PR_NUMBER, 'head_sha': 'b' * 40}
        planned, _, _ = self.run_one(
            task_advance.plan_advance, record, mergeable_state='dirty')
        real, _, _ = self.run_one(
            task_advance.advance, record, mergeable_state='dirty')

        self.assertEqual(planned['step'], 'PUBLISH')
        self.assertNotEqual(real.get('step'), 'STOPPED')
        self.assertNotIn('MERGE_PR_CONFLICT', planned['codes'])
        self.assertNotIn('MERGE_PR_CONFLICT', real.get('codes', []))


class DirtyPullRequestDriveTests(unittest.TestCase):
    def test_drive_stops_on_merge_pr_conflict(self):
        calls = []

        def advance(**kwargs):
            calls.append(kwargs)
            return {'task_id': 't', 'step': 'STOPPED',
                    'codes': ['MERGE_PR_CONFLICT']}

        result = task_drive.drive(
            task_id='t', advance_call=advance,
            code_tree_read=lambda: 'd' * 64,
            quota_read=lambda: {
                'core': {'remaining': 5000, 'reset': 1700000100},
                'graphql': {'remaining': 5000, 'reset': 1700000200}})

        self.assertEqual(result['step'], 'STOPPED')
        self.assertEqual(result['codes'], ['MERGE_PR_CONFLICT'])
        self.assertEqual(len(calls), 1)


if __name__ == '__main__':
    unittest.main()
