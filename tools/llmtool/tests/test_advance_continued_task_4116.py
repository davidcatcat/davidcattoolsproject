"""#4116: advance refuses a Task that another live Task continues.

The continuation chain is followed forward through ``continues`` links. The
newest live Task is named so the PM can rerun the step there. An abandoned
continuation does not hold the Task unless a live Task lies below it. Doubt (a
fork of two live continuations, a loop, an unreadable record) refuses without
naming a Task. The second check at each outside action is pinned too. #4116 follow-up:
a check that cannot be made (an unreadable record, a continues lock busy past
its wait) answers TASK_ADVANCE_CONTINUATION_UNCHECKED, never the continued
code, and takes no outside action. All values are synthetic; no git, GitHub or
provider call is made.
"""

import copy
import contextlib
import json
import unittest
from unittest.mock import Mock, patch

from llmtool import lineage_counts, task_advance
from llmtool import task_store as task_store_module
from llmtool.errors import LLMToolError

import test_task_advance as advance_fixture


def setUpModule():
    advance_fixture.setUpModule()


def tearDownModule():
    advance_fixture.tearDownModule()


HEAD = advance_fixture.HEAD
A, B, C, R = ('a' * 32, 'b' * 32, 'c' * 32, 'd' * 32)
CODE = task_advance.TASK_ADVANCE_CONTINUED
UNCHECKED = task_advance.TASK_ADVANCE_CONTINUATION_UNCHECKED


@contextlib.contextmanager
def continues_lock_held_elsewhere(store):
    """A record-pm continues lock held across the advance; the check's wait is short."""
    with patch.object(task_store_module, 'LINEAGE_LOCK_TIMEOUT_SECONDS', 0.05), \
         lineage_counts.continues_lock(store):
        yield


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


class _MergeStore(_Store):
    """Reads every stored Task and applies merge-claim writes."""

    def compare_and_update(self, task_id, **kwargs):
        self.writes.append(('compare_and_update', task_id, kwargs))
        updates = {key: copy.deepcopy(value) for key, value in kwargs.items()
                   if key != 'expected'}
        self.records[task_id].update(updates)
        return self.records[task_id]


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

    def test_a_live_task_below_an_abandoned_continuation_is_named(self):
        store = _Store(record(A),
                       record(B, continues=A, abandonment={'reason': 'synthetic'}),
                       record(C, continues=B))
        for merge in (False, True):
            with self.subTest(merge=merge):
                result, publish = self.advance(store, A, merge=merge)
                self.assertEqual(result['step'],
                                 'MERGE_REFUSED' if merge else 'REFUSED')
                self.assertEqual(result['codes'], [CODE])
                self.assertEqual(result['result'], {'continued_task_id': C})
                publish.assert_not_called()
        self.assertEqual(store.writes, [])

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

    def test_unreadable_record_answers_unchecked_not_continued(self):
        # #4116 follow-up: an unreadable record means the check was not made; the answer
        # is its own code, never the continued code, and nothing is done.
        store = _Store(record(A), record(B, continues=A))
        store.unreadable.add(B)
        for merge in (False, True):
            with self.subTest(merge=merge):
                result, publish = self.advance(store, A, merge=merge)
                self.assertEqual(result['step'],
                                 'MERGE_REFUSED' if merge else 'REFUSED')
                self.assertEqual(result['codes'], [UNCHECKED])
                self.assertIsNone(result['result'])
                self.assertNotIn(B, json.dumps(result))
                publish.assert_not_called()
        self.assertEqual(store.writes, [])
        # Once the record reads again, the same advance gives the real answer.
        store.unreadable.clear()
        result, publish = self.advance(store, A)
        self.assertEqual(result['codes'], [CODE])
        self.assertEqual(result['result'], {'continued_task_id': B})
        publish.assert_not_called()

    def test_a_loop_refuses_without_naming_a_task(self):
        store = _Store(record(A, continues=B), record(B, continues=A))
        result, publish = self.advance(store, A)
        self.assertEqual(result['codes'], [CODE])
        self.assertIsNone(result['result'])
        self.assertNotIn(B, json.dumps(result))
        publish.assert_not_called()
        self.assertEqual(store.writes, [])


class AdvanceActionContinuationTests(unittest.TestCase):
    """#4116: the second check runs immediately before an outside action."""

    def advance_to_publish(self, store, outside, *, after_start=None):
        def publish_task(_record, _d6, _executor, *, git_runner=None, **_kwargs):
            git_runner('/repo/task', ['push', 'origin', 'HEAD:refs/heads/feat'])
            return {'pr': 17, 'head': HEAD}

        binding = {'root': '/repo/task', 'common_dir': '/repo/.git',
                   'branch': 'feat/test', 'task_id': 'executor',
                   'result_head': HEAD, 'recorded_result_head': HEAD,
                   'dirty': False, 'state': 'CLEAN'}

        def snapshot(*_args, **_kwargs):
            if after_start is not None:
                after_start()
            return binding

        # The PR-recovery read is not the guarded action under test; without
        # this patch that read would run before the action and be counted.
        with patch.object(task_advance, '_publish_task', publish_task), \
             patch.object(task_advance, '_d6_snapshot', side_effect=snapshot), \
             patch.object(task_advance, '_find_published_pr', return_value=None), \
             patch.object(task_advance, '_review_outcomes', return_value=[]), \
             patch.object(task_advance.task_submission_cli,
                          '_continuation_repair_members', return_value=[]):
            return task_advance.advance(
                task_id=A, store=store, publish_git_runner=outside,
                publish_gh_runner=outside)

    def test_a_continuation_recorded_between_start_and_action_refuses_it(self):
        store = _Store(advance_fixture.base_record(task_id=A))
        outside = Mock()
        result = self.advance_to_publish(
            store, outside,
            after_start=lambda: store.records.__setitem__(
                B, record(B, continues=A)))
        self.assertEqual((result['step'], result['codes'], result['result']),
                         ('REFUSED', [CODE], None))
        self.assertIn(B, store.records)
        outside.assert_not_called()
        self.assertEqual(store.writes, [])

    def test_a_busy_continues_lock_answers_unchecked_and_takes_no_action(self):
        store = _Store(advance_fixture.base_record(task_id=A))
        outside = Mock()
        with continues_lock_held_elsewhere(store):
            result = self.advance_to_publish(store, outside)
        self.assertEqual((result['step'], result['codes'], result['result']),
                         ('REFUSED', [UNCHECKED], None))
        outside.assert_not_called()
        self.assertEqual(store.writes, [])

    def test_an_unreadable_record_at_the_action_answers_unchecked(self):
        store = _Store(advance_fixture.base_record(task_id=A), record(R))
        outside = Mock()
        result = self.advance_to_publish(
            store, outside, after_start=lambda: store.unreadable.add(R))
        self.assertEqual((result['step'], result['codes'], result['result']),
                         ('REFUSED', [UNCHECKED], None))
        outside.assert_not_called()
        self.assertEqual(store.writes, [])


class AdvanceMergeActionContinuationTests(unittest.TestCase):
    """#4116: the merge's outside action takes the same second check."""

    def merge_advance(self, store, outside, *, after_start=None, lock_refuses=False):
        pr = {'number': 17, 'head': {'sha': HEAD}, 'state': 'open',
              'merged': False, 'mergeable': True}

        def snapshot(*_args, **_kwargs):
            if after_start is not None:
                after_start()
            return advance_fixture.d6()

        with contextlib.ExitStack() as stack:
            stack.enter_context(patch.object(task_advance, '_d6_snapshot',
                                             side_effect=snapshot))
            stack.enter_context(patch.object(task_advance, '_pr_snapshot',
                                             return_value=pr))
            stack.enter_context(patch.object(task_advance, '_review_outcomes',
                                             return_value=[]))
            # The merge gates themselves are already covered elsewhere; this
            # test reaches the merge claim so the continuation check can refuse.
            stack.enter_context(patch.object(task_advance, '_merge_pass_claim',
                                             return_value=1))
            stack.enter_context(patch.object(task_advance, '_merge_security_claim',
                                             return_value=None))
            stack.enter_context(patch.object(task_advance, '_merge_checks',
                                             return_value=None))
            stack.enter_context(patch.object(task_advance, '_merge_main_gate',
                                             return_value=(None, 0)))
            if lock_refuses:
                stack.enter_context(continues_lock_held_elsewhere(store))
            return task_advance.advance(
                task_id=A, store=store, merge=True, pr_number=17,
                github_get=lambda _path: pr, publish_gh_runner=outside,
                merge_gh_runner=outside)

    def test_a_continuation_recorded_before_the_merge_refuses_it_without_a_claim(self):
        store = _Store(advance_fixture.base_record(task_id=A))
        outside = Mock()
        result = self.merge_advance(
            store, outside,
            after_start=lambda: store.records.__setitem__(
                B, record(B, continues=A)))
        self.assertEqual((result['step'], result['codes'], result['result']),
                         ('REFUSED', [CODE], None))
        self.assertNotIn('merge_attempt', store.records[A])
        outside.assert_not_called()
        self.assertEqual(store.writes, [])

    def test_a_busy_continues_lock_refuses_the_merge_as_unchecked(self):
        store = _Store(advance_fixture.base_record(task_id=A))
        outside = Mock()
        result = self.merge_advance(store, outside, lock_refuses=True)
        self.assertEqual((result['step'], result['codes'], result['result']),
                         ('REFUSED', [UNCHECKED], None))
        self.assertNotIn('merge_attempt', store.records[A])
        outside.assert_not_called()
        self.assertEqual(store.writes, [])

    def test_a_continuation_recorded_after_the_claim_does_not_stop_the_merge(self):
        # The merge claim write binds the record's own digest; the fixture needs
        # the production record's record_sha256 to reach the merge command.
        store = _MergeStore(dict(advance_fixture.base_record(task_id=A),
                                 record_sha256='0' * 64))
        claimed_state = []

        def outside(_root, args, *_rest, **_kwargs):
            if args[:2] == ['pr', 'merge']:
                claimed_state.append(
                    copy.deepcopy(store.records[A]['merge_attempt']['state']))
                store.records[B] = record(B, continues=A)
            return Mock(returncode=0)

        result = self.merge_advance(store, outside)
        self.assertEqual(result['step'], 'MERGED')
        self.assertEqual(claimed_state, ['CLAIMED'])
        self.assertIn(B, store.records)
        self.assertEqual(store.records[A]['merge_attempt']['state'], 'MERGED')

    def test_the_merge_command_is_not_passed_through_the_continuation_check(self):
        calls = []
        runner = Mock(return_value=Mock(returncode=0))
        guarded = task_advance._guarded_runner(
            lambda **_kwargs: calls.append(True), runner, gh=True)
        guarded('/repo/task', ['pr', 'merge', '17', '--squash',
                               '--match-head-commit', HEAD])
        self.assertEqual(calls, [])
        runner.assert_called_once()


if __name__ == '__main__':
    unittest.main()
