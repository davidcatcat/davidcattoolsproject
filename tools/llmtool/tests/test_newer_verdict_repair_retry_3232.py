"""#3232: a newer verdict on an unchanged head must not strand a no-change repair.

A manual repair of the same verdict retries a repair whose run ended without a
change (#2974). When a newer formal verdict is posted on the same, unchanged
head, the claim no longer matches by version and was refused
REPAIR_HEAD_ALREADY_CLAIMED with no legal command. The manual repair now
retries it the same way: the old claim becomes FAILED and a new counted claim
carries the newer verdict.
"""
import unittest
from unittest.mock import patch

from llmtool import review_repair

import test_review_repair as base
import test_no_change_repair_retry_2974 as no_change


def setUpModule():
    no_change.setUpModule()


def tearDownModule():
    no_change.tearDownModule()


def _newer(_path):
    return [base._comment(version=1, comment_id=9), base._comment(version=2, comment_id=10)]


class NewerVerdictRetryTests(unittest.TestCase):
    setUp = base.ReviewRepairTests.setUp
    tearDown = base.ReviewRepairTests.tearDown
    dispatch = base.ReviewRepairTests.dispatch
    _confirm_rca = base.ReviewRepairTests._confirm_rca
    _assert_refused = base.ReviewRepairTests._assert_refused

    def _answered_then_newer_verdict(self, *, state=None, artifact=''):
        self.dispatch()
        record = self.store.get(base.TASK)
        first = record['review_repair_claims'][0]
        self.assertEqual((first['state'], first['version']), ('DISPATCHED', 1))
        repair = (no_change._empty_answer(first['repair_task_id'], artifact=artifact)
                  if state is None else
                  no_change._ended_without_change(first['repair_task_id'], state))
        self.store = base.TempTaskStore(self.temp.name, [record, repair])
        self._confirm_rca()
        record = self.store.get(base.TASK)
        record['review_dispatch_claim'][0]['version'] = 2
        self.store = base.TempTaskStore(self.temp.name, [record, repair])
        return first

    def _assert_retried(self, first):
        calls = len(self.calls)
        result = self.dispatch(github_get=_newer)
        claims = self.store.get(base.TASK)['review_repair_claims']
        self.assertEqual([claim['state'] for claim in claims], ['FAILED', 'DISPATCHED'])
        self.assertEqual(claims[0]['repair_task_id'], first['repair_task_id'])
        self.assertNotEqual(claims[1]['repair_task_id'], first['repair_task_id'])
        self.assertEqual(claims[1]['version'], 2)
        self.assertEqual(result['claim']['attempt'], 2)
        self.assertEqual(len(self.calls), calls + 1)

    def test_newer_verdict_retries_a_no_change_answer(self):
        self._assert_retried(self._answered_then_newer_verdict(artifact=''))

    def test_newer_verdict_retries_an_unavailable_or_rejected_run(self):
        for state in ('DEVELOPER_UNAVAILABLE', 'DEVELOPER_OUTPUT_REJECTED'):
            with self.subTest(state=state):
                self.tearDown()
                self.setUp()
                self._assert_retried(self._answered_then_newer_verdict(state=state))

    def test_newer_verdict_still_refuses_a_running_repair(self):
        self._answered_then_newer_verdict(state='DEVELOPER_DISPATCHING')
        before = self.store.get(base.TASK)['review_repair_claims']
        calls = len(self.calls)
        self._assert_refused('REPAIR_HEAD_ALREADY_CLAIMED', github_get=_newer)
        self.assertEqual(self.store.get(base.TASK)['review_repair_claims'], before)
        self.assertEqual(len(self.calls), calls)

    def test_newer_verdict_still_refuses_an_answer_with_a_change(self):
        self._answered_then_newer_verdict(artifact='diff --git a/x b/x\n')
        before = self.store.get(base.TASK)['review_repair_claims']
        self._assert_refused('REPAIR_HEAD_ALREADY_CLAIMED', github_get=_newer)
        self.assertEqual(self.store.get(base.TASK)['review_repair_claims'], before)

    def test_auto_repair_does_not_take_the_retry(self):
        self._answered_then_newer_verdict(artifact='')
        before = self.store.get(base.TASK)['review_repair_claims']
        with patch.object(review_repair, '_delegate_repair') as delegate:
            with self.assertRaises(Exception):
                self.dispatch(auto=True, github_get=_newer)
            delegate.assert_not_called()
        self.assertEqual(self.store.get(base.TASK)['review_repair_claims'], before)


class StaleRetryHeadClaimTests(unittest.TestCase):
    HEAD = 'a' * 40

    def _store(self, developer_state='DEVELOPER_UNAVAILABLE'):
        return type('Store', (), {'get': staticmethod(
            lambda task_id: no_change._ended_without_change(task_id, developer_state))})

    def _claim(self, **overrides):
        claim = {'pr': 7, 'head_sha': self.HEAD, 'version': 1, 'state': 'DISPATCHED',
                 'repair_task_id': '2' * 32}
        claim.update(overrides)
        return claim

    def test_admits_one_older_dispatched_claim(self):
        claim = self._claim()
        self.assertIs(review_repair._stale_retry_head_claim(
            self._store(), [claim], 7, self.HEAD, 2), claim)

    def test_refuses_every_other_shape(self):
        cases = {
            'same version': ([self._claim()], 1),
            'newer claim': ([self._claim(version=3)], 2),
            'non-int version': ([self._claim(version='1')], 2),
            'claimed': ([self._claim(state='CLAIMED')], 2),
            'unknown': ([self._claim(state='UNKNOWN')], 2),
            'two live': ([self._claim(), self._claim(repair_task_id='3' * 32)], 2),
            'other head': ([self._claim(head_sha='b' * 40)], 2),
            'other pr': ([self._claim(pr=8)], 2),
        }
        for name, (claims, version) in cases.items():
            with self.subTest(name):
                self.assertIsNone(review_repair._stale_retry_head_claim(
                    self._store(), claims, 7, self.HEAD, version))

    def test_refuses_a_running_repair(self):
        self.assertIsNone(review_repair._stale_retry_head_claim(
            self._store('DEVELOPER_DISPATCHING'), [self._claim()], 7, self.HEAD, 2))


if __name__ == '__main__':
    unittest.main()
