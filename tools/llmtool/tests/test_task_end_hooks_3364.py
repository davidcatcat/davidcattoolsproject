"""Issue #3364: the end-of-Task worktree cleanup is called when a Task ends.

The tests use a synthetic Task record and injected cleanup functions.  The
worktree module itself is replaced at its boundary, so no real D6, Git
worktree or process is touched.  No credential-shaped string is used.
"""

import contextlib
import io
import json
from pathlib import Path
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from llmtool import task_advance
from llmtool import task_end_worktrees as tew
from llmtool import task_submission_cli as cli


TASK = '1' * 32
COMMON_DIR = '/repo/.git'
KEPT_REASON = tew.REASON_PROCESS_IN_USE


def _record(**extra):
    record = {'task_id': TASK,
              'completion': {'evidence': {'common_dir': COMMON_DIR}}}
    record.update(extra)
    return record


def _end_result():
    return tew.EndResult((
        tew.WorktreeOutcome('DEVELOPER', 'wt-dev', tew.DELETED),
        tew.WorktreeOutcome('REVIEWER', 'wt-review', tew.KEPT, KEPT_REASON),
    ))


def _summary():
    return {'deleted': ['wt-dev'],
            'kept': [{'kind': 'REVIEWER', 'name': 'wt-review',
                      'reason': KEPT_REASON}],
            'naming_incomplete': False}


class _Store:
    def __init__(self, record):
        self.record = record
        self.root = Path('/tasks')

    def get(self, _task_id):
        return self.record

    @contextlib.contextmanager
    def advance_lease(self, _task_id):
        yield

    def abandon(self, _task_id, *, pm_session_id, reason):
        self.record['abandonment'] = {'reason': reason}
        return self.record


def _advance_step(**_kwargs):
    payload = {'task_id': TASK, 'step': 'CLOSED', 'result': None,
               'next': 'CLOSED', 'codes': []}
    return payload


class AdvanceCleanupTests(unittest.TestCase):
    def test_closing_a_merged_task_cleans_and_reports_kept_worktrees(self):
        store = _Store(_record())
        with patch.object(task_advance, '_advance_step', side_effect=_advance_step), \
                patch.object(tew, 'default_environment', return_value=object()), \
                patch.object(tew, 'end_task_worktrees', return_value=_end_result()):
            result = task_advance.advance(task_id=TASK, store=store)
        self.assertEqual(result['step'], 'CLOSED')
        self.assertEqual(result['worktrees'], _summary())

    def test_running_advance_again_on_a_closed_task_tries_the_kept_ones_again(self):
        store = _Store(_record())
        with patch.object(task_advance, '_advance_step', side_effect=_advance_step), \
                patch.object(tew, 'default_environment', return_value=object()), \
                patch.object(tew, 'end_task_worktrees', return_value=_end_result()) as cleanup:
            first = task_advance.advance(task_id=TASK, store=store)
            second = task_advance.advance(task_id=TASK, store=store)
        self.assertEqual(cleanup.call_count, 2)
        self.assertEqual(first['worktrees'], _summary())
        self.assertEqual(second['worktrees'], _summary())

    def test_planning_a_closed_task_deletes_nothing(self):
        store = _Store(_record())
        with patch.object(task_advance, '_advance_step', side_effect=_advance_step), \
                patch.object(tew, 'default_environment', return_value=object()), \
                patch.object(tew, 'end_task_worktrees', return_value=_end_result()) as cleanup:
            planned = task_advance.plan_advance(task_id=TASK, store=store)
        cleanup.assert_not_called()
        self.assertEqual(planned['step'], 'CLOSED')
        self.assertNotIn('worktrees', planned)

    def test_a_cleanup_failure_never_changes_the_closed_result(self):
        store = _Store(_record())
        with patch.object(task_advance, '_advance_step', side_effect=_advance_step), \
                patch.object(tew, 'default_environment', return_value=object()), \
                patch.object(tew, 'end_task_worktrees',
                             side_effect=RuntimeError('synthetic cleanup failure')):
            result = task_advance.advance(task_id=TASK, store=store)
        self.assertEqual(result['step'], 'CLOSED')
        self.assertEqual(result['codes'], [])
        self.assertNotIn('worktrees', result)


class DropCleanupTests(unittest.TestCase):
    def test_dropping_a_task_cleans_and_reports_kept_worktrees(self):
        store = _Store(_record())
        ended = {'task_id': TASK, 'state': 'DROPPED', 'root': None,
                 'owner_notice': None}
        args = SimpleNamespace(task_id=TASK, state='DROPPED', reason='not needed',
                               final=False, pm_session='pm-test')
        out = io.StringIO()
        with patch.object(cli, '_lineage_lock', return_value=contextlib.nullcontext()), \
                patch.object(cli, '_lineage_end_locked', return_value=ended), \
                patch.object(tew, 'default_environment', return_value=object()), \
                patch.object(tew, 'end_task_worktrees', return_value=_end_result()):
            code = cli.run_task_drop(args, store=store, stdout=out)
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out.getvalue())['worktrees'], _summary())

    def test_the_drop_stands_when_cleanup_fails(self):
        store = _Store(_record())
        ended = {'task_id': TASK, 'state': 'DROPPED', 'root': None,
                 'owner_notice': None}
        args = SimpleNamespace(task_id=TASK, state='DROPPED', reason='not needed',
                               final=False, pm_session='pm-test')
        out = io.StringIO()
        with patch.object(cli, '_lineage_lock', return_value=contextlib.nullcontext()), \
                patch.object(cli, '_lineage_end_locked', return_value=ended), \
                patch.object(tew, 'default_environment', return_value=object()), \
                patch.object(tew, 'end_task_worktrees',
                             side_effect=RuntimeError('synthetic cleanup failure')):
            code = cli.run_task_drop(args, store=store, stdout=out)
        payload = json.loads(out.getvalue())
        self.assertEqual(code, 0)
        self.assertEqual(payload['state'], 'DROPPED')
        self.assertNotIn('worktrees', payload)


class AbandonCleanupTests(unittest.TestCase):
    def test_abandoning_a_task_cleans_and_reports_kept_worktrees(self):
        store = _Store(_record())
        args = SimpleNamespace(task_id=TASK, reason='not needed',
                               pm_session='00000000-0000-4000-8000-000000000001')
        out = io.StringIO()
        with patch('llmtool.gw_agent_sessions.sweep_quietly'), \
                patch.object(tew, 'default_environment', return_value=object()), \
                patch.object(tew, 'end_task_worktrees', return_value=_end_result()):
            code = cli.run_task_abandon(args, store=store, stdout=out)
        payload = json.loads(out.getvalue())
        self.assertEqual(code, 0)
        self.assertEqual(payload['state'], 'ABANDONED')
        self.assertEqual(payload['worktrees'], _summary())

    def test_the_abandonment_stands_when_cleanup_fails(self):
        store = _Store(_record())
        args = SimpleNamespace(task_id=TASK, reason='not needed',
                               pm_session='00000000-0000-4000-8000-000000000001')
        out = io.StringIO()
        with patch('llmtool.gw_agent_sessions.sweep_quietly'), \
                patch.object(tew, 'default_environment', return_value=object()), \
                patch.object(tew, 'end_task_worktrees',
                             side_effect=RuntimeError('synthetic cleanup failure')):
            code = cli.run_task_abandon(args, store=store, stdout=out)
        payload = json.loads(out.getvalue())
        self.assertEqual(code, 0)
        self.assertEqual(payload['state'], 'ABANDONED')
        self.assertNotIn('worktrees', payload)


if __name__ == '__main__':
    unittest.main()
