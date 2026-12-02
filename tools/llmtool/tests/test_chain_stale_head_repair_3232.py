"""#3232: a spec correction at an unchanged head can be repaired when no repair changed it.

A PM_SPEC_CORRECTION at an unchanged head carries the lineage's committed work
(#3184), so its own review fails at a head that an earlier Task of the chain
already claimed. When every chain claim on that head ended without a change
(or is FAILED), the head was never repaired and a repair of the correction is
admitted. Any other chain claim on the head keeps REPAIR_HEAD_ALREADY_CLAIMED.
"""
import unittest

from llmtool import review_repair

import test_review_repair as base
import test_no_change_repair_retry_2974 as no_change

ROOT = '1' * 32
STALE_REPAIR = '2' * 32
HEAD = base.HEAD


def setUpModule():
    no_change.setUpModule()


def tearDownModule():
    no_change.tearDownModule()


class _Store:
    def __init__(self, *records):
        self.records = {record['task_id']: record for record in records}

    def task_ids(self):
        return list(self.records)

    def get(self, task_id):
        return self.records[task_id]


def _claim(**overrides):
    claim = {'pr': 7, 'head_sha': HEAD, 'version': 2, 'state': 'DISPATCHED',
             'family': 'pr-7', 'repair_task_id': STALE_REPAIR}
    claim.update(overrides)
    return claim


def _chain(root_claims, repair):
    root = {'task_id': ROOT, 'review_repair_claims': root_claims}
    task = {'task_id': base.TASK, 'continues': ROOT, 'review_repair_claims': []}
    return _Store(root, task, repair), task


class ChainHeadUnrepairedTests(unittest.TestCase):
    def test_no_change_claim_on_a_predecessor_is_unrepaired(self):
        store, task = _chain([_claim()], no_change._empty_answer(STALE_REPAIR))
        self.assertTrue(review_repair._chain_head_unrepaired(store, task, HEAD))

    def test_failed_and_no_change_claims_are_unrepaired(self):
        store, task = _chain([_claim(state='FAILED', repair_task_id='3' * 32), _claim()],
                             no_change._empty_answer(STALE_REPAIR))
        self.assertTrue(review_repair._chain_head_unrepaired(store, task, HEAD))

    def test_other_heads_and_test_claims_are_ignored(self):
        store, task = _chain(
            [_claim(head_sha='d' * 40, repair_task_id='4' * 32),
             _claim(family='pr-7-ec2', repair_task_id='5' * 32), _claim()],
            no_change._empty_answer(STALE_REPAIR))
        self.assertTrue(review_repair._chain_head_unrepaired(store, task, HEAD))

    def test_a_claim_that_changed_or_runs_keeps_the_refusal(self):
        cases = {
            'answer with a change': no_change._empty_answer(STALE_REPAIR, artifact='diff'),
            'running': no_change._ended_without_change(STALE_REPAIR, 'DEVELOPER_DISPATCHING'),
        }
        for name, repair in cases.items():
            with self.subTest(name):
                store, task = _chain([_claim()], repair)
                self.assertFalse(review_repair._chain_head_unrepaired(store, task, HEAD))

    def test_claimed_unknown_and_completed_claims_keep_the_refusal(self):
        for state in ('CLAIMED', 'UNKNOWN', 'COMPLETED'):
            with self.subTest(state=state):
                store, task = _chain([_claim(state=state)],
                                     no_change._empty_answer(STALE_REPAIR))
                self.assertFalse(review_repair._chain_head_unrepaired(store, task, HEAD))

    def test_no_claim_on_the_head_and_read_doubt_keep_the_refusal(self):
        store, task = _chain([_claim(head_sha='d' * 40)], no_change._empty_answer(STALE_REPAIR))
        self.assertFalse(review_repair._chain_head_unrepaired(store, task, HEAD))
        store, task = _chain(['not a claim'], no_change._empty_answer(STALE_REPAIR))
        self.assertFalse(review_repair._chain_head_unrepaired(store, task, HEAD))
        broken = {'task_id': base.TASK, 'continues': ROOT, 'review_repair_claims': []}
        self.assertFalse(review_repair._chain_head_unrepaired(_Store(broken), broken, HEAD))


class CorrectionRepairTests(unittest.TestCase):
    setUp = base.ReviewRepairTests.setUp
    tearDown = base.ReviewRepairTests.tearDown
    dispatch = base.ReviewRepairTests.dispatch
    _confirm_rca = base.ReviewRepairTests._confirm_rca
    _assert_refused = base.ReviewRepairTests._assert_refused

    def _correction_over(self, repair):
        record = self.store.get(base.TASK)
        record['continues'] = ROOT
        root = {'task_id': ROOT, 'review_repair_claims': [
            _claim(pr=base.PR, family=f'pr-{base.PR}', version=2, attempt=2)]}
        self.store = base.TempTaskStore(self.temp.name, [record, root, repair])
        self._confirm_rca()
        record = self.store.get(base.TASK)
        self.store = base.TempTaskStore(self.temp.name, [record, root, repair])

    def test_correction_review_fail_at_a_never_repaired_head_is_repaired(self):
        self._correction_over(no_change._empty_answer(STALE_REPAIR))
        calls = len(self.calls)
        result = self.dispatch()
        claims = self.store.get(base.TASK)['review_repair_claims']
        self.assertEqual([claim['state'] for claim in claims], ['DISPATCHED'])
        self.assertEqual(claims[0]['head_sha'], HEAD)
        self.assertEqual(result['claim']['head_sha'], HEAD)
        self.assertEqual(len(self.calls), calls + 1)

    def test_correction_at_a_head_a_repair_changed_is_still_refused(self):
        self._correction_over(no_change._empty_answer(STALE_REPAIR, artifact='diff'))
        self._assert_refused('REPAIR_HEAD_ALREADY_CLAIMED')


if __name__ == '__main__':
    unittest.main()
