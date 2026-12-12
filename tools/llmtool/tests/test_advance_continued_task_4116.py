"""#4116: advance refuses a Task that another live Task continues.

The continuation chain is followed forward through ``continues`` links. The
newest live Task is named so the PM can rerun the step there. An abandoned
continuation does not hold the Task, and doubt (a fork of two live
continuations, a loop, an unreadable record) refuses without naming a Task.
All values are synthetic; no git, GitHub or provider call is made.
"""

import copy
import json
import unittest
from unittest.mock import Mock, patch

from llmtool import task_advance
from llmtool.errors import LLMToolError

import test_task_advance as advance_fixture


def setUpModule():
    advance_fixture.setUpModule()


def tearDownModule():
    advance_fixture.tearDownModule()


HEAD = advance_fixture.HEAD
A, B, C, R = ('a' * 32, 'b' * 32, 'c' * 32, 'd' * 32)
CODE = task_advance.TASK_ADVANCE_CONTINUED


class _Store:
    """Reads every stored Task; a write fails the test."""

    def __init__(self, *records):
        self.records = {record['task_id']: copy.deepcopy(record)
                        for record in records}
        self.unreadable = set()
        self.writes = []

    def get(self, task_id):
        if task_id in self.unreadable:
            raise LLMToolError('synthetic unreadable record')
        return copy.deepcopy(self.records[task_id])

    def task_ids(self):
        return list(self.records)

    def record_published_pr(self, *args):
        self.writes.append(('record_published_pr', args))

    def compare_and_update(self, *args, **kwargs):
        self.writes.append(('compare_and_update', args, kwargs))
        raise AssertionError('a refusal must write nothing')


def record(task_id, continues=None, **changes):
    value = advance_fixture.base_record(task_id=task_id, **changes)
    value.pop('completion', None)
    if continues is not None:
        value['continues'] = continues
    return value


def chain_store():
    return _Store(record(A), record(B, continues=A), record(C, continues=B))


class AdvanceContinuedTaskTests(unittest.TestCase):
    def advance(self, store, task_id, **options):
        publish = Mock(return_value={'pr': 17, 'head': HEAD})
        with patch.object(task_advance, '_publish_task', publish):
            result = task_advance.advance(task_id=task_id, store=store, **options)
        return result, publish

    def test_advance_on_a_and_b_names_c_and_c_advances(self):
        store = chain_store()
        for task_id in (A, B):
            with self.subTest(task_id=task_id):
                result, publish = self.advance(store, task_id)
                self.assertEqual(result['step'], 'REFUSED')
                self.assertEqual(result['codes'], [CODE])
                self.assertEqual(result['result'], {'continued_task_id': C})
                publish.assert_not_called()
        self.assertEqual(store.writes, [])
        result, publish = self.advance(store, C)
        self.assertNotIn(CODE, result.get('codes', []))
        publish.assert_called_once()

    def test_merge_and_plan_refuse_with_the_same_code_and_task(self):
        store = chain_store()
        merged = task_advance.advance(task_id=A, store=store, merge=True)
        self.assertEqual(merged['step'], 'MERGE_REFUSED')
        self.assertEqual(merged['codes'], [CODE])
        self.assertEqual(merged['result'], {'continued_task_id': C})
        planned = task_advance.plan_advance(task_id=A, store=store)
        self.assertEqual(planned['step'], 'REFUSED')
        self.assertEqual(planned['codes'], [CODE])
        self.assertEqual(planned['result'], {'continued_task_id': C})

    def test_abandoned_only_continuation_advances_as_on_main(self):
        store = _Store(record(A),
                       record(B, continues=A, abandonment={'reason': 'synthetic'}))
        result, publish = self.advance(store, A)
        self.assertNotIn(CODE, result.get('codes', []))
        publish.assert_called_once()

    def test_review_repair_task_without_continues_advances_as_on_main(self):
        store = _Store(
            record(A, review_repair_claims=[{
                'pr': 17, 'head_sha': HEAD, 'state': 'DISPATCHED',
                'repair_task_id': R}]),
            record(R))
        for task_id in (A, R):
            with self.subTest(task_id=task_id):
                result, publish = self.advance(store, task_id)
                self.assertNotIn(CODE, result.get('codes', []))
                publish.assert_called_once()

    def test_two_live_continuations_refuse_without_naming_a_task(self):
        store = _Store(record(A), record(B, continues=A), record(C, continues=A))
        before = copy.deepcopy(store.records)
        result, publish = self.advance(store, A)
        self.assertEqual(result['step'], 'REFUSED')
        self.assertEqual(result['codes'], [CODE])
        self.assertIsNone(result['result'])
        self.assertEqual(result['next'], 'REFUSED')
        self.assertNotIn(B, json.dumps(result))
        self.assertNotIn(C, json.dumps(result))
        publish.assert_not_called()
        self.assertEqual(store.records, before)
        self.assertEqual(store.writes, [])

    def test_unreadable_chain_record_refuses_without_naming_a_task(self):
        store = _Store(record(A), record(B, continues=A))
        store.unreadable.add(B)
        result, publish = self.advance(store, A)
        self.assertEqual(result['codes'], [CODE])
        self.assertIsNone(result['result'])
        self.assertNotIn(B, json.dumps(result))
        publish.assert_not_called()
        self.assertEqual(store.writes, [])

    def test_a_loop_refuses_without_naming_a_task(self):
        store = _Store(record(A, continues=B), record(B, continues=A))
        result, publish = self.advance(store, A)
        self.assertEqual(result['codes'], [CODE])
        self.assertIsNone(result['result'])
        self.assertNotIn(B, json.dumps(result))
        publish.assert_not_called()
        self.assertEqual(store.writes, [])


if __name__ == '__main__':
    unittest.main()
