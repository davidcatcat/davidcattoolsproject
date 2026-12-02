import contextlib
import json
import os
import sys
import unittest
from unittest.mock import patch

from llmtool import pm_caller
from llmtool import task_submission_cli
from llmtool.cli import parser_for_cli
from llmtool.errors import LLMToolError


TREE_A = 'a' * 64
TREE_B = 'b' * 64
TREE_C = 'c' * 64


class StubStore:
    def __init__(self, record=None):
        self._record = record or {'task_id': 'task-1', 'lineage': None}

    def read(self, task_id):
        return self._record

    def get(self, task_id, default=None):
        return self._record

    @contextlib.contextmanager
    def advance_lease(self, task_id):
        yield


class LockedStore(StubStore):
    @contextlib.contextmanager
    def driver_lock(self, task_id):
        error = LLMToolError('synthetic driver lock held')
        error.task_store_error_code = 'TASK_DRIVER_BUSY'
        raise error
        yield


class TaskDriveSelfRestartTests(unittest.TestCase):
    def setUp(self):
        self.store = StubStore()
        self.argv = [
            'llmtool', 'task', 'drive', 'task-1', '--poll-seconds', '0',
            '--pr', '17',
            '--pm-session', 'pm-test-session',
            '--restart-on-source-change',
        ]
        self.orig_argv_patch = patch.object(
            sys, 'orig_argv', [sys.executable, *self.argv], create=True)
        self.orig_argv_patch.start()
        self.addCleanup(self.orig_argv_patch.stop)

    def advance(self, results):
        calls = []

        def call(**kwargs):
            calls.append(kwargs)
            return results.pop(0)

        return call, calls

    def launcher(self):
        calls = []

        def launch(argv, env):
            calls.append((argv, env))
            return 0

        return launch, calls

    def reader(self, values):
        values = list(values)

        def read():
            if len(values) > 1:
                return values.pop(0)
            return values[0]

        return read

    def args(self, argv=None):
        return parser_for_cli().parse_args((self.argv if argv is None else argv)[1:])

    def printed(self, mock_print):
        return mock_print.call_args[0][0]

    @patch('llmtool.task_submission_cli._print')
    @patch('llmtool.pm_caller.guarded', side_effect=lambda func, *a, **kw: func)
    @patch('llmtool.pm_caller.check_caller', return_value='test-caller-key')
    def test_one_change_restarts_with_the_same_arguments(
            self, _check_caller, _guarded, mock_print):
        advance, _calls = self.advance([
            {'task_id': 'task-1', 'step': 'RUN_REMOTE_TEST', 'codes': []},
        ])
        launch, launches = self.launcher()
        with patch.object(sys, 'argv', self.argv):
            exit_code = task_submission_cli.run_task_drive(
                self.args(), store=self.store, advance_call=advance,
                sleep=lambda _: None,
                code_tree_read=self.reader([TREE_A, TREE_A, TREE_B]),
                process_launcher=launch)
        self.assertEqual(exit_code, 0)
        self.assertEqual(len(launches), 1)
        argv, env = launches[0]
        self.assertEqual(argv, [sys.executable, *self.argv])
        self.assertEqual(
            json.loads(env[task_submission_cli._DRIVE_RESTART_ENV]),
            [{'old': TREE_A, 'new': TREE_B}])
        mock_print.assert_not_called()

    @patch('llmtool.task_submission_cli._print')
    @patch('llmtool.pm_caller.guarded', side_effect=lambda func, *a, **kw: func)
    @patch('llmtool.pm_caller.check_caller', return_value='test-caller-key')
    def test_module_invocation_restarts_in_module_mode(
            self, _check_caller, _guarded, mock_print):
        advance, _calls = self.advance([
            {'task_id': 'task-1', 'step': 'RUN_REMOTE_TEST', 'codes': []},
        ])
        launch, launches = self.launcher()
        module_argv = [sys.executable, '-m', 'llmtool', *self.argv[1:]]
        with patch.object(
                sys, 'argv', ['/repo/tools/llmtool/llmtool/__main__.py', *self.argv[1:]]):
            with patch.object(sys, 'orig_argv', module_argv):
                exit_code = task_submission_cli.run_task_drive(
                    self.args(), store=self.store, advance_call=advance,
                    sleep=lambda _: None,
                    code_tree_read=self.reader([TREE_A, TREE_A, TREE_B]),
                    process_launcher=launch)
        self.assertEqual(exit_code, 0)
        self.assertEqual(len(launches), 1)
        self.assertEqual(launches[0][0], module_argv)
        mock_print.assert_not_called()

    @patch('llmtool.task_submission_cli._print')
    @patch('llmtool.pm_caller.check_caller',
           side_effect=pm_caller.PMCallerRefused('NOT_OWNER'))
    def test_check_caller_refusal_reports_restart_history(
            self, _check_caller, mock_print):
        history = [{'old': TREE_A, 'new': TREE_B}]
        launch, launches = self.launcher()
        with patch.dict(os.environ, {
                task_submission_cli._DRIVE_RESTART_ENV: json.dumps(history)}):
            exit_code = task_submission_cli.run_task_drive(
                self.args(), store=self.store, sleep=lambda _: None,
                process_launcher=launch)
        self.assertEqual(exit_code, 1)
        self.assertEqual(len(launches), 0)
        result = self.printed(mock_print)
        self.assertEqual(result['restart_count'], 1)
        self.assertEqual(result['restarts'], history)

    @patch('llmtool.task_submission_cli._print')
    @patch('llmtool.pm_caller.check_caller', return_value='test-caller-key')
    def test_driver_lock_refusal_reports_restart_history(
            self, _check_caller, mock_print):
        history = [{'old': TREE_A, 'new': TREE_B}]
        launch, launches = self.launcher()
        with patch.dict(os.environ, {
                task_submission_cli._DRIVE_RESTART_ENV: json.dumps(history)}):
            exit_code = task_submission_cli.run_task_drive(
                self.args(), store=LockedStore(), sleep=lambda _: None,
                process_launcher=launch)
        self.assertEqual(exit_code, 1)
        self.assertEqual(len(launches), 0)
        result = self.printed(mock_print)
        self.assertEqual(result['codes'], ['TASK_DRIVER_BUSY'])
        self.assertEqual(result['restart_count'], 1)
        self.assertEqual(result['restarts'], history)

    @patch('llmtool.task_submission_cli._print')
    @patch('llmtool.pm_caller.guarded', side_effect=lambda func, *a, **kw: func)
    @patch('llmtool.pm_caller.check_caller', return_value='test-caller-key')
    def test_source_preflight_unknown_after_restart_reports_history(
            self, _check_caller, _guarded, mock_print):
        history = [{'old': TREE_A, 'new': TREE_B}]
        advance, calls = self.advance([])
        launch, launches = self.launcher()
        with patch.dict(os.environ, {
                task_submission_cli._DRIVE_RESTART_ENV: json.dumps(history)}):
            exit_code = task_submission_cli.run_task_drive(
                self.args(), store=self.store, advance_call=advance,
                sleep=lambda _: None, code_tree_read=self.reader([None]),
                process_launcher=launch)
        self.assertEqual(exit_code, 1)
        self.assertEqual(len(calls), 0)
        self.assertEqual(len(launches), 0)
        result = self.printed(mock_print)
        self.assertEqual(result['codes'], ['LLMTOOL_SOURCE_UNKNOWN'])
        self.assertEqual(result['restart_count'], 1)
        self.assertEqual(result['restarts'], history)

    @patch('llmtool.task_submission_cli._print')
    @patch('llmtool.pm_caller.guarded', side_effect=lambda func, *a, **kw: func)
    @patch('llmtool.pm_caller.check_caller', return_value='test-caller-key')
    def test_unknown_tree_at_start_never_restarts(
            self, _check_caller, _guarded, mock_print):
        advance, calls = self.advance([])
        launch, launches = self.launcher()
        exit_code = task_submission_cli.run_task_drive(
            self.args(), store=self.store, advance_call=advance,
            sleep=lambda _: None, code_tree_read=self.reader([None]),
            process_launcher=launch)
        self.assertEqual(exit_code, 1)
        self.assertEqual(len(calls), 0)
        self.assertEqual(len(launches), 0)
        result = self.printed(mock_print)
        self.assertEqual(result['step'], 'RESTART_REQUIRED')
        self.assertEqual(result['codes'], ['LLMTOOL_SOURCE_UNKNOWN'])
        self.assertEqual(result['restart_count'], 0)

    @patch('llmtool.task_submission_cli._print')
    @patch('llmtool.pm_caller.guarded', side_effect=lambda func, *a, **kw: func)
    @patch('llmtool.pm_caller.check_caller', return_value='test-caller-key')
    def test_unknown_tree_mid_drive_never_restarts(
            self, _check_caller, _guarded, mock_print):
        advance, _calls = self.advance([
            {'task_id': 'task-1', 'step': 'RUN_REMOTE_TEST', 'codes': []},
        ])
        launch, launches = self.launcher()
        exit_code = task_submission_cli.run_task_drive(
            self.args(), store=self.store, advance_call=advance,
            sleep=lambda _: None,
            code_tree_read=self.reader([TREE_A, TREE_A, None]),
            process_launcher=launch)
        self.assertEqual(exit_code, 1)
        self.assertEqual(len(launches), 0)
        result = self.printed(mock_print)
        self.assertEqual(result['step'], 'RESTART_REQUIRED')
        self.assertEqual(result['codes'], ['LLMTOOL_SOURCE_UNKNOWN'])
        self.assertEqual(result['restart_count'], 0)

    @patch('llmtool.task_submission_cli._print')
    @patch('llmtool.pm_caller.guarded', side_effect=lambda func, *a, **kw: func)
    @patch('llmtool.pm_caller.check_caller', return_value='test-caller-key')
    def test_cap_reached_returns_restart_required(
            self, _check_caller, _guarded, mock_print):
        history = [{'old': TREE_A, 'new': TREE_B}
                   for _ in range(task_submission_cli.MAX_DRIVE_SOURCE_RESTARTS)]
        advance, _calls = self.advance([
            {'task_id': 'task-1', 'step': 'RUN_REMOTE_TEST', 'codes': []},
        ])
        launch, launches = self.launcher()
        with patch.dict(os.environ, {
                task_submission_cli._DRIVE_RESTART_ENV: json.dumps(history)}):
            exit_code = task_submission_cli.run_task_drive(
                self.args(), store=self.store, advance_call=advance,
                sleep=lambda _: None,
                code_tree_read=self.reader([TREE_B, TREE_B, TREE_C]),
                process_launcher=launch)
        self.assertEqual(exit_code, 1)
        self.assertEqual(len(launches), 0)
        result = self.printed(mock_print)
        self.assertEqual(result['step'], 'RESTART_REQUIRED')
        self.assertEqual(result['codes'], ['LLMTOOL_SOURCE_CHANGED'])
        self.assertEqual(result['restart_count'],
                         task_submission_cli.MAX_DRIVE_SOURCE_RESTARTS)
        self.assertEqual(result['restarts'], history)

    @patch('llmtool.task_submission_cli._print')
    @patch('llmtool.pm_caller.guarded', side_effect=lambda func, *a, **kw: func)
    @patch('llmtool.pm_caller.check_caller', return_value='test-caller-key')
    def test_flag_absent_keeps_the_existing_result(
            self, _check_caller, _guarded, mock_print):
        argv = [item for item in self.argv
                if item != '--restart-on-source-change']
        advance, _calls = self.advance([
            {'task_id': 'task-1', 'step': 'RUN_REMOTE_TEST', 'codes': []},
        ])
        launch, launches = self.launcher()
        exit_code = task_submission_cli.run_task_drive(
            self.args(argv), store=self.store, advance_call=advance,
            sleep=lambda _: None,
            code_tree_read=self.reader([TREE_A, TREE_A, TREE_B]),
            process_launcher=launch)
        self.assertEqual(exit_code, 1)
        self.assertEqual(len(launches), 0)
        self.assertEqual(self.printed(mock_print), {
            'task_id': 'task-1',
            'step': 'RESTART_REQUIRED',
            'result': None,
            'codes': ['LLMTOOL_SOURCE_CHANGED'],
            'steps': 1,
        })

    @patch('llmtool.task_submission_cli._print')
    @patch('llmtool.pm_caller.guarded', side_effect=lambda func, *a, **kw: func)
    @patch('llmtool.pm_caller.check_caller', return_value='test-caller-key')
    def test_final_output_reports_previous_restarts(
            self, _check_caller, _guarded, mock_print):
        history = [{'old': TREE_A, 'new': TREE_B}]
        advance, _calls = self.advance([
            {'task_id': 'task-1', 'step': 'READY_FOR_INTEGRATION', 'codes': []},
        ])
        launch, launches = self.launcher()
        with patch.dict(os.environ, {
                task_submission_cli._DRIVE_RESTART_ENV: json.dumps(history)}):
            exit_code = task_submission_cli.run_task_drive(
                self.args(), store=self.store, advance_call=advance,
                sleep=lambda _: None, code_tree_read=self.reader([TREE_B]),
                process_launcher=launch)
        self.assertEqual(exit_code, 0)
        self.assertEqual(len(launches), 0)
        result = self.printed(mock_print)
        self.assertEqual(result['restart_count'], 1)
        self.assertEqual(result['restarts'], history)
