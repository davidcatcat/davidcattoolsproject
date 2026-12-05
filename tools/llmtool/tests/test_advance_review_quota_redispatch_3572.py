"""#3572 part (ii): advance waits out a Reviewer usage limit, then re-reviews.

Every case runs through the real advance decision with a fake store, fake
GitHub reads and a fake dispatch call. The availability observations carry the
fixed fake clock values; no Reviewer process, network call or real GitHub read
is made.
"""

import contextlib
import copy
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from llmtool import review_dispatch, task_advance
from llmtool.errors import LLMToolError


TASK = '1' * 32
RUN = '2' * 32
HEAD = 'a' * 40
OLD_HEAD = 'b' * 40
PR_NUMBER = 17
EXECUTOR = 'executor-1'
FAKE_NOW = '2026-12-05T00:30:00Z'
RESET_AT = '2026-12-05T01:00:00Z'


def d6():
    return {'root': '/repo/task', 'common_dir': '/repo/.git', 'branch': 'feat/task',
            'task_id': EXECUTOR, 'result_head': HEAD,
            'recorded_result_head': HEAD, 'registered_result_head': HEAD,
            'dirty': False, 'state': 'CLEAN'}


def claim(*, version=1, head=HEAD, unknown_reason='QUOTA_OR_USAGE_LIMIT'):
    value = {
        'executor_task': EXECUTOR, 'pr': PR_NUMBER, 'head_sha': head,
        'version': version, 'state': 'UNKNOWN', 'reviewer_task': 'reviewer-1',
        'native_session_id': None, 'account_mode': 'EXPLICIT_CLAUDE_CONFIG_DIR',
        'claimed_at': FAKE_NOW, 'updated_at': FAKE_NOW, 'review_kind': 'formal',
    }
    if unknown_reason is not None:
        value['unknown_reason'] = unknown_reason
    return value


def record(claims):
    return {
        'task_id': TASK, 'run_id': RUN, 'record_sha256': 'f' * 64,
        'developer': {'state': 'DEVELOPER_RESPONDED', 'provider_profile': 'codex'},
        'completion': {'executor_task_id': EXECUTOR, 'state': 'WAITING_REVIEW',
                       'evidence': {'result': {'result_head': HEAD}}},
        'published_pr': {'pr': PR_NUMBER, 'head_sha': HEAD, 'recorded_at': FAKE_NOW},
        'review_dispatch_claim': copy.deepcopy(claims),
        'review_repair_claims': [],
        'completion_events': [],
        'remote_test_outcomes': [{
            'result': 'ADMISSION_DENIED', 'code': 'MODULE_NOT_ADMITTED',
            'executor_task': EXECUTOR, 'sha': HEAD, 'modules': []}],
    }


def observations(status, *, fresh_until=None):
    """The fixed fake-clock availability view for the Claude Reviewer."""
    return {
        'claude-reviewer': {
            'quota': {
                'status': status, 'observed_at': FAKE_NOW,
                'fresh_until': fresh_until, 'source': 'LOCAL_OBSERVATION',
                'evidence_sha256': 'c' * 64,
            },
            'runtime': {
                'status': 'UNKNOWN', 'observed_at': None, 'fresh_until': None,
                'source': None, 'evidence_sha256': None,
            },
        },
    }


def github_get():
    """Read-only fake GitHub with green exact-head checks and no comments."""
    pr = {'number': PR_NUMBER, 'head': {'sha': HEAD}, 'state': 'open',
          'merged': False, 'mergeable': True}

    def get(path):
        if path == f'pulls/{PR_NUMBER}':
            return copy.deepcopy(pr)
        if path == f'pulls/{PR_NUMBER}/files?per_page=100':
            return [{'filename': 'src/module.py'}]
        if path == f'commits/{HEAD}/check-runs?per_page=100':
            return {'total_count': 1, 'check_runs': [{
                'id': 1, 'name': 'check (Linux 3.14)', 'head_sha': HEAD,
                'status': 'completed', 'conclusion': 'success'}]}
        if path == f'issues/{PR_NUMBER}/comments?per_page=100':
            return []
        return []
    return get


class Store:
    def __init__(self, value, worker_observations):
        self.record = copy.deepcopy(value)
        self.worker_observations = copy.deepcopy(worker_observations)
        self.calls = []

    def get(self, task_id):
        if task_id != TASK:
            raise KeyError(task_id)
        return self.record

    def get_worker_observations(self):
        return copy.deepcopy(self.worker_observations)

    def advance_lease(self, _task_id):
        return contextlib.nullcontext()

    def check_external_action(self, _task_id):
        return None

    def compare_and_update(self, _task_id, *, expected, **changes):
        self.calls.append('compare_and_update')
        self.record.update(copy.deepcopy(changes))
        return self.record

    def record_published_pr(self, *_args):
        self.calls.append('record_published_pr')


class AdvanceReviewQuotaRedispatchTests(unittest.TestCase):
    def run_advance(self, value, worker_observations, *, dispatch_error=None,
                    record_review_result_call=None):
        store = Store(value, worker_observations)
        dispatched = []

        def dispatch(**kwargs):
            dispatched.append(dict(kwargs))
            if dispatch_error is not None:
                raise dispatch_error
            claims = list(store.record.get('review_dispatch_claim') or [])
            claims.append({
                'executor_task': EXECUTOR, 'pr': PR_NUMBER, 'head_sha': HEAD,
                'version': kwargs['version'], 'state': 'DISPATCHED',
                'reviewer_task': 'reviewer-new', 'native_session_id': 'session-new',
                'account_mode': 'EXPLICIT_CLAUDE_CONFIG_DIR',
                'claimed_at': FAKE_NOW, 'updated_at': FAKE_NOW,
                'review_kind': 'formal',
            })
            store.compare_and_update(
                TASK, expected={'record_sha256': store.record['record_sha256']},
                review_dispatch_claim=claims)
            return {'state': 'DISPATCHED', 'version': kwargs['version'],
                    'head_sha': HEAD}

        with patch.object(task_advance, '_d6_snapshot', return_value=d6()), \
                patch.object(task_advance, '_review_outcomes', return_value=[]), \
                patch.object(task_advance, '_pr_changed_test_modules',
                             return_value=((), None)), \
                patch.object(review_dispatch.repair_policy,
                             'formal_reviewer_by_author_route', return_value={}), \
                patch.object(review_dispatch.repair_policy,
                             'formal_reviewer_order', return_value=None), \
                patch.object(review_dispatch, '_select_reviewer',
                             return_value='claude-reviewer'), \
                patch.object(review_dispatch.worker_dispatch, 'evaluate',
                             return_value=SimpleNamespace(allowed=True,
                                                          reason_code='')):
            result = task_advance.advance(
                task_id=TASK, store=store, pr_number=PR_NUMBER,
                github_get=github_get(), dispatch_review_call=dispatch,
                record_review_result_call=record_review_result_call)
        return result, store, dispatched

    def test_usage_limit_wait_names_limit_and_reset_and_leaves_claim(self):
        original = claim()
        result, store, dispatched = self.run_advance(
            record([original]), observations('FAIL', fresh_until=RESET_AT))

        self.assertEqual(result['step'], 'WAITING_REVIEW_QUOTA')
        self.assertIn('QUOTA_OR_USAGE_LIMIT', result['codes'])
        self.assertEqual(result['result']['reason'], 'QUOTA_OR_USAGE_LIMIT')
        self.assertEqual(result['result']['reviewer'], 'claude-reviewer')
        self.assertEqual(result['result']['reset_at'], RESET_AT)
        self.assertEqual(result['result']['version'], 2)
        self.assertEqual(dispatched, [])
        self.assertEqual(store.calls, [])
        self.assertEqual(store.record['review_dispatch_claim'], [original])

    def test_released_usage_limit_dispatches_next_version_like_a_first_review(self):
        first, first_store, first_dispatched = self.run_advance(
            record([]), observations('UNKNOWN'))
        self.assertEqual(first['step'], 'DISPATCH_REVIEW')
        self.assertEqual(len(first_dispatched), 1)

        result, store, dispatched = self.run_advance(
            record([claim()]), observations('UNKNOWN'))

        self.assertEqual(result['step'], 'DISPATCH_REVIEW')
        self.assertEqual(len(dispatched), 1)
        self.assertEqual(dispatched[0]['version'], 2)
        self.assertEqual(dispatched[0]['pr_number'], PR_NUMBER)
        self.assertEqual(dispatched[0]['reviewer'], 'claude-reviewer')
        self.assertEqual(dispatched[0]['reviewer'],
                         first_dispatched[0]['reviewer'])
        claims = store.record['review_dispatch_claim']
        self.assertEqual([item['version'] for item in claims], [1, 2])
        self.assertEqual(claims[-1]['head_sha'], HEAD)
        self.assertEqual(claims[-1]['state'], 'DISPATCHED')
        self.assertEqual(len(first_store.record['review_dispatch_claim']), 1)

    def test_second_advance_while_new_version_is_in_flight_starts_no_review(self):
        _, store, first = self.run_advance(
            record([claim()]), observations('UNKNOWN'))
        self.assertEqual(len(first), 1)
        review_calls = []

        def record_result(**kwargs):
            review_calls.append(kwargs)
            return {'state': 'NOT_READY'}

        second, _, dispatched = self.run_advance(
            store.record, store.worker_observations,
            record_review_result_call=record_result)

        self.assertNotEqual(second['step'], 'DISPATCH_REVIEW')
        self.assertEqual(dispatched, [])
        self.assertEqual(len(store.record['review_dispatch_claim']), 2)
        self.assertEqual(review_calls[0]['version'], 2)

    def test_usage_limit_claim_on_an_older_head_starts_nothing(self):
        older_usage = claim(version=1, head=OLD_HEAD)
        current = claim(version=2, head=HEAD, unknown_reason='CAUSE_NOT_ESTABLISHED')
        result, store, dispatched = self.run_advance(
            record([older_usage, current]), observations('FAIL', fresh_until=RESET_AT))

        self.assertEqual(result['step'], 'REVIEW_OUTCOME_UNKNOWN')
        self.assertNotIn('QUOTA_OR_USAGE_LIMIT', result['codes'])
        self.assertEqual(dispatched, [])
        self.assertEqual(store.record['review_dispatch_claim'],
                         [older_usage, current])

    def test_other_unknown_reason_keeps_the_existing_stop(self):
        current = claim(unknown_reason='CAUSE_NOT_ESTABLISHED')
        result, store, dispatched = self.run_advance(
            record([current]), observations('FAIL', fresh_until=RESET_AT))

        self.assertEqual(result['step'], 'REVIEW_OUTCOME_UNKNOWN')
        self.assertEqual(dispatched, [])
        self.assertEqual(store.calls, [])
        self.assertEqual(store.record['review_dispatch_claim'], [current])

    def test_dispatch_refusal_is_reported_and_writes_no_claim(self):
        error = LLMToolError('Reviewer dispatch refused')
        error.review_dispatch_code = 'REVIEW_VERSION_RANGE_INVALID'
        result, store, dispatched = self.run_advance(
            record([claim()]), observations('UNKNOWN'), dispatch_error=error)

        self.assertEqual(result['step'], 'DISPATCH_REVIEW')
        self.assertIn('REVIEW_VERSION_RANGE_INVALID', result['codes'])
        self.assertEqual(len(dispatched), 1)
        self.assertEqual(store.calls, [])
        self.assertEqual(len(store.record['review_dispatch_claim']), 1)


if __name__ == '__main__':
    unittest.main()
