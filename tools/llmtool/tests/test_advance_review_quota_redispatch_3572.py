"""#3572 part (ii): advance waits out a review usage limit, then re-dispatches.

The newest formal review claim on the current PR head may end UNKNOWN with the
usage-limit reason. Advance must start no review while that Reviewer's
availability record blocks it, then start exactly one new review version on the
same head through the normal review dispatch path once the record clears. The
review claim itself is left unchanged.

Every test drives the real advance decision with a fake store and a fake
dispatch call only: no Reviewer process, network or GitHub call runs.
"""

import copy
import unittest
from unittest.mock import patch

from llmtool import review_dispatch, task_advance
from llmtool.errors import LLMToolError


TASK = '1' * 32
RUN = '2' * 32
HEAD = 'a' * 40
OLD_HEAD = 'b' * 40
PR_NUMBER = 17
RESET_AT = '2026-12-05T18:00:00Z'

D6 = {'root': '/repo/d6', 'task_id': 'executor-1', 'result_head': HEAD,
      'recorded_result_head': HEAD, 'registered_result_head': HEAD,
      'dirty': False, 'state': 'CLEAN'}
PR = {'number': PR_NUMBER, 'head': {'sha': HEAD}, 'state': 'open',
      'merged': False, 'mergeable': True, 'mergeable_state': 'clean'}


def quota_claim(*, head=HEAD, version=1, state='UNKNOWN',
                reason='QUOTA_OR_USAGE_LIMIT'):
    claim = {'executor_task': 'executor-1', 'pr': PR_NUMBER, 'head_sha': head,
             'version': version, 'state': state, 'review_kind': 'formal',
             'reviewer_task': 'reviewer-1', 'native_session_id': None}
    if reason is not None:
        claim['unknown_reason'] = reason
    return claim


def record(claims, **changes):
    value = {
        'task_id': TASK, 'run_id': RUN, 'record_sha256': 'f' * 64,
        'developer': {'state': 'DEVELOPER_RESPONDED',
                      'provider_profile': 'codex'},
        'completion': {'executor_task_id': 'executor-1',
                       'state': 'WAITING_REVIEW',
                       'evidence': {'result': {'result_head': HEAD}}},
        'published_pr': {'pr': PR_NUMBER, 'head_sha': HEAD},
        'review_dispatch_claim': list(claims),
        'review_repair_claims': [],
        'completion_events': [],
        'remote_test_outcomes': [],
    }
    value.update(changes)
    return value


class Store:
    """A fake TaskStore with the review claims and availability observations."""

    def __init__(self, value, observations=None):
        self.record = copy.deepcopy(value)
        self.observations = copy.deepcopy(observations or {})
        self.calls = []

    def get(self, task_id):
        if task_id != self.record['task_id']:
            raise KeyError(task_id)
        return self.record

    def get_worker_observations(self):
        return self.observations

    def compare_and_update(self, _task_id, *, expected, **changes):
        self.calls.append('compare_and_update')
        self.record.update(copy.deepcopy(changes))
        return self.record


class Dispatch:
    """A fake normal review dispatch: it records each call and its new claim."""

    def __init__(self, store, *, fail_code=None):
        self.store = store
        self.fail_code = fail_code
        self.calls = []

    def __call__(self, *, store, task_id, executor_task, pr_number, version,
                 reviewer=None, **_kwargs):
        self.calls.append({'task_id': task_id, 'executor_task': executor_task,
                           'pr': pr_number, 'version': version,
                           'reviewer': reviewer})
        if self.fail_code is not None:
            error = LLMToolError('Reviewer dispatch refused; details omitted')
            error.review_dispatch_code = self.fail_code
            raise error
        claim = {'executor_task': executor_task, 'pr': pr_number,
                 'head_sha': HEAD, 'version': version, 'state': 'DISPATCHED',
                 'review_kind': 'formal', 'reviewer_task': 'reviewer-2',
                 'native_session_id': 'session-2'}
        self.store.record['review_dispatch_claim'].append(claim)
        return {'state': 'DISPATCHED', 'pr': pr_number, 'head_sha': HEAD,
                'version': version}


def run_advance(store, dispatch, *, get=None, record_result=None):
    get = (lambda _path: []) if get is None else get
    with patch.object(task_advance, '_d6_snapshot', return_value=D6), \
            patch.object(task_advance, '_pr_snapshot', return_value=PR), \
            patch.object(task_advance, '_review_outcomes', return_value=[]), \
            patch.object(task_advance, '_repair_chain_refusal', return_value=None), \
            patch.object(task_advance, '_review_ci_gate',
                         return_value=(None, None)), \
            patch.object(task_advance, '_pr_changed_test_modules',
                         return_value=((), None)), \
            patch.object(review_dispatch, '_select_reviewer',
                         return_value='claude-reviewer'):
        options = {} if record_result is None else {
            'record_review_result_call': record_result}
        return task_advance.advance(
            task_id=TASK, store=store, pr_number=PR_NUMBER, github_get=get,
            dispatch_review_call=dispatch, **options)


def blocked_availability(_store, worker):
    return worker == 'claude-reviewer'


class WaitingWhileBlockedTests(unittest.TestCase):
    def test_usage_limit_reports_a_wait_and_leaves_the_claim_unchanged(self):
        value = record([quota_claim()])
        store = Store(value, {'claude-reviewer': {
            'quota': {'status': 'FAIL', 'fresh_until': RESET_AT}}})
        dispatch = Dispatch(store)
        before = copy.deepcopy(store.record['review_dispatch_claim'])

        with patch.object(task_advance.review_dispatch.worker_availability,
                          'fresh_quota_fail', side_effect=blocked_availability):
            result = run_advance(store, dispatch)

        self.assertEqual(result['step'], task_advance.REVIEW_QUOTA_WAITING_STEP)
        self.assertEqual(dispatch.calls, [])
        self.assertIn(task_advance.REVIEW_QUOTA_WAITING, result['codes'])
        self.assertIn('QUOTA_OR_USAGE_LIMIT', result['codes'])
        self.assertEqual(result['result']['reviewer'], 'claude-reviewer')
        self.assertEqual(result['result']['reset_at'], RESET_AT)
        self.assertIn('QUOTA_OR_USAGE_LIMIT', result['next'])
        self.assertIn(RESET_AT, result['next'])
        self.assertEqual(store.record['review_dispatch_claim'], before)

    def test_wait_without_a_reset_time_still_names_the_usage_limit(self):
        store = Store(record([quota_claim()]))
        dispatch = Dispatch(store)

        with patch.object(task_advance.review_dispatch.worker_availability,
                          'fresh_quota_fail', side_effect=blocked_availability):
            result = run_advance(store, dispatch)

        self.assertEqual(dispatch.calls, [])
        self.assertNotIn('reset_at', result['result'])
        self.assertIn('QUOTA_OR_USAGE_LIMIT', result['next'])


class RedispatchAfterTheBlockClearsTests(unittest.TestCase):
    def test_one_new_version_starts_on_the_same_head(self):
        store = Store(record([quota_claim()]))
        dispatch = Dispatch(store)

        with patch.object(task_advance.review_dispatch.worker_availability,
                          'fresh_quota_fail', return_value=False):
            result = run_advance(store, dispatch)

        self.assertEqual(result['step'], 'DISPATCH_REVIEW')
        self.assertEqual(len(dispatch.calls), 1)
        self.assertEqual(dispatch.calls[0]['version'], 2)
        self.assertEqual(dispatch.calls[0]['reviewer'], 'claude-reviewer')
        claims = store.record['review_dispatch_claim']
        self.assertEqual(len(claims), 2)
        self.assertEqual(claims[0]['state'], 'UNKNOWN')
        self.assertEqual(claims[1]['state'], 'DISPATCHED')
        self.assertEqual(claims[1]['head_sha'], HEAD)
        self.assertEqual(claims[1]['version'], 2)

    def test_second_advance_while_the_new_version_is_in_flight_starts_nothing(self):
        store = Store(record([quota_claim()]))
        dispatch = Dispatch(store)

        with patch.object(task_advance.review_dispatch.worker_availability,
                          'fresh_quota_fail', return_value=False):
            first = run_advance(store, dispatch)
            second = run_advance(
                store, dispatch,
                record_result=lambda **_kwargs: {'state': 'REVIEW_FAIL'})

        self.assertEqual(first['step'], 'DISPATCH_REVIEW')
        self.assertEqual(len(dispatch.calls), 1)
        self.assertNotEqual(second['step'], 'DISPATCH_REVIEW')
        self.assertEqual(len(dispatch.calls), 1)
        self.assertEqual(len(store.record['review_dispatch_claim']), 2)


class OtherClaimsKeepTheirStepTests(unittest.TestCase):
    def test_an_older_head_usage_limit_does_not_start_a_review(self):
        value = record([
            quota_claim(head=OLD_HEAD, version=1),
            quota_claim(version=2, reason='CAUSE_NOT_ESTABLISHED')])
        store = Store(value)
        dispatch = Dispatch(store)

        with patch.object(task_advance.review_dispatch.worker_availability,
                          'fresh_quota_fail', side_effect=blocked_availability):
            result = run_advance(store, dispatch)

        self.assertEqual(result['step'], 'REVIEW_OUTCOME_UNKNOWN')
        self.assertEqual(dispatch.calls, [])
        self.assertEqual(len(store.record['review_dispatch_claim']), 2)

    def test_another_unknown_reason_keeps_the_existing_step(self):
        store = Store(record([quota_claim(reason='CAUSE_NOT_ESTABLISHED')]))
        dispatch = Dispatch(store)

        with patch.object(task_advance.review_dispatch.worker_availability,
                          'fresh_quota_fail', side_effect=blocked_availability):
            result = run_advance(store, dispatch)

        self.assertEqual(result['step'], 'REVIEW_OUTCOME_UNKNOWN')
        self.assertEqual(dispatch.calls, [])
        self.assertEqual(len(store.record['review_dispatch_claim']), 1)

    def test_a_dispatched_claim_keeps_its_record_step(self):
        store = Store(record([quota_claim(state='DISPATCHED', reason=None)]))
        dispatch = Dispatch(store)

        with patch.object(task_advance.review_dispatch.worker_availability,
                          'fresh_quota_fail', side_effect=blocked_availability):
            result = run_advance(
                store, dispatch,
                record_result=lambda **_kwargs: {'state': 'REVIEW_FAIL'})

        self.assertEqual(result['step'], 'RECORD_REVIEW_RESULT')
        self.assertEqual(dispatch.calls, [])


class DispatchGateRefusalTests(unittest.TestCase):
    def test_a_normal_dispatch_refusal_is_reported_and_writes_no_claim(self):
        store = Store(record([quota_claim()]))
        dispatch = Dispatch(store, fail_code='REVIEW_VERSION_RANGE_INVALID')
        before = copy.deepcopy(store.record['review_dispatch_claim'])

        with patch.object(task_advance.review_dispatch.worker_availability,
                          'fresh_quota_fail', return_value=False):
            result = run_advance(store, dispatch)

        self.assertEqual(result['step'], 'DISPATCH_REVIEW')
        self.assertEqual(len(dispatch.calls), 1)
        self.assertIn('REVIEW_VERSION_RANGE_INVALID', result['codes'])
        self.assertEqual(store.record['review_dispatch_claim'], before)


if __name__ == '__main__':
    unittest.main()
