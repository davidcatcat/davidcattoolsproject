"""#3282: refuse new Developer dispatches when a COMPANION_READ path is missing."""

import io
import json
import types
import unittest
from contextlib import redirect_stderr, redirect_stdout
from unittest import mock

from llmtool import pm_caller, read_scope_advice, task_submission_cli, worker_availability
from llmtool.errors import LLMToolError

POLICY_JSON = 'tools/llmtool/policy.json'
DRIFT_CHECK = read_scope_advice.GUIDANCE_DRIFT_CHECK


def _args(**kw):
    values = dict(
        task_id='1' * 32,
        provider='agy',
        acceptance=['update policy limit'],
        read_path=[],
        write_path=[POLICY_JSON],
        repair_packet=None,
        reassign_from=None,
        high_debug_task=None,
        read_scope_reason=None,
        read_scope_check=False,
        timeout=None,
        cwd='/nonexistent-d6',
    )
    values.update(kw)
    return types.SimpleNamespace(**values)


class CompanionReadGateTest(unittest.TestCase):
    def setUp(self):
        self.store = mock.Mock()
        self.store.get.return_value = {'pm_assignment': {'goal': 'g'}, 'request': 'r'}
        patcher = mock.patch.object(read_scope_advice, 'git_exists', return_value=lambda _p: False)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_policy_json_write_without_companion_is_refused(self):
        call = mock.Mock()
        err = io.StringIO()
        with redirect_stderr(err), self.assertRaises(LLMToolError) as ctx:
            task_submission_cli._delegate_with_scope_advice(_args(), self.store, call)
        self.assertEqual(ctx.exception.code, task_submission_cli.DELEGATE_COMPANION_READ_MISSING)
        self.assertTrue(ctx.exception.prelaunch_refusal)
        self.assertIn(DRIFT_CHECK, str(ctx.exception))
        call.assert_not_called()
        self.store.append_read_scope_advice.assert_not_called()
        self.assertEqual(err.getvalue(), '')

    def test_checked_delegate_continuation_refuses_before_launch(self):
        self.store.get.return_value = {
            'task_id': '1' * 32,
            'continues': '0' * 32,
            'continuation_reason': 'PM_SPEC_CORRECTION',
            'pm_assignment': {'goal': 'g'},
            'request': 'r',
        }
        with mock.patch.object(pm_caller, 'check_caller'), \
                mock.patch.object(worker_availability, 'quota_refusal', return_value=None), \
                mock.patch.object(task_submission_cli, 'run_task_delegate') as delegate:
            with self.assertRaises(LLMToolError) as ctx:
                task_submission_cli.run_task_delegate_checked(_args(), store=self.store)
        self.assertEqual(ctx.exception.code, task_submission_cli.DELEGATE_COMPANION_READ_MISSING)
        self.assertIn(DRIFT_CHECK, str(ctx.exception))
        delegate.assert_not_called()
        self.store.append_read_scope_advice.assert_not_called()

    def test_policy_json_write_with_companion_in_read_passes(self):
        call = mock.Mock(return_value=0)
        err = io.StringIO()
        with redirect_stderr(err):
            code = task_submission_cli._delegate_with_scope_advice(
                _args(read_path=[DRIFT_CHECK]), self.store, call)
        self.assertEqual(code, 0)
        call.assert_called_once()
        self.store.append_read_scope_advice.assert_not_called()

    def test_policy_json_write_with_companion_in_write_passes(self):
        call = mock.Mock(return_value=0)
        err = io.StringIO()
        with redirect_stderr(err):
            code = task_submission_cli._delegate_with_scope_advice(
                _args(write_path=[POLICY_JSON, DRIFT_CHECK]), self.store, call)
        self.assertEqual(code, 0)
        call.assert_called_once()
        self.store.append_read_scope_advice.assert_not_called()

    def test_repair_packet_dispatch_is_not_refused(self):
        call = mock.Mock(return_value=0)
        err = io.StringIO()
        with redirect_stderr(err):
            code = task_submission_cli._delegate_with_scope_advice(
                _args(repair_packet={'finding': 'fix policy'}), self.store, call)
        self.assertEqual(code, 0)
        call.assert_called_once()
        self.assertIn(read_scope_advice.COMPANION_READ, err.getvalue())
        self.store.append_read_scope_advice.assert_called_once()

    def test_direct_reassignment_is_not_refused(self):
        call = mock.Mock(return_value=0)
        err = io.StringIO()
        with redirect_stderr(err):
            code = task_submission_cli._delegate_with_scope_advice(
                _args(reassign_from='assign-1'), self.store, call)
        self.assertEqual(code, 0)
        call.assert_called_once()
        self.assertIn(read_scope_advice.COMPANION_READ, err.getvalue())
        self.store.append_read_scope_advice.assert_called_once()

    def test_companion_write_stays_advisory(self):
        call = mock.Mock(return_value=0)
        err = io.StringIO()
        with redirect_stderr(err):
            code = task_submission_cli._delegate_with_scope_advice(
                _args(write_path=['CLAUDE.md']), self.store, call)
        self.assertEqual(code, 0)
        call.assert_called_once()
        self.assertIn(read_scope_advice.COMPANION_WRITE, err.getvalue())
        self.store.append_read_scope_advice.assert_called_once()

    def test_read_scope_check_dry_run_prints_only(self):
        call = mock.Mock()
        out = io.StringIO()
        with redirect_stdout(out):
            code = task_submission_cli._delegate_with_scope_advice(
                _args(read_scope_check=True), self.store, call)
        self.assertEqual(code, 0)
        payload = json.loads(out.getvalue())
        self.assertEqual(
            [(item['kind'], item['path']) for item in payload['scope_advice']],
            [(read_scope_advice.COMPANION_READ, DRIFT_CHECK)],
        )
        call.assert_not_called()
        self.store.append_read_scope_advice.assert_not_called()

    def test_advice_exception_is_not_refused(self):
        call = mock.Mock(return_value=0)
        with mock.patch.object(task_submission_cli, '_scope_advice_items',
                               side_effect=RuntimeError('boom')):
            code = task_submission_cli._delegate_with_scope_advice(_args(), self.store, call)
        self.assertEqual(code, 0)
        call.assert_called_once()

    def test_selector_exception_is_not_refused(self):
        call = mock.Mock(return_value=0)
        err = io.StringIO()
        with mock.patch.object(read_scope_advice, 'blocking_companion_read_paths',
                               side_effect=RuntimeError('boom')), redirect_stderr(err):
            code = task_submission_cli._delegate_with_scope_advice(_args(), self.store, call)
        self.assertEqual(code, 0)
        call.assert_called_once()


if __name__ == '__main__':
    unittest.main()
