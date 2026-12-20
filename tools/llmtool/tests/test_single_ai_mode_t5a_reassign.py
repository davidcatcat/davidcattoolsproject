"""#3830 T5: same-route direct reassignment under single-AI mode.

Design note: docs/design/single-ai-mode-3830.md section 3.5.

The mode is set by replacing ``single_ai_mode.enabled`` (the module's reader),
never by editing a policy file. Dispatch entries are set with the shared
private worker policy fixture. No credential-shaped string is used.
"""

from contextlib import redirect_stdout
import io
import os
from pathlib import Path
import sys
from types import SimpleNamespace
import unittest
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import llmtool.direct_reassignment as dr
from llmtool import single_ai_mode, worker_dispatch
from llmtool import task_submission_cli as submission_cli
from llmtool.errors import LLMToolError
from llmtool.task_store import TaskStore, new_id
from llmtool.task_submission_cli import run_task_delegate_checked

import review_trust_fixture
import test_auto_reassign_2446_2449 as auto_fixture
import test_direct_reassignment_inspect as inspect_fixture
import worker_policy_fixture


def setUpModule():
    review_trust_fixture.start_module()
    worker_policy_fixture.start_module()


def tearDownModule():
    worker_policy_fixture.stop_module()
    review_trust_fixture.stop_module()


def _mode(value):
    return patch.object(single_ai_mode, 'enabled', return_value=value)


def _decisions(allowed):
    """A dispatch reader: ALLOWED only for the worker keys in ``allowed``."""
    def evaluate(worker_key, _owner_ref=None, _task_id=None):
        ok = worker_key in allowed
        return worker_dispatch.PolicyDecision(
            worker_key, ok, 'OWNER_POLICY_ALLOWED' if ok else 'WORKER_PAUSED', None)
    return patch.object(worker_dispatch, 'evaluate', side_effect=evaluate)


class SameRouteInspectTests(unittest.TestCase):
    """``direct_reassignment.inspect`` for an OpenCode Task reassigned to OpenCode."""

    # Reuse the stub Task, D6 registration and snapshot of the inspect tests.
    setUp = inspect_fixture.DirectReassignmentInspectTests.setUp
    _registration = inspect_fixture.DirectReassignmentInspectTests._registration
    _snapshot = inspect_fixture.DirectReassignmentInspectTests._snapshot
    _evidence = inspect_fixture.DirectReassignmentInspectTests._evidence
    _developer = inspect_fixture.DirectReassignmentInspectTests._developer
    _task = inspect_fixture.DirectReassignmentInspectTests._task
    _args = inspect_fixture.DirectReassignmentInspectTests._args
    _run = inspect_fixture.DirectReassignmentInspectTests._run

    SAME = inspect_fixture.SOURCE_PROFILE

    def _refused(self):
        with self.assertRaises(LLMToolError) as ctx:
            self._run(profile=self.SAME)
        self.assertIn(inspect_fixture.ASSIGNMENT_MISMATCH,
                      inspect_fixture._error_codes(ctx.exception))

    def test_mode_on_no_other_route_allowed_accepts_same_route(self):
        with _mode(True), _decisions({'opencode-developer'}) as evaluate:
            result = self._run(profile=self.SAME)
        self.assertFalse(result.resumed)
        self.assertNotEqual(result.assignment, inspect_fixture.OLD_ASSIGNMENT)
        self.assertEqual(result.successor.trusted_agent_id, inspect_fixture.SOURCE_AGENT)
        self.assertEqual(result.successor.session_ref, 'handoff-' + result.assignment)
        self.assertNotEqual(result.successor, result.original)
        # The other route's entry and the same route's entry were both read here.
        self.assertEqual({call.args[0] for call in evaluate.call_args_list},
                         {'agy', 'opencode-developer'})

    def test_mode_on_other_route_allowed_refuses(self):
        with _mode(True), _decisions({'agy', 'opencode-developer'}):
            self._refused()

    def test_mode_on_same_route_entry_not_allowed_refuses(self):
        with _mode(True), _decisions(set()):
            self._refused()

    def test_mode_off_refuses_without_reading_entries(self):
        with _mode(False), _decisions({'opencode-developer'}) as evaluate:
            self._refused()
        evaluate.assert_not_called()


class SameRouteDelegateTests(unittest.TestCase):
    """The automatic choice and the TaskStore write, end to end on a real store."""

    _base = auto_fixture.AutoReassign2446And2449Tests
    setUp = _base.setUp
    _registry_path = _base._registry_path
    _write_opencode_model = _base._write_opencode_model
    _create_pm_task = _base._create_pm_task
    _delegate_args = _base._delegate_args
    _prepare_interrupted_assignment = _base._prepare_interrupted_assignment
    _launch_opencode_stub = _base._launch_opencode_stub
    _launch_agy_stub = _base._launch_agy_stub

    def _delegate(self, args, *, quota_refusal=None):
        launches = SimpleNamespace()
        quota = (patch.object(submission_cli.worker_availability, 'quota_refusal',
                              side_effect=quota_refusal)
                 if quota_refusal is not None else patch.object(
                     submission_cli, '_quota_gate', wraps=submission_cli._quota_gate))
        with patch.dict(os.environ, {'HOME': str(self.home)}), \
                patch('llmtool.pm_caller.check_caller', return_value=None), \
                patch.object(submission_cli.opencode_direct_developer, 'run',
                             side_effect=self._launch_opencode_stub()) as oc_run, \
                patch.object(submission_cli, 'run_route',
                             side_effect=self._launch_agy_stub()) as agy_run, \
                patch.object(submission_cli, '_agy_developer_profile',
                             return_value=('gemini-test', 'high')), \
                patch.object(submission_cli.shutil, 'which', return_value='/usr/bin/fake-cli'), \
                patch.object(submission_cli, 'run_task_direct_result_event', return_value=0), \
                quota, redirect_stdout(io.StringIO()):
            os.environ.pop('XDG_CONFIG_HOME', None)
            os.environ.pop('XDG_STATE_HOME', None)
            launches.oc, launches.agy = oc_run, agy_run
            try:
                launches.code = run_task_delegate_checked(args, store=self.store)
            except LLMToolError as exc:
                launches.error = exc
        return launches

    def _agy_task(self):
        self._write_opencode_model('opencode/deepseek-v4.1-flash-free#high')
        task = self._create_pm_task('agy')
        old, args = self._prepare_interrupted_assignment(task, 'agy')
        return task, old, args

    def test_mode_on_only_same_route_allowed_reassigns_to_same_route(self):
        task, old, args = self._agy_task()
        worker_policy_fixture.update(self.policy_path, 'opencode-developer', 'PAUSED')
        with _mode(True):
            result = self._delegate(args)
        self.assertEqual(result.code, 0)
        result.agy.assert_called_once()
        result.oc.assert_not_called()
        persisted = self.store.get(task['task_id'])
        saved = persisted['developer']
        handoff = saved['direct_handoffs'][-1]
        self.assertEqual((saved['provider_profile'], saved['state']),
                         ('agy', 'DEVELOPER_RESPONDED'))
        self.assertEqual((handoff['old_profile'], handoff['new_profile']), ('agy', 'agy'))
        self.assertEqual(handoff['old_assignment'], old['assignment_id'])
        self.assertNotEqual(saved['assignment_id'], old['assignment_id'])
        self.assertIn('REASSIGN', [entry['action'] for entry in persisted['dispatch_audit']
                                   if entry.get('assignment_id') == saved['assignment_id'] and
                                   entry.get('worker_key') == 'agy'])
        # At rest the same-route history stays valid after the mode is off.
        with _mode(False):
            reread = TaskStore(self.store.root).get(task['task_id'])
        self.assertEqual(reread['developer']['direct_handoffs'], saved['direct_handoffs'])

    def test_mode_on_other_route_allowed_takes_other_route_as_mode_off(self):
        task, _, args = self._agy_task()
        with _mode(True):
            result = self._delegate(args)
        self.assertEqual(result.code, 0)
        result.oc.assert_called_once()
        result.agy.assert_not_called()
        self.assertEqual(self.store.get(task['task_id'])['developer']['provider_profile'],
                         'opencode')

    def test_mode_on_other_route_quota_blocked_refuses_as_mode_off(self):
        task, old, args = self._agy_task()
        with _mode(True):
            result = self._delegate(args, quota_refusal=lambda _s, w, **_k: (
                'WORKER_QUOTA_UNAVAILABLE' if w == 'opencode-developer' else None))
        self.assertRegex(str(result.error), 'DIRECT_REASSIGN_ALTERNATE_UNAVAILABLE')
        result.oc.assert_not_called()
        result.agy.assert_not_called()
        self.assertEqual(self.store.get(task['task_id'])['developer']['assignment_id'],
                         old['assignment_id'])

    def test_no_allowed_route_refuses_in_both_modes(self):
        # Mode off with the other route paused: main's refusal. Mode on with
        # the same route's entry paused as well: the same refusal.
        for mode, paused in ((False, ('opencode-developer',)),
                             (True, ('opencode-developer', 'agy'))):
            with self.subTest(mode=mode):
                self.store = TaskStore(self.home / '.local/state/llmtool' / ('tasks-' + new_id()))
                (self.executor_root / 'sample.py').write_text('VALUE = 1\n', encoding='utf-8')
                task, old, args = self._agy_task()
                for worker in paused:
                    worker_policy_fixture.update(self.policy_path, worker, 'PAUSED')
                with _mode(mode):
                    result = self._delegate(args)
                for worker in paused:
                    worker_policy_fixture.update(self.policy_path, worker, 'ALLOWED')
                self.assertRegex(str(result.error), 'DIRECT_REASSIGN_NO_AUTHORIZED_ALTERNATE')
                result.oc.assert_not_called()
                result.agy.assert_not_called()
                self.assertEqual(self.store.get(task['task_id'])['developer']['assignment_id'],
                                 old['assignment_id'])

    def _store_write(self, task):
        current = self.store.get(task['task_id'])
        prepared = current['developer']
        pending = {key: value for key, value in prepared.items()
                   if key not in ('dispatch_boundary', 'provider_type', 'model')}
        developer = dict(pending, assignment_id=new_id(), session_id='dev-' + new_id(),
                         state='DEVELOPER_PENDING', provider_type=None, model=None)
        return self.store.reassign_direct_developer(
            task['task_id'], current=current, developer=developer,
            completion=current['completion'], verify_binding=lambda: True)

    def test_store_write_checks_the_mode_and_entries_itself(self):
        # The store reads the mode and the dispatch entries again; a caller's
        # verified binding does not stand in for them.
        task, old, _ = self._agy_task()
        cases = ((False, 'PAUSED'), (True, 'ALLOWED'))
        for mode, other in cases:
            with self.subTest(mode=mode, other=other):
                worker_policy_fixture.update(self.policy_path, 'opencode-developer', other)
                with _mode(mode), patch.dict(os.environ, {'HOME': str(self.home)}):
                    os.environ.pop('XDG_CONFIG_HOME', None)
                    os.environ.pop('XDG_STATE_HOME', None)
                    with self.assertRaises(LLMToolError) as ctx:
                        self._store_write(task)
                self.assertEqual(getattr(ctx.exception, 'task_store_error_code', None),
                                 'DIRECT_REASSIGN_EVIDENCE_INVALID')
                self.assertEqual(self.store.get(task['task_id'])['developer']['assignment_id'],
                                 old['assignment_id'])
        worker_policy_fixture.update(self.policy_path, 'opencode-developer', 'PAUSED')
        with _mode(True), patch.dict(os.environ, {'HOME': str(self.home)}):
            os.environ.pop('XDG_CONFIG_HOME', None)
            os.environ.pop('XDG_STATE_HOME', None)
            saved = self._store_write(task)
        handoff = saved['developer']['direct_handoffs'][-1]
        self.assertEqual((handoff['old_profile'], handoff['new_profile']), ('agy', 'agy'))


if __name__ == '__main__':
    unittest.main()
