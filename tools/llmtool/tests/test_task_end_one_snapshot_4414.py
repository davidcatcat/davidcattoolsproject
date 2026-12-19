"""#4414 / #4380 option A1: one Task-records snapshot per worktree cleanup.

One ``end_task_worktrees`` call reads ``task_records`` once, at the first name
that needs it, plus once more just before each worktree it removes; a kept
name never reads the store again.  A record written between the snapshot and
a removal turns that removal into a keep.  The line map and the
worktree-name -> users map are built once per look.

The tests are hermetic: the registry, Task records, fact finder and removal
are injected, so no real D6, Git worktree, process or network is used.  No
password-, API-key-, token- or other credential-shaped string is used.
"""

from pathlib import Path
import sys
import unittest
from unittest.mock import patch

_LLMTOOL_ROOT = Path(__file__).resolve().parent.parent
if str(_LLMTOOL_ROOT) not in sys.path:
    sys.path.insert(0, str(_LLMTOOL_ROOT))

from llmtool import task_end_worktrees as tew


NAMES = ('wt-dev', 'wt-review-1', 'wt-review-2')
MERGE_EVENT = {'source': 'GITHUB', 'marker_type': 'merge',
               'marker_status': 'MERGED'}


def _ended_record():
    return {'task_id': 'task-root', 'completion_events': [dict(MERGE_EVENT)],
            'completion': {'executor_task_id': NAMES[0]},
            'review_dispatch_claim': [{'reviewer_task': name}
                                      for name in NAMES[1:]]}


class _World:
    """The injected cleanup world; it counts every look at the Task store."""

    def __init__(self, in_use=()):
        self.store = [_ended_record()]
        self.in_use = set(in_use)
        self.looks = 0
        self.unreadable_after = None
        self.removed = []
        self.on_facts = None

    def task_records(self):
        self.looks += 1
        if self.unreadable_after is not None and self.looks > self.unreadable_after:
            raise RuntimeError('synthetic store read failure')
        return list(self.store)

    def facts(self, name, _root, ended_task_id, records):
        if self.on_facts is not None:
            self.on_facts(name)
        return {'all_tasks_ended': tew._all_tasks_ended(name, records, ended_task_id),
                'process_in_use': name in self.in_use,
                'keep_as_evidence': tew._is_evidence(records, name),
                'unique_commits': False,
                'unsaved_changes': False}

    def remove(self, names, _discard):
        self.removed.extend(names)
        return {name: {'result': 'REMOVED'} for name in names}

    def run(self):
        environment = tew.EndEnvironment(
            lambda name: {'schema_version': 1, 'task_id': name,
                          'root_realpath': '/tasks/' + name},
            self.task_records, self.facts, lambda name, root: None,
            lambda name, saved: False, self.remove)
        result = tew.end_task_worktrees(_ended_record(), environment)
        return [(item.name, item.result, item.reason) for item in result.outcomes]


class OneSnapshotTests(unittest.TestCase):
    def test_store_is_read_once_plus_once_per_removed_worktree(self):
        cases = {
            'none_removed': (set(NAMES), 1, []),
            'one_removed': (set(NAMES[1:]), 2, [NAMES[0]]),
            'all_removed': (set(), 1 + len(NAMES), list(NAMES)),
        }
        for label, (in_use, looks, removed) in cases.items():
            with self.subTest(case=label):
                world = _World(in_use)
                outcomes = world.run()
                self.assertEqual(world.looks, looks)
                self.assertEqual(world.removed, removed)
                self.assertEqual(outcomes, [
                    (name, tew.KEPT, tew.REASON_PROCESS_IN_USE) if name in in_use
                    else (name, tew.DELETED, None) for name in NAMES])

    def test_line_and_users_maps_are_built_once_per_snapshot(self):
        world = _World(set(NAMES))
        with patch.object(tew, '_build_task_lines',
                          wraps=tew._build_task_lines) as lines, \
                patch.object(tew, '_build_users_map',
                             wraps=tew._build_users_map) as users:
            world.run()
        self.assertEqual((world.looks, lines.call_count, users.call_count),
                         (1, 1, 1))

    def test_a_record_written_after_the_snapshot_keeps_that_worktree(self):
        world = _World()

        def write_open_task(name):
            if name == NAMES[0]:
                world.store.append({'task_id': 'task-open',
                                    'completion': {'executor_task_id': NAMES[0]}})

        world.on_facts = write_open_task
        outcomes = world.run()
        self.assertEqual(outcomes, [
            (NAMES[0], tew.KEPT, tew.REASON_TASK_UNFINISHED),
            (NAMES[1], tew.DELETED, None), (NAMES[2], tew.DELETED, None)])
        self.assertEqual(world.removed, list(NAMES[1:]))
        self.assertEqual(world.looks, 1 + len(NAMES))

    def test_an_unreadable_fresh_look_keeps_the_worktree(self):
        world = _World(set(NAMES[1:]))
        world.unreadable_after = 1
        outcomes = world.run()
        self.assertEqual(outcomes[0], (NAMES[0], tew.KEPT, tew.REASON_FACT_UNKNOWN))
        self.assertEqual(world.removed, [])
        self.assertEqual(world.looks, 2)


if __name__ == '__main__':
    unittest.main()
