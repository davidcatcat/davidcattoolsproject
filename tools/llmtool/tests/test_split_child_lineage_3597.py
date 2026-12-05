"""#3597: a split child may not already belong to another lineage.

A D3 split was accepted for a Task that had already been recorded as the
successor of another lineage (``continues``), so one Task became both a
continuation and a split child.  The TaskStore reservation write, under the
child's lock, is the authoritative check; the CLI preflight must never be the
only defence.

The two refusal cases use the real store and assert that no record changed:
a continuation successor and a member of another lineage.  The two unchanged
cases run the normal split and a replacement split (``replaces``) through the
real D3 adapter.
"""
import hashlib
import tempfile
import unittest
from pathlib import Path

from llmtool import repair_policy
from llmtool import task_store
from llmtool import task_submission_cli as cli
from llmtool.errors import LLMToolError
from llmtool.task_store import TaskStore, new_id, record_lineage

MAIN = 'e' * 40
PM = 'pm-split-child-3597-test'
AT = '2026-11-13T00:00:00Z'


class SplitChildLineageCase(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.store = TaskStore(Path(temp.name).resolve() / 'tasks')
        self.child_max = repair_policy.load_policy()['child_max']
        self.assertGreaterEqual(self.child_max, 2)

    def task(self, continues=None):
        request = 'Bounded split child lineage test Task.'
        task = cli._record(new_id(), new_id(), PM, 'pm-profile', request,
                           state='PM_RESPONDED', provider_type='openai-compatible',
                           model='pm-model', backend='NO_NATIVE_SESSION_ID_EXPOSED',
                           request_sha=hashlib.sha256(request.encode()).hexdigest())
        task.update(pm_route_binding={'type': 'openai-compatible', 'model': 'pm-model',
                                      'base_url': None}, response='PM reply.')
        if continues is not None:
            task['continues'] = continues
        self.store.create(task)
        return task['task_id']

    def member(self, root, kind='child'):
        task_id = self.task()
        record_lineage(self.store, task_id, {
            'lineage_id': root, 'kind': kind, 'parent': root, 'replaces': [],
            'state': 'OPEN', 'reason': None, 'base_sha': MAIN, 'recorded_at': AT})
        return task_id

    def reservation(self, root, op, *, replaces=()):
        return {'lineage_id': root, 'kind': 'child', 'parent': root,
                'replaces': list(replaces), 'state': 'PENDING', 'reason': None,
                'base_sha': MAIN, 'recorded_at': AT, 'split_op': op}

    def reserve(self, root, child, *, replaces=()):
        return task_store.reserve_split_child(
            self.store, child, self.reservation(root, new_id(), replaces=replaces),
            expected_sha256=self.digests(child)[child])

    def split(self, root, children, **kwargs):
        return cli.lineage_split(self.store, root, list(children), pm_session=PM,
                                 reason='Review FAIL 3.',
                                 main_sha_reader=lambda: MAIN, **kwargs)

    def digests(self, *task_ids):
        return {task_id: self.store.get(task_id)['record_sha256'] for task_id in task_ids}

    def assert_unchanged(self, digests):
        self.assertEqual(self.digests(*digests), digests)

    def refused(self, code, call):
        with self.assertRaises(LLMToolError) as caught:
            call()
        self.assertEqual(getattr(caught.exception, 'task_store_error_code', None) or
                         str(caught.exception), code)


class ContinuationPredecessorRefusalTests(SplitChildLineageCase):
    def test_the_store_refuses_a_continuation_successor_as_a_split_child(self):
        root, predecessor = self.task(), self.task()
        child = self.task(continues=predecessor)
        before = self.digests(root, predecessor, child)

        self.refused('LINEAGE_MEMBER_INVALID', lambda: self.reserve(root, child))

        self.assert_unchanged(before)
        for task_id in (root, child):
            self.assertNotIn('lineage', self.store.get(task_id))
        self.assertEqual(self.store.get(child)['continues'], predecessor)

    def test_the_d3_split_refuses_the_same_child_without_writing_any_record(self):
        root, predecessor = self.task(), self.task()
        child = self.task(continues=predecessor)
        before = self.digests(root, predecessor, child)

        self.refused('LINEAGE_MEMBER_INVALID', lambda: self.split(root, [child]))

        self.assert_unchanged(before)
        self.assertNotIn('lineage', self.store.get(root))
        self.assertNotIn('lineage', self.store.get(child))
        self.assertEqual(self.store.get(child)['continues'], predecessor)


class AnotherLineageRefusalTests(SplitChildLineageCase):
    def test_the_store_refuses_a_member_of_another_lineage_as_a_split_child(self):
        other_root, root = self.task(), self.task()
        child = self.member(other_root)
        before = self.digests(root, other_root, child)

        self.refused('TASK_LINEAGE_TRANSITION_INVALID',
                     lambda: self.reserve(root, child))

        self.assert_unchanged(before)
        self.assertNotIn('lineage', self.store.get(root))
        self.assertEqual(self.store.get(child)['lineage']['lineage_id'], other_root)


class UnchangedSplitTests(SplitChildLineageCase):
    def test_a_normal_split_still_creates_open_children(self):
        root, first, second = self.task(), self.task(), self.task()

        result = self.split(root, [first, second])

        self.assertEqual((result['state'], result['base_sha'], result['children']),
                         ('PARKED', MAIN, [first, second]))
        self.assertEqual(self.store.get(root)['lineage']['state'], 'PARKED')
        for child in (first, second):
            line = self.store.get(child)['lineage']
            self.assertEqual((line['kind'], line['parent'], line['state'], line['base_sha']),
                             ('child', root, 'OPEN', MAIN))

    def test_a_replacement_split_that_replaces_an_earlier_child_still_works(self):
        root, first = self.task(), self.task()
        self.split(root, [first])
        replacement = self.task()

        result = self.split(root, [replacement], replaces=[first])

        self.assertEqual((result['state'], result['children']),
                         ('PARKED', [replacement]))
        line = self.store.get(replacement)['lineage']
        self.assertEqual((line['kind'], line['parent'], line['state'], line['replaces']),
                         ('child', root, 'OPEN', [first]))
        self.assertEqual(self.store.get(first)['lineage']['state'], 'OPEN')


if __name__ == '__main__':
    unittest.main()
