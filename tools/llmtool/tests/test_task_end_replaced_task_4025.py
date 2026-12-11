"""Issue #4025: a replaced Task's worktrees are cleaned up at its D6 stop.

A Task that a correction supersedes never merges itself; at the successor's
merge llmtool marks it ``merged_into`` the successor Task and PR.  When an
advance on such a Task stops with D6_BINDING_UNAVAILABLE and the successor's
own merge is on record, the end-of-Task cleanup runs for the replaced Task's
worktrees with the successor as the Task that ended.  A mark that names a
Task without a merge on record, a malformed mark, or a successor record that
cannot be read runs no cleanup.

Each test runs the real ``task_advance.advance`` over a real Task store.  The
Developer worktree binding is reported unavailable (``_d6_snapshot``).  The
real ``end_task_worktrees`` decides; only its environment (registry, facts
that need Git or processes, and removal) is a small stand-in, so no real D6,
Git worktree or process is touched.  The Reviewer worktree name is added to
the record the cleanup receives, so the advance itself reads the same record
as on main.  No network and no credential-shaped string is used.
"""

import contextlib
import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest.mock import patch

_TESTS = Path(__file__).resolve().parent
if str(_TESTS.parent) not in sys.path:
    sys.path.insert(0, str(_TESTS.parent))

from llmtool import task_advance, task_submission_cli
from llmtool import task_end_worktrees as tew
from llmtool.task_store import TaskStore, new_id

DEV = 'wt-dev-replaced-4025'
REVIEW = 'wt-review-replaced-4025'
PM = 'pm-replaced-task-test'
PR = 17
UNAVAILABLE = {'state': 'D6_BINDING_UNAVAILABLE', 'code': 'D6_BINDING_UNAVAILABLE'}
REAL_END = tew.end_task_worktrees


def _with_review(record):
    """The replaced Task's record as it names its Reviewer worktree."""
    return dict(record, review_dispatch_claim=[{'reviewer_task': REVIEW}])


class _Store:
    """The real Task store; the mark, the successor and other Tasks are added.

    ``extra`` maps a Task ID to its record, or to an exception raised when
    that record is read.
    """

    def __init__(self, real, replaced_id, common_dir, mark, extra):
        self._real = real
        self._replaced_id = replaced_id
        self._common_dir = common_dir
        self._mark = mark
        self.extra = extra

    def get(self, task_id):
        if task_id in self.extra:
            value = self.extra[task_id]
            if isinstance(value, Exception):
                raise value
            return dict(value)
        record = dict(self._real.get(task_id))
        if task_id == self._replaced_id:
            record['completion'] = {'executor_task_id': DEV,
                                    'evidence': {'common_dir': self._common_dir}}
            if self._mark is not None:
                record['merged_into'] = self._mark
        return record

    def __getattr__(self, name):
        return getattr(self._real, name)


class _Cleanup:
    """The cleanup's environment and a spy over the real cleanup."""

    def __init__(self, store, replaced_id, base):
        self.store = store
        self.replaced_id = replaced_id
        self.base = base
        self.present = [DEV, REVIEW]
        self.calls = []

    def task_records(self):
        records = [_with_review(self.store.get(self.replaced_id))]
        records.extend(self.store.get(task_id) for task_id in self.store.extra)
        return records

    def registry_record(self, name):
        return {'task_id': name, 'schema_version': 1,
                'root_realpath': str(self.base / 'worktrees' / name)}

    @staticmethod
    def facts(name, _root, ended_task_id, records):
        return {'all_tasks_ended': tew._all_tasks_ended(name, records, ended_task_id),
                'process_in_use': False,
                'keep_as_evidence': tew._is_evidence(records, name),
                'unique_commits': False,
                'unsaved_changes': False}

    def remove(self, names, _discard, *_squash):
        for name in names:
            self.present.remove(name)
        return {name: 'REMOVED' for name in names}

    def environment(self):
        return tew.EndEnvironment(self.registry_record, self.task_records,
                                  self.facts, lambda *_a: None,
                                  lambda *_a: False, self.remove)

    def end(self, record, environment, **kwargs):
        self.calls.append((record.get('task_id'), kwargs))
        return REAL_END(_with_review(record), environment, **kwargs)


class ReplacedTaskTests(unittest.TestCase):
    def _case(self, mark='successor', successor_merged=True, extra=None):
        top = tempfile.TemporaryDirectory()
        self.addCleanup(top.cleanup)
        base = Path(os.path.realpath(top.name))
        real = TaskStore(base / 'tasks')
        request = 'Bounded replaced Task test.'
        task = task_submission_cli._record(
            new_id(), new_id(), PM, 'pm-profile', request, state='PM_RESPONDED',
            provider_type='openai-compatible', model='pm-model',
            backend='NO_NATIVE_SESSION_ID_EXPOSED',
            request_sha=hashlib.sha256(request.encode()).hexdigest())
        task.update(pm_route_binding={'type': 'openai-compatible',
                                      'model': 'pm-model', 'base_url': None},
                    response='PM reply.')
        real.create(task)
        replaced_id = task['task_id']
        successor_id = new_id()
        successor = {'task_id': successor_id, 'continues': replaced_id}
        if successor_merged:
            successor['merge_attempt'] = {'pr': PR, 'state': 'MERGED'}
        records = {successor_id: successor}
        records.update(extra or {})
        if mark == 'successor':
            mark = {'task_id': successor_id, 'pr': PR}
        store = _Store(real, replaced_id, str(base / 'repo' / '.git'), mark, records)
        return real, store, replaced_id, successor_id, base

    def _github_get(self, path):
        self.fail(f'unexpected GitHub read: {path}')

    def _advance(self, real, store, task_id, base):
        cleanup = _Cleanup(store, task_id, base)
        before = json.dumps(real.get(task_id), sort_keys=True)
        with contextlib.ExitStack() as stack:
            stack.enter_context(patch.object(
                task_advance, '_d6_snapshot', return_value=dict(UNAVAILABLE)))
            stack.enter_context(patch.object(
                tew, 'default_environment', return_value=cleanup.environment()))
            stack.enter_context(patch.object(
                tew, 'end_task_worktrees', side_effect=cleanup.end))
            result = task_advance.advance(task_id=task_id, store=store,
                                          github_get=self._github_get)
        self.assertEqual(json.dumps(real.get(task_id), sort_keys=True), before)
        return result, cleanup

    @staticmethod
    def _without(result):
        """The answer without the attached cleanup outcome, Task ID-neutral."""
        return {key: value for key, value in result.items()
                if key not in ('worktrees', 'task_id')}

    def _unmarked_answer(self):
        real, store, task_id, _successor, base = self._case(mark=None)
        result, cleanup = self._advance(real, store, task_id, base)
        self.assertEqual(cleanup.calls, [])
        self.assertNotIn('worktrees', result)
        return self._without(result)

    def test_a_merged_successor_cleans_up_the_replaced_reviewer_worktree(self):
        expected = self._unmarked_answer()
        real, store, task_id, successor_id, base = self._case()
        result, cleanup = self._advance(real, store, task_id, base)
        self.assertEqual(cleanup.calls, [(task_id, {'ended_task_id': successor_id})])
        self.assertEqual(result['worktrees'], {
            'deleted': [DEV, REVIEW], 'kept': [], 'naming_incomplete': False})
        self.assertEqual(cleanup.present, [])
        self.assertEqual(result['task_id'], task_id)
        self.assertEqual(self._without(result), expected)
        self.assertEqual((result['step'], result['codes']),
                         ('D6_BINDING_UNAVAILABLE', ['D6_BINDING_UNAVAILABLE']))

    def test_a_worktree_another_unfinished_task_uses_is_kept(self):
        expected = self._unmarked_answer()
        other_id = new_id()
        other = {'task_id': other_id,
                 'review_dispatch_claim': [{'reviewer_task': REVIEW}]}
        real, store, task_id, _successor, base = self._case(
            extra={other_id: other})
        result, cleanup = self._advance(real, store, task_id, base)
        self.assertEqual(len(cleanup.calls), 1)
        self.assertEqual(result['worktrees'], {
            'deleted': [DEV], 'naming_incomplete': False,
            'kept': [{'kind': 'reviewer', 'name': REVIEW,
                      'reason': tew.REASON_TASK_UNFINISHED}]})
        self.assertEqual(cleanup.present, [REVIEW])
        self.assertEqual(self._without(result), expected)

    def test_no_cleanup_without_a_successor_merge_or_a_readable_mark(self):
        expected = self._unmarked_answer()
        cases = {
            'successor_not_merged': {'successor_merged': False},
            'mark_malformed': {'mark': {'task_id': 'not-a-task-id', 'pr': PR}},
            'successor_unreadable': {},
        }
        for label, options in cases.items():
            with self.subTest(case=label):
                real, store, task_id, successor_id, base = self._case(**options)
                if label == 'successor_unreadable':
                    store.extra[successor_id] = RuntimeError('synthetic read failure')
                result, cleanup = self._advance(real, store, task_id, base)
                self.assertEqual(cleanup.calls, [])
                self.assertNotIn('worktrees', result)
                self.assertEqual(cleanup.present, [DEV, REVIEW])
                self.assertEqual(self._without(result), expected)


if __name__ == '__main__':
    unittest.main()
