"""Local PM stops with deterministic requests, silent children and group probes."""

from contextlib import redirect_stdout
import io
import os
from pathlib import Path
import signal
import subprocess
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import Mock, patch

from llmtool import codex_direct_developer as codex
from llmtool import developer_run_stop as stop
from llmtool import gw_agent_partial_restore as restore
from llmtool import task_submission_cli as cli
from llmtool.developer_routes import base
from llmtool.providers import cli_lifecycle
from test_remote_lost_connection_end_5188 import _FakeClock
import test_retry_start_agy_3495_b2r as agy
import test_task_codex_delegate as direct


class LocalStopTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.dev = dict(state='DEVELOPER_DISPATCHING', assignment_id='first',
                        provider_profile='agy')
        self.store = SimpleNamespace(root=self.root, get=lambda task: {
            'developer': self.dev, 'pm_session_id': 'pm'})
        self.clock = _FakeClock()
        for module in (stop, base, codex, cli_lifecycle):
            clock = patch.object(module, 'time', self.clock)
            clock.start()
            self.addCleanup(clock.stop)

    def request(self):
        self.assertEqual(stop.request(self.store, 'other', 'pm'), stop.NO_RUN)
        self.assertEqual(stop.request(self.store, 'one', 'pm'), stop.ENDING)
        return []

    @stop.supervised
    def exercise(self, route, when, confirmed=True):
        self.dev['provider_profile'] = route
        child = Mock(pid=318, returncode=None)
        child.poll.return_value = None
        selector = Mock()
        selector.get_map.side_effect = [True, True, False]
        selector.select.side_effect = lambda timeout: self.request()

        def wait(timeout):
            child.returncode = -signal.SIGKILL
            return child.returncode

        child.wait.side_effect = wait
        if when == 'closed':
            selector.get_map.return_value = False
            selector.get_map.side_effect = None

            def closed_wait(timeout):
                child.wait.side_effect = wait
                self.clock.sleep(600 - stop.WAIT_SECONDS)
                self.request()
                raise subprocess.TimeoutExpired('fixture', timeout)
            child.wait.side_effect = closed_wait

        def run():
            if when == 'before':
                self.request()
            if route == 'agy':
                return base._default_runner(['agy'], self.root, {}, 600, on_child=Mock())
            return codex.run(root=self.root, prompt='Edit the note.', model='fixture',
                             reasoning_effort='high', timeout=600, dispatch_store=self.store,
                             dispatch_task_id='one')

        def group(pid, sig):
            self.assertEqual(pid, child.pid)
            if sig == 0:
                if confirmed:
                    raise ProcessLookupError
                raise PermissionError
            self.assertEqual(sig, signal.SIGKILL)

        with patch.object(codex.shutil, 'which', return_value='/fixture/codex'), \
                patch.object(codex, '_environment', return_value={}), \
                patch.object(codex, '_argv', return_value=['codex']), \
                patch.object(codex.worker_dispatch, 'authorize_dispatch'), \
                patch.object(subprocess, 'Popen', return_value=child) as spawn, \
                patch.object(os, 'getpgid', return_value=child.pid), \
                patch.object(os, 'killpg', side_effect=group) as kill, \
                patch.object(os, 'set_blocking'), \
                patch.object(base.selectors, 'DefaultSelector', return_value=selector), \
                self.assertRaises(stop.LocalStop):
            stop.stoppable_call(self.store, 'one', self.dev, run)
        if when == 'before':
            spawn.assert_not_called()
            kill.assert_not_called()
        else:
            self.assertEqual(spawn.call_count, 1)
            self.assertTrue(spawn.call_args.kwargs['start_new_session'])
            kill.assert_any_call(child.pid, signal.SIGKILL)
            kill.assert_any_call(child.pid, 0)
        self.assertEqual(stop.current().proven, confirmed)

    def test_before_spawn_silent_and_after_pipe_eof(self):
        for route in ('agy', 'codex'):
            for when in ('before', 'silent', 'closed'):
                with self.subTest(route=route, when=when):
                    self.exercise(route, when)
            self.exercise(route, 'silent', confirmed=False)

    @stop.supervised
    def test_finished_child_keeps_result_and_missing_channel_is_optional(self):
        def finish():
            self.request()
            process = Mock()
            process.poll.return_value = 0
            stop.check_local(stop.local_channel(), process)
            return 'finished'

        self.assertEqual(stop.stoppable_call(self.store, 'one', self.dev, finish), 'finished')
        self.assertFalse(stop.current().requested)
        self.store.root = self.root / 'missing'
        run = Mock(return_value='ordinary')
        self.assertEqual(stop.stoppable_call(self.store, 'one', self.dev, run), 'ordinary')
        run.assert_called_once_with()

    @stop.supervised
    def test_caller_receives_local_reply_and_other_routes_refuse(self):
        def answer(seconds):
            run = stop.current()
            self.assertTrue(run.poll())
            run.proven = True
            run.reply()

        with patch.object(self.clock, 'sleep', answer):
            self.assertEqual(stop.stoppable_call(self.store, 'one', self.dev, stop.request,
                                                 self.store, 'one', 'pm'), stop.LOCAL_STOPPED)
        for profile in ('gw-agent', 'claude', 'opencode'):
            self.dev['provider_profile'] = profile
            with stop.unsupported_place(self.store, 'one', self.dev):
                self.assertEqual(stop.request(self.store, 'one', 'pm'), stop.UNSUPPORTED)


class DelegateTests(unittest.TestCase):
    def fixture(self, case):
        fixture = case()
        self.addCleanup(fixture.doCleanups)
        fixture.setUp()
        return fixture

    def interrupt(self, case, task, confirmed):
        with patch.object(stop, 'time', _FakeClock()):
            self.assertEqual(stop.request(case.store, task['task_id'], task.get('pm_session_id')),
                             stop.ENDING)
        run = stop.current()
        run.proven = confirmed
        stop.check_local(run, SimpleNamespace(poll=lambda: None))

    def check_record(self, dev, confirmed):
        self.assertEqual(dev['state'], 'DEVELOPER_OUTCOME_UNKNOWN')
        self.assertEqual(dev['error_code'], stop.LOCAL_STOPPED if confirmed
                         else stop.LOCAL_UNCONFIRMED)
        self.assertEqual(dev['execution']['cleanup_status'], 'CONFIRMED' if confirmed else 'UNKNOWN')
        self.assertIsNone(dev['artifact'])
        self.assertEqual(dev['run_place'], {'where': 'MAC'})
        self.assertTrue(stop.is_stop(dev))
        self.assertIsNone(cli._repair_run_stamp('one', dev, None))
        if not confirmed:
            self.assertEqual(dev['error_cause'], stop.REQUESTED)

    def agy_stop(self, confirmed):
        case = self.fixture(agy.AgyRetryStartTests)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        case.store.root = Path(tmp.name).resolve()
        task = case.store.add(agy.task_record())
        case.store.record_agy_launch = Mock(side_effect=lambda task_id, **kw: case.store.get(task_id))

        def runner(route, request, **callbacks):
            callbacks['on_launch']()
            callbacks['on_child'](318)
            self.interrupt(case, task, confirmed)

        with patch.object(codex, 'process_start_time', return_value='fixture'), \
                patch.object(os, 'getpgid', return_value=318), \
                patch.object(restore, 'settle_marker_blocked',
                             return_value=(restore.AGY_BLOCKED_D6_DIRTY, 'SAVE_FAILED')) as settle:
            self.assertEqual(cli.run_task_agy_delegate(case.agy_args(task['task_id']),
                             store=case.store, route_runner=runner), 1)
        dev = case.store.get(task['task_id'])['developer']
        self.check_record(dev, confirmed)
        case.store.record_agy_launch.assert_called_once()
        cli.run_task_direct_result_event.assert_not_called()
        if confirmed:
            settle.assert_called_once()
            self.assertEqual(settle.call_args.kwargs['write_paths'], [agy.WRITE])
            self.assertEqual(dev['error_cause'], restore.AGY_BLOCKED_D6_DIRTY)
            self.assertEqual(dev['error_cause_detail'], 'AGY_SETTLE_SAVE_FAILED')
        else:
            settle.assert_not_called()
            cli.task_completion._worktree_diff.assert_not_called()

    def test_agy_settle_refusal(self):
        self.agy_stop(True)

    def test_agy_unproven_skips_worktree(self):
        self.agy_stop(False)

    def codex_stop(self, confirmed):
        direct.setUpModule()
        self.addCleanup(direct.tearDownModule)
        case = self.fixture(direct.CodexDelegateTests)
        home = case.home
        task = case._task()
        source = case.root / 'src.py'

        def runner(**kwargs):
            kwargs['launch_callback'](318, 'fixture', 318)
            source.write_text('VALUE = 2\n')
            self.interrupt(case, task, confirmed)

        with patch.dict(os.environ, XDG_CONFIG_HOME=str(home / '.config'),
                        XDG_STATE_HOME=str(home / '.local' / 'state')), \
                redirect_stdout(io.StringIO()), \
                patch.object(cli.worker_availability, 'observe') as observe:
            status, saved, callback = cli._with_quota_observation(
                case.store, task['task_id'], lambda: case._dispatch(task, codex_error=runner))
        self.assertEqual(status, 1)
        callback.assert_not_called()
        observe.assert_not_called()
        dev = saved['developer']
        self.check_record(dev, confirmed)
        path = restore.codex_blocked_state_path(case.store, task['task_id'], dev['assignment_id'])
        if confirmed:
            self.assertEqual(dev['error_cause'], restore.CODEX_BLOCKED_EDITS_SAVED)
            self.assertIn('VALUE = 2', path.read_text())
            self.assertEqual(source.read_text(), 'VALUE = 1\n')
        else:
            self.assertFalse(path.exists())
            self.assertEqual(source.read_text(), 'VALUE = 2\n')

    def test_codex_private_save_and_restore(self):
        self.codex_stop(True)

    def test_codex_unproven_leaves_edit_alone(self):
        self.codex_stop(False)
