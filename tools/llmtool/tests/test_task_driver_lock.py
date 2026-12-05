"""#1019: one driver per Task.

`task advance` (not --plan) and `task drive` hold the Task's driver lock for
their whole run, so a second driver of the same Task refuses TASK_DRIVER_BUSY at
once. PM helpers stop inferring a running driver from process lists, which
deadlocked about 20 helper chains on 2026-12-01 (a waiter matched its own parent).
"""
import os
import stat
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from llmtool import task_submission_cli
from llmtool.cli import parser_for_cli
from llmtool.errors import LLMToolError
from llmtool.task_store import DRIVER_LOCK_SUFFIX, TaskStore, new_id

NATIVE = '3f2b8c1e-4d5a-4b6c-8d7e-9f0a1b2c3d4e'
_ENV = {'CLAUDE_CODE_SESSION_ID': '', 'CODEX_THREAD_ID': ''}
_STEADY_TREE = 'steady-code-tree'


class _OwnedStore:
    """The Task's PM session owns it; the driver lock is the real TaskStore lock."""

    def __init__(self, store):
        self._store = store

    def get(self, _task_id):
        return {'pm_session_id': 'pm-' + NATIVE}

    def driver_lock(self, task_id):
        return self._store.driver_lock(task_id)


class DriverLockStoreTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve() / 'tasks'
        self.store = TaskStore(self.root)

    def _make_root(self):
        os.close(self.store._dirfd())

    def _code(self, call):
        with self.assertRaises(LLMToolError) as caught:
            call()
        return getattr(caught.exception, 'task_store_error_code', None)

    def test_second_holder_is_busy_at_once_and_lock_is_released(self):
        self._make_root()
        task_id = new_id()
        with self.store.driver_lock(task_id):
            def second():
                with self.store.driver_lock(task_id):
                    pass
            self.assertEqual(self._code(second), 'TASK_DRIVER_BUSY')
            # Another Task is not blocked.
            with self.store.driver_lock(new_id()):
                pass
        with self.store.driver_lock(task_id):  # released after the first holder
            pass
        info = os.stat(self.root / ('.' + task_id + '.json' + DRIVER_LOCK_SUFFIX))
        self.assertEqual(stat.S_IMODE(info.st_mode), 0o600)

    def test_lock_is_distinct_from_shared_advance_lease(self):
        self._make_root()
        task_id = new_id()
        with self.store.driver_lock(task_id):
            with self.store.advance_lease(task_id):
                pass
        with self.store.advance_lease(task_id):
            with self.store.driver_lock(task_id):
                pass

    def test_absent_root_is_not_created(self):
        def take():
            with self.store.driver_lock(new_id()):
                pass
        with self.assertRaises(LLMToolError):
            take()
        self.assertFalse(self.root.exists())


class DriverLockCliTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.real = TaskStore(Path(temp.name).resolve() / 'tasks')
        os.close(self.real._dirfd())
        self.task_id = new_id()
        self.store = _OwnedStore(self.real)

    def _run(self, argv, runner, **kwargs):
        args = parser_for_cli().parse_args(argv)
        output = []
        with patch.object(task_submission_cli, '_print', side_effect=output.append), \
                patch.dict('os.environ', _ENV), \
                patch.object(task_submission_cli, '_pending_split_refusal', return_value=None), \
                patch.object(task_submission_cli, '_attach_advance_no_change_reply'):
            code = runner(args, store=self.store, **kwargs)
        return code, output

    def _advance_argv(self, *extra):
        return ['task', 'advance', self.task_id, '--pm-session', NATIVE, *extra]

    def test_advance_refuses_busy_while_another_driver_holds_the_task(self):
        with patch('llmtool.task_advance.advance') as advance, \
                self.real.driver_lock(self.task_id):
            code, output = self._run(self._advance_argv(),
                                     task_submission_cli.run_task_advance)
        advance.assert_not_called()
        self.assertEqual(code, 1)
        self.assertEqual(output, [{'task_id': self.task_id, 'step': 'REFUSED',
                                   'result': None, 'next': 'REFUSED',
                                   'codes': ['TASK_DRIVER_BUSY'], 'acked': []}])

    def test_advance_holds_the_lock_during_the_step_and_releases_it(self):
        seen = []

        def step(**_kwargs):
            def second():
                with self.real.driver_lock(self.task_id):
                    pass
            with self.assertRaises(LLMToolError) as caught:
                second()
            seen.append(caught.exception.task_store_error_code)
            return {'task_id': self.task_id, 'step': 'WAITING_CI', 'codes': []}
        with patch('llmtool.task_advance.advance', side_effect=step):
            code, _output = self._run(self._advance_argv(),
                                      task_submission_cli.run_task_advance)
        self.assertEqual(code, 0)
        self.assertEqual(seen, ['TASK_DRIVER_BUSY'])
        with self.real.driver_lock(self.task_id):  # released after the step
            pass

    def test_plan_takes_no_lock(self):
        plan = {'task_id': self.task_id, 'step': 'WAITING_CI', 'codes': []}
        with patch('llmtool.task_advance.plan_advance', return_value=plan) as planned, \
                self.real.driver_lock(self.task_id):
            code, output = self._run(self._advance_argv('--plan'),
                                     task_submission_cli.run_task_advance)
        planned.assert_called_once()
        self.assertEqual(code, 0)
        self.assertEqual(output, [plan])

    def test_drive_refuses_busy_while_another_driver_holds_the_task(self):
        calls = []
        with self.real.driver_lock(self.task_id):
            code, output = self._run(
                ['task', 'drive', self.task_id, '--pm-session', NATIVE],
                task_submission_cli.run_task_drive,
                advance_call=lambda **kwargs: calls.append(kwargs))
        self.assertEqual(calls, [])
        self.assertEqual(code, 1)
        self.assertEqual(output[0]['codes'], ['TASK_DRIVER_BUSY'])

    def test_drive_holds_the_lock_for_its_whole_run(self):
        seen = []

        def step(**_kwargs):
            def second():
                with self.real.driver_lock(self.task_id):
                    pass
            with self.assertRaises(LLMToolError) as caught:
                second()
            seen.append(caught.exception.task_store_error_code)
            return {'task_id': self.task_id, 'step': 'CLOSED', 'codes': []}
        # The drive refuses LLMTOOL_SOURCE_UNKNOWN when it cannot read the code
        # tree, as in a Git-free source archive (the EC2 test host). Inject a
        # steady tree read so this lock test runs the same with or without Git.
        with patch('llmtool.gw_agent_sessions.sweep_quietly'):
            code, _output = self._run(
                ['task', 'drive', self.task_id, '--pm-session', NATIVE],
                task_submission_cli.run_task_drive, advance_call=step,
                code_tree_read=lambda: _STEADY_TREE)
        self.assertEqual(code, 0)
        self.assertEqual(seen, ['TASK_DRIVER_BUSY'])
        with self.real.driver_lock(self.task_id):
            pass


if __name__ == '__main__':
    unittest.main()
