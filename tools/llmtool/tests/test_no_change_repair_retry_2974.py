"""#2974: a repair whose Developer answered without a change can be retried.

A direct-route answer with an empty recorded diff (for example a SPEC_MISMATCH
answer) used to derive RESPONDED, so advance published the unchanged head and
re-reviewed it, and a manual task repair of the same verdict only replayed the
claim. It now derives BLOCKED like Claude's CLAUDE_NO_CHANGES, and a manual
repair of the same verdict retries it as a new counted attempt.

The manual retry also covers a run that ended UNAVAILABLE (a gw-agent
CONTEXT_EXHAUSTED) or OUTPUT_REJECTED, the other states advance retries: an
auto review repair after the first is REVIEW_REPAIR_PM_REQUIRED, so the manual
repair is the only command that can run it again (S-K #3111).
"""
import unittest
from unittest.mock import patch

from llmtool import review_repair, task_advance
from llmtool.errors import LLMToolError

import test_review_repair as base
import test_task_advance as advance_fixture


def setUpModule():
    base.setUpModule()
    advance_fixture.setUpModule()


def tearDownModule():
    advance_fixture.tearDownModule()
    base.tearDownModule()


def _ended_without_change(task_id, state):
    return {'task_id': task_id, 'developer': {'provider_profile': 'gw-agent', 'state': state}}


def _empty_answer(task_id, *, artifact=''):
    return {'task_id': task_id, 'developer': {
        'provider_profile': 'agy', 'state': 'DEVELOPER_RESPONDED',
        'artifact_format': 'unified_diff', 'artifact': artifact}}


class DeriveNoChangeTests(unittest.TestCase):
    def test_empty_direct_diff_is_blocked_and_retried(self):
        record = _empty_answer('1' * 32)
        self.assertEqual(task_advance.derive_repair_state(record), 'BLOCKED')
        head = advance_fixture.HEAD
        claim = {'pr': 17, 'head_sha': head, 'version': 1, 'state': 'DISPATCHED'}
        related = {'events': [{'source': 'REVIEWER', 'source_sha': head, 'version': 1,
                               'outcome': 'REVIEW_FAIL'}],
                   'repair_claims': [{'head_sha': head, 'state': 'DISPATCHED',
                                      'repair_state': task_advance.derive_repair_state(record)}]}
        self.assertEqual(task_advance.decide(
            advance_fixture.base_record(review_dispatch_claim=[claim]), advance_fixture.d6(),
            advance_fixture.PR, related), 'REPAIR_RETRY')
        related['repair_claims'][0]['repair_state'] = 'RESPONDED'
        self.assertEqual(task_advance.decide(
            advance_fixture.base_record(review_dispatch_claim=[claim]), advance_fixture.d6(),
            advance_fixture.PR, related), 'PUBLISH')

    def test_other_responded_answers_stay_responded(self):
        for developer in (
                {'state': 'DEVELOPER_RESPONDED'},
                {'state': 'DEVELOPER_RESPONDED', 'artifact_format': 'unified_diff',
                 'artifact': 'diff --git a/x b/x\n'},
                {'state': 'DEVELOPER_RESPONDED', 'artifact_format': 'unified_diff',
                 'artifact': None},
                {'state': 'DEVELOPER_RESPONDED', 'artifact_format': 'text', 'artifact': ''}):
            with self.subTest(developer=developer):
                self.assertEqual(task_advance.derive_repair_state({'developer': developer}),
                                 'RESPONDED')


class AnsweredWithoutChangeTests(unittest.TestCase):
    def test_reads_the_claim_repair_task(self):
        repair_id = '2' * 32
        store = type('Store', (), {'get': staticmethod(lambda task_id: _empty_answer(task_id))})
        self.assertTrue(review_repair._repair_retry_admitted(
            store, {'repair_task_id': repair_id}))

    def test_unavailable_and_output_rejected_are_admitted(self):
        for state in ('DEVELOPER_UNAVAILABLE', 'DEVELOPER_OUTPUT_REJECTED'):
            with self.subTest(state=state):
                store = type('Store', (), {'get': staticmethod(
                    lambda task_id, state=state: _ended_without_change(task_id, state))})
                self.assertTrue(review_repair._repair_retry_admitted(
                    store, {'repair_task_id': '2' * 32}))

    def test_running_pending_and_unknown_are_not_admitted(self):
        for state in ('DEVELOPER_DISPATCHING', 'DEVELOPER_PENDING',
                      'DEVELOPER_OUTCOME_UNKNOWN', 'DEVELOPER_RESPONDED'):
            with self.subTest(state=state):
                store = type('Store', (), {'get': staticmethod(
                    lambda task_id, state=state: _ended_without_change(task_id, state))})
                self.assertFalse(review_repair._repair_retry_admitted(
                    store, {'repair_task_id': '2' * 32}))

    def test_read_doubt_keeps_the_replay(self):
        def missing(_task_id):
            raise KeyError(_task_id)

        def refused(_task_id):
            raise LLMToolError('unavailable')
        for get in (missing, refused, lambda _task_id: None,
                    lambda _task_id: _empty_answer('3' * 32),
                    lambda task_id: _empty_answer(task_id, artifact='diff')):
            with self.subTest(get=get):
                store = type('Store', (), {'get': staticmethod(get)})
                self.assertFalse(review_repair._repair_retry_admitted(
                    store, {'repair_task_id': '2' * 32}))


class ManualRetryTests(unittest.TestCase):
    setUp = base.ReviewRepairTests.setUp
    tearDown = base.ReviewRepairTests.tearDown
    dispatch = base.ReviewRepairTests.dispatch
    _confirm_rca = base.ReviewRepairTests._confirm_rca

    def _answered(self, *, artifact=None, state=None):
        self.dispatch()
        record = self.store.get(base.TASK)
        first = record['review_repair_claims'][0]
        self.assertEqual(first['state'], 'DISPATCHED')
        repair = (_empty_answer(first['repair_task_id'], artifact=artifact)
                  if state is None else
                  _ended_without_change(first['repair_task_id'], state))
        self.store = base.TempTaskStore(self.temp.name, [record, repair])
        self._confirm_rca()
        record = self.store.get(base.TASK)
        self.store = base.TempTaskStore(self.temp.name, [record, repair])
        return first

    def test_same_verdict_retries_a_no_change_answer(self):
        first = self._answered(artifact='')
        calls = len(self.calls)
        result = self.dispatch()
        claims = self.store.get(base.TASK)['review_repair_claims']
        self.assertEqual([claim['state'] for claim in claims], ['FAILED', 'DISPATCHED'])
        self.assertEqual(result['claim']['attempt'], 2)
        self.assertEqual(claims[0]['repair_task_id'], first['repair_task_id'])
        self.assertNotEqual(claims[1]['repair_task_id'], first['repair_task_id'])
        self.assertEqual(len(self.calls), calls + 1)

    def _assert_retried(self, state):
        first = self._answered(state=state)
        calls = len(self.calls)
        result = self.dispatch()
        claims = self.store.get(base.TASK)['review_repair_claims']
        self.assertEqual([claim['state'] for claim in claims], ['FAILED', 'DISPATCHED'])
        self.assertEqual(result['claim']['attempt'], 2)
        self.assertEqual(claims[0]['repair_task_id'], first['repair_task_id'])
        self.assertNotEqual(claims[1]['repair_task_id'], first['repair_task_id'])
        self.assertEqual(len(self.calls), calls + 1)

    def test_same_verdict_retries_an_unavailable_run(self):
        # S-K #3111: the gw-agent repair ended CONTEXT_EXHAUSTED (UNAVAILABLE).
        self._assert_retried('DEVELOPER_UNAVAILABLE')

    def test_same_verdict_retries_a_rejected_output(self):
        self._assert_retried('DEVELOPER_OUTPUT_REJECTED')

    def test_same_verdict_still_replays_a_running_repair(self):
        first = self._answered(state='DEVELOPER_DISPATCHING')
        calls = len(self.calls)
        result = self.dispatch()
        claims = self.store.get(base.TASK)['review_repair_claims']
        self.assertTrue(result['replayed'])
        self.assertEqual(result['repair_task_id'], first['repair_task_id'])
        self.assertEqual([claim['state'] for claim in claims], ['DISPATCHED'])
        self.assertEqual(len(self.calls), calls)

    def test_same_verdict_still_replays_an_answer_with_a_change(self):
        first = self._answered(artifact='diff --git a/x b/x\n')
        calls = len(self.calls)
        result = self.dispatch()
        claims = self.store.get(base.TASK)['review_repair_claims']
        self.assertTrue(result['replayed'])
        self.assertEqual(result['repair_task_id'], first['repair_task_id'])
        self.assertEqual([claim['state'] for claim in claims], ['DISPATCHED'])
        self.assertEqual(len(self.calls), calls)

    def test_auto_repair_is_unchanged(self):
        # An auto repair never takes the new retry: with this chain's only
        # claim it keeps the existing auto replay and opens no new attempt.
        first = self._answered(artifact='')
        before = self.store.get(base.TASK)['review_repair_claims']
        calls = len(self.calls)
        with patch.object(review_repair, '_delegate_repair') as delegate:
            result = self.dispatch(auto=True)
            delegate.assert_not_called()
        self.assertTrue(result['replayed'])
        self.assertEqual(result['repair_task_id'], first['repair_task_id'])
        self.assertEqual(self.store.get(base.TASK)['review_repair_claims'], before)
        self.assertEqual(len(self.calls), calls)


if __name__ == '__main__':
    unittest.main()
