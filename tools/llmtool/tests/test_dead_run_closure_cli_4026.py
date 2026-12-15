"""#4026: the PM group command over dead Developer-run Tasks.

These tests use synthetic Task records and an injected store; no real Task,
worktree or credential is touched.
"""

import copy
import io
import json
import os
import unittest
from types import SimpleNamespace
from unittest import mock

from llmtool import dead_run_closure_cli as cmd
from llmtool import task_submission_cli
from llmtool.errors import LLMToolError

PM = 'pm-dead-run-cli-4026'
OTHER_PM = 'pm-dead-run-cli-other'


def _task_id(char):
    return char * 32


def _developer(**changes):
    value = {'state': 'DEVELOPER_UNAVAILABLE', 'artifact': None,
             'artifact_sha256': None}
    value.update(changes)
    return value


def _record(task_id, pm_session=PM, **changes):
    value = {'task_id': task_id, 'pm_session_id': pm_session,
             'record_sha256': ('%064x' % int(task_id[0], 16)),
             'developer': _developer()}
    value.update(changes)
    return value


def _error(code):
    exc = LLMToolError(code)
    exc.task_store_error_code = code
    return exc


class _Store:
    def __init__(self, records, *, changed=(), failed=()):
        self.records = {item['task_id']: copy.deepcopy(item) for item in records}
        self.changed = set(changed)
        self.failed = set(failed)
        self.abandoned = []
        self.root = None

    def task_ids(self):
        return sorted(self.records)

    def get(self, task_id):
        return copy.deepcopy(self.records[task_id])

    def abandon(self, task_id, *, pm_session_id, reason,
                expected_record_sha256=None):
        if task_id in self.failed:
            raise _error('TASK_STORE_UNAVAILABLE')
        current = self.records[task_id]
        if current.get('pm_session_id') != pm_session_id:
            raise _error('TASK_PM_SESSION_DENIED')
        if task_id in self.changed:
            # The record moved after it was named; only the named digest can
            # refuse this write.
            current['record_sha256'] = 'f' * 64
            self.changed.discard(task_id)
        if (expected_record_sha256 is not None and
                current.get('record_sha256') != expected_record_sha256):
            raise _error('TASK_RECORD_CHANGED')
        if current.get('abandonment') is not None:
            return copy.deepcopy(current)
        current['abandonment'] = {'reason': reason,
                                  'pm_session_id': pm_session_id}
        self.abandoned.append(task_id)
        return copy.deepcopy(current)


def _args(execute=False, tasks=None):
    args = SimpleNamespace(pm_session=PM, execute=execute)
    if tasks is not None:
        args.tasks = tasks
    return args


def _run(store, execute=False, tasks=None):
    out = io.StringIO()
    if execute and tasks is None:
        tasks = store.task_ids()
    with mock.patch.dict(os.environ, {'CLAUDE_CODE_SESSION_ID': PM, 'CODEX_THREAD_ID': ''}):
        code = cmd.run_task_dead_run_closure(
            _args(execute, tasks), store=store, stdout=out)
    return code, json.loads(out.getvalue())


class DeadRunClosureCliTests(unittest.TestCase):
    def test_without_execute_it_reports_counts_and_changes_nothing(self):
        safe = _task_id('a')
        running = _task_id('b')
        published = _task_id('c')
        records = [_record(safe),
                   _record(running, developer=_developer(
                       state='DEVELOPER_DISPATCHING')),
                   _record(published, published_pr={'pr': 7})]
        store = _Store(records)
        before = copy.deepcopy(store.records)
        code, result = _run(store)
        self.assertEqual(code, 0)
        self.assertFalse(result['execute'])
        self.assertEqual(result['would_end'], [safe])
        self.assertEqual(result['would_end_count'], 1)
        self.assertEqual(result['left_out_by_reason'],
                         {'RUN_NOT_FINISHED': 1, 'PUBLISHED_PR': 1})
        self.assertEqual(store.abandoned, [])
        self.assertEqual(store.records, before)

    def test_with_execute_each_named_task_uses_the_single_abandon_path(self):
        first = _task_id('a')
        second = _task_id('b')
        store = _Store([_record(first), _record(second)])

        def worktrees(ended, _record_value, _store):
            return dict(ended, worktrees={'deleted': [], 'kept': [],
                                          'naming_incomplete': False})

        with mock.patch.object(task_submission_cli, '_with_task_worktrees',
                               side_effect=worktrees) as cleanup, \
                mock.patch('llmtool.gw_agent_sessions.sweep_quietly'):
            code, result = _run(store, execute=True)
        self.assertEqual(code, 0)
        self.assertEqual(store.abandoned, [first, second])
        self.assertEqual(result['ended_count'], 2)
        self.assertEqual([item['task_id'] for item in result['ended']],
                         [first, second])
        for item in result['ended']:
            self.assertEqual(item['state'], 'ABANDONED')
            self.assertIn(cmd.COMMAND, item['abandonment']['reason'])
            self.assertIn('worktrees', item)
        self.assertEqual(cleanup.call_count, 2)

    def test_a_changed_or_failed_task_is_reported_and_the_rest_continue(self):
        changed = _task_id('a')
        failed = _task_id('b')
        safe_first = _task_id('c')
        safe_second = _task_id('d')
        store = _Store([_record(changed), _record(failed),
                        _record(safe_first), _record(safe_second)],
                       changed={changed}, failed={failed})
        with mock.patch.object(task_submission_cli, '_with_task_worktrees',
                               side_effect=lambda ended, _r, _s: ended), \
                mock.patch('llmtool.gw_agent_sessions.sweep_quietly'):
            code, result = _run(store, execute=True)
        self.assertEqual(code, 1)
        self.assertTrue(result['not_all_ended'])
        self.assertEqual(store.abandoned, [safe_first, safe_second])
        self.assertEqual(result['changed'],
                         [{'task_id': changed, 'code': 'TASK_RECORD_CHANGED'}])
        self.assertEqual(result['failed'],
                         [{'task_id': failed, 'code': 'TASK_STORE_UNAVAILABLE'}])
        self.assertEqual([item['task_id'] for item in result['ended']],
                         [safe_first, safe_second])

    def test_a_second_execute_ends_nothing_more(self):
        first = _task_id('a')
        second = _task_id('b')
        store = _Store([_record(first), _record(second)])
        with mock.patch.object(task_submission_cli, '_with_task_worktrees',
                               side_effect=lambda ended, _r, _s: ended), \
                mock.patch('llmtool.gw_agent_sessions.sweep_quietly'):
            first_code, first_result = _run(store, execute=True)
            second_code, second_result = _run(store, execute=True)
        self.assertEqual((first_code, first_result['ended_count']), (0, 2))
        self.assertEqual(second_code, 0)
        self.assertEqual(second_result['would_end'], [])
        self.assertEqual(second_result['would_end_count'], 0)
        self.assertEqual(second_result['ended'], [])
        self.assertTrue(second_result['none_to_end'])
        self.assertEqual(store.abandoned, [first, second])

    def test_only_the_given_pm_session_is_acted_on(self):
        mine = _task_id('a')
        theirs = _task_id('b')
        store = _Store([_record(mine),
                        _record(theirs, pm_session=OTHER_PM)])
        with mock.patch.object(task_submission_cli, '_with_task_worktrees',
                               side_effect=lambda ended, _r, _s: ended), \
                mock.patch('llmtool.gw_agent_sessions.sweep_quietly'):
            code, result = _run(store, execute=True)
        self.assertEqual(code, 0)
        self.assertEqual(store.abandoned, [mine])
        self.assertEqual(store.records[theirs].get('abandonment'), None)
        self.assertEqual(result['ended_count'], 1)

    def test_a_named_list_ends_only_the_listed_safe_tasks(self):
        first = _task_id('a')
        second = _task_id('b')
        running = _task_id('c')
        store = _Store([_record(first), _record(second),
                        _record(running, developer=_developer(
                            state='DEVELOPER_DISPATCHING'))])
        with mock.patch.object(task_submission_cli, '_with_task_worktrees',
                               side_effect=lambda ended, _r, _s: ended), \
                mock.patch('llmtool.gw_agent_sessions.sweep_quietly'):
            code, result = _run(store, execute=True, tasks=[second, running])
        self.assertEqual(code, 0)
        self.assertEqual(store.abandoned, [second])
        self.assertEqual(result['would_end'], [second])
        self.assertEqual(result['ended_count'], 1)
        self.assertEqual(
            result['named_left_out'],
            [{'task_id': running, 'reason': 'RUN_NOT_FINISHED'}])
        self.assertEqual(store.records[running].get('abandonment'), None)

    def test_a_named_list_without_execute_ends_nothing(self):
        first = _task_id('a')
        second = _task_id('b')
        store = _Store([_record(first), _record(second)])
        before = copy.deepcopy(store.records)
        code, result = _run(store, tasks=[second])
        self.assertEqual(code, 0)
        self.assertFalse(result['execute'])
        self.assertEqual(result['would_end'], [second])
        self.assertEqual(store.abandoned, [])
        self.assertEqual(store.records, before)


if __name__ == '__main__':
    unittest.main()
