"""Issue #4025: a D6_BINDING_UNAVAILABLE stop on a merged Task looks again.

Once the first end-of-Task cleanup has removed the Developer worktree, a later
advance stops with D6_BINDING_UNAVAILABLE.  When the Task's own merge is on
record, that stop runs the same cleanup again, so a Reviewer worktree kept
because a process used it then is removed once the process has gone.

Each test runs the real ``task_advance.advance`` over a real Task store.  The
Developer worktree binding is reported unavailable (``_d6_snapshot``), and the
cleanup is replaced at its ``task_end_worktrees`` boundary by a small stand-in
for the worktrees, so no real D6, Git worktree or process is touched.  No
network and no credential-shaped string is used.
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

DEV = 'wt-dev-4025'
REVIEW = 'wt-review-4025'
PM = 'pm-second-look-test'
UNAVAILABLE = {'state': 'D6_BINDING_UNAVAILABLE', 'code': 'D6_BINDING_UNAVAILABLE'}


class _Worktrees:
    """The Task's two worktrees; a process may hold the Reviewer one."""

    def __init__(self):
        self.present = [('DEVELOPER', DEV), ('REVIEWER', REVIEW)]
        self.reviewer_in_use = True
        self.calls = 0

    def end(self, _record, _environment, **_kwargs):
        self.calls += 1
        outcomes = []
        for kind, name in list(self.present):
            if name == REVIEW and self.reviewer_in_use:
                outcomes.append(tew.WorktreeOutcome(
                    kind, name, tew.KEPT, tew.REASON_PROCESS_IN_USE))
            else:
                self.present.remove((kind, name))
                outcomes.append(tew.WorktreeOutcome(kind, name, tew.DELETED))
        return tew.EndResult(tuple(outcomes))


class _Store:
    """The real Task store; only the completion and merge record are added."""

    def __init__(self, real, common_dir, merged):
        self._real = real
        self._common_dir = common_dir
        self._merged = merged

    def get(self, task_id):
        record = dict(self._real.get(task_id), completion={
            'executor_task_id': DEV, 'evidence': {'common_dir': self._common_dir}})
        if self._merged:
            record['merge_attempt'] = {'pr': 17, 'head_sha': 'b' * 40,
                                       'state': 'MERGED'}
        return record

    def __getattr__(self, name):
        return getattr(self._real, name)


class SecondLookTests(unittest.TestCase):
    def _case(self, merged):
        top = tempfile.TemporaryDirectory()
        self.addCleanup(top.cleanup)
        base = Path(os.path.realpath(top.name))
        real = TaskStore(base / 'tasks')
        request = 'Bounded second look test Task.'
        task = task_submission_cli._record(
            new_id(), new_id(), PM, 'pm-profile', request, state='PM_RESPONDED',
            provider_type='openai-compatible', model='pm-model',
            backend='NO_NATIVE_SESSION_ID_EXPOSED',
            request_sha=hashlib.sha256(request.encode()).hexdigest())
        task.update(pm_route_binding={'type': 'openai-compatible',
                                      'model': 'pm-model', 'base_url': None},
                    response='PM reply.')
        real.create(task)
        store = _Store(real, str(base / 'repo' / '.git'), merged)
        return real, store, task['task_id']

    def _github_get(self, path):
        self.fail(f'unexpected GitHub read: {path}')

    def _advance(self, store, task_id, end):
        with contextlib.ExitStack() as stack:
            stack.enter_context(patch.object(
                task_advance, '_d6_snapshot', return_value=dict(UNAVAILABLE)))
            stack.enter_context(patch.object(
                tew, 'default_environment', return_value=object()))
            stack.enter_context(patch.object(tew, 'end_task_worktrees', **end))
            return task_advance.advance(task_id=task_id, store=store,
                                        github_get=self._github_get)

    def _unmerged_answer(self):
        _real, store, task_id = self._case(merged=False)
        worktrees = _Worktrees()
        result = self._advance(store, task_id, {'side_effect': worktrees.end})
        return task_id, result, worktrees

    @staticmethod
    def _without(result, task_id):
        """The answer without the attached cleanup outcome, Task ID-neutral."""
        return {key: value for key, value in result.items()
                if key not in ('worktrees', 'task_id')}

    def test_a_merged_task_removes_the_reviewer_worktree_kept_before(self):
        real, store, task_id = self._case(merged=True)
        worktrees = _Worktrees()
        with patch.object(tew, 'default_environment', return_value=object()), \
                patch.object(tew, 'end_task_worktrees', side_effect=worktrees.end):
            first = task_submission_cli.cleanup_task_worktrees(
                store.get(task_id), store)
        self.assertEqual(first['deleted'], [DEV])
        self.assertEqual(first['kept'], [{'kind': 'REVIEWER', 'name': REVIEW,
                                          'reason': tew.REASON_PROCESS_IN_USE}])
        worktrees.reviewer_in_use = False  # the process went away by itself

        result = self._advance(store, task_id, {'side_effect': worktrees.end})
        self.assertEqual(worktrees.calls, 2)  # the first cleanup, then this advance once
        self.assertEqual(result['worktrees'], {
            'deleted': [REVIEW], 'kept': [], 'naming_incomplete': False})
        self.assertEqual(worktrees.present, [])
        self.assertEqual((result['step'], result['next'], result['codes']),
                         ('D6_BINDING_UNAVAILABLE', 'D6_BINDING_UNAVAILABLE',
                          ['D6_BINDING_UNAVAILABLE']))

    def test_a_task_with_no_merge_on_record_runs_no_cleanup(self):
        _task_id, result, worktrees = self._unmerged_answer()
        self.assertEqual(worktrees.calls, 0)
        self.assertNotIn('worktrees', result)
        self.assertEqual(worktrees.present,
                         [('DEVELOPER', DEV), ('REVIEWER', REVIEW)])
        self.assertEqual((result['step'], result['codes']),
                         ('D6_BINDING_UNAVAILABLE', ['D6_BINDING_UNAVAILABLE']))

    def test_the_step_and_codes_match_the_answer_without_cleanup(self):
        unmerged_id, unmerged, _ = self._unmerged_answer()
        _real, store, task_id = self._case(merged=True)
        worktrees = _Worktrees()
        merged = self._advance(store, task_id, {'side_effect': worktrees.end})
        self.assertIn('worktrees', merged)
        self.assertEqual(merged['task_id'], task_id)
        self.assertEqual(unmerged['task_id'], unmerged_id)
        self.assertEqual(self._without(merged, task_id),
                         self._without(unmerged, unmerged_id))

    def test_a_cleanup_refusal_or_error_changes_no_step_code_or_record(self):
        _id, unmerged, _ = self._unmerged_answer()
        expected = self._without(unmerged, _id)
        rejected = tew.EndResult((tew.WorktreeOutcome(
            'REVIEWER', REVIEW, tew.KEPT, tew.REASON_REMOVE_REJECTED),))
        cases = {
            'refusal': ({'return_value': rejected},
                        {'deleted': [], 'naming_incomplete': False,
                         'kept': [{'kind': 'REVIEWER', 'name': REVIEW,
                                   'reason': tew.REASON_REMOVE_REJECTED}]}),
            'error': ({'side_effect': RuntimeError('synthetic cleanup failure')},
                      None),
        }
        for label, (end, attached) in cases.items():
            with self.subTest(case=label):
                real, store, task_id = self._case(merged=True)
                before = json.dumps(real.get(task_id), sort_keys=True)
                result = self._advance(store, task_id, end)
                self.assertEqual(self._without(result, task_id), expected)
                self.assertEqual(result.get('worktrees'), attached)
                self.assertEqual(json.dumps(real.get(task_id), sort_keys=True),
                                 before)


if __name__ == '__main__':
    unittest.main()
