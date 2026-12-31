"""Stop one live connection. All host replies, child processes and clocks are local doubles."""

import io
import json
import os
from pathlib import Path
import subprocess
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest import mock

from llmtool import developer_run_stop as stop
from llmtool import remote_developer_run as remote
from llmtool import remote_run_process as process
from llmtool import task_submission_cli as cli
from llmtool.cli import parser_for_cli

import test_opencode_remote_run_3987 as opencode
import test_remote_claude_route_wiring_3718 as claude
from test_remote_lost_connection_end_5188 import _FakeClock, _json_process


def setUpModule():
    claude.setUpModule()


def tearDownModule():
    claude.tearDownModule()


OWNER = 'pm-stop-run'


class ChannelTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name).resolve()
        self.dev = dict(state='DEVELOPER_DISPATCHING', assignment_id='first',
                        provider_profile='claude')
        self.store = SimpleNamespace(root=self.root, get=lambda task_id: {
            'pm_session_id': OWNER, 'developer': self.dev})
        self.run = stop.Run()
        self.run.bind(self.store, 'one', self.dev)
        self.clock = _FakeClock()
        patch = mock.patch.object(stop, 'time', self.clock)
        patch.start()
        self.addCleanup(patch.stop)

    def command(self, owner=OWNER, task='one'):
        args = parser_for_cli().parse_args(
            ['task', 'stop-run', task, '--reason', 'scope changed', '--pm-session', owner])
        out = io.StringIO()
        with mock.patch.dict(os.environ, CLAUDE_CODE_SESSION_ID='', CODEX_THREAD_ID=''):
            status = cli.run_task_stop_run(args, store=self.store, stdout=out)
        result = json.loads(out.getvalue())
        return result['codes'][0] if status else result['code']

    def test_missing_store_directory_runs_once_without_a_channel(self):
        self.store.root = self.root / 'missing'
        call = mock.Mock()
        result = stop.unsupported_call(self.store, 'one', self.dev, call)
        self.assertIs(result, call.return_value)
        call.assert_called_once_with()
        self.assertEqual(self.command(), stop.NO_RUN)
        self.assertFalse(self.store.root.exists())

    def test_failed_publication_releases_file_before_run(self):
        create = tempfile.mkstemp
        for module, operation in ((stop.fcntl, 'flock'), (os, 'write'), (os, 'replace')):
            with self.subTest(operation=operation):
                opened = []

                def capture(**kwargs):
                    fd, name = create(**kwargs)
                    opened.append(fd)
                    return fd, name

                with mock.patch.object(tempfile, 'mkstemp', capture), \
                        mock.patch.object(module, operation, side_effect=OSError()), \
                        self.run.active(remote=True):
                    self.assertIsNone(self.run.fd)
                    self.assertEqual(list(self.root.iterdir()), [])
                    with self.assertRaises(OSError):
                        os.fstat(opened[0])
                    self.assertEqual(stop.request(self.store, 'one', OWNER), stop.NO_RUN)

    def test_failed_removal_preserves_run_error_and_releases_lock(self):
        self.dev['provider_profile'] = 'gw-agent'
        for error in (OSError(), KeyboardInterrupt()):
            with self.subTest(error=type(error)), self.assertRaises(type(error)) as caught:
                with mock.patch.object(Path, 'unlink', side_effect=OSError()), \
                        stop.unsupported_place(self.store, 'one', self.dev):
                    self.assertEqual(stop.request(self.store, 'one', OWNER), stop.UNSUPPORTED)
                    raise error
            self.assertIs(caught.exception, error)
            self.assertEqual(self.command(), stop.NO_RUN)

    def test_refusals_write_nothing_and_stale_file_is_inactive(self):
        self.assertEqual(self.command(), stop.NO_RUN)
        with self.run.active(remote=False):
            self.assertEqual(self.command(), stop.UNSUPPORTED)
            self.assertEqual(self.run.path.read_bytes(), b'L')
        with self.run.active(remote=True):
            self.assertEqual(self.command('pm-another'), 'PM_CALLER_NOT_TASK_OWNER')
            self.assertEqual(self.command(task='two'), stop.NO_RUN)
            self.assertEqual(self.run.path.read_bytes(), b'R')
        self.run.path.write_bytes(b'R')
        self.run.path.chmod(0o600)
        self.assertEqual(self.command(), stop.NO_RUN)
        self.assertEqual(self.run.path.read_bytes(), b'R')

    def test_old_descriptor_cannot_request_a_later_attempt_of_same_assignment(self):
        with self.run.active(remote=True):
            old = os.open(self.run.path, os.O_RDWR)
            self.addCleanup(os.close, old)
        with self.run.active(remote=True):
            os.pwrite(old, b'S', 1)
            self.assertFalse(self.run.poll())
            self.assertEqual(self.command(), stop.ENDING)
            self.assertTrue(self.run.poll())
            self.assertAlmostEqual(sum(self.clock.sleeps), stop.WAIT_SECONDS)
        os.close(self.run.fd)

    def test_command_reads_only_the_delegate_reply(self):
        for proven, code in ((False, stop.UNPROVEN), (True, stop.STOPPED)):
            run = stop.Run()
            run.bind(self.store, 'one', self.dev)

            def answer(_seconds):
                self.assertTrue(run.poll())
                run.proven = proven
                run.reply()

            with run.active(remote=True), mock.patch.object(self.clock, 'sleep', answer):
                self.assertEqual(self.command(), code)
            os.close(run.fd)

    @stop.supervised
    def test_silent_ssh_child_is_ended_by_its_own_waiter(self):
        run = stop.current()
        run.bind(self.store, 'one', self.dev)
        started = threading.Event()
        ended = threading.Event()
        child = mock.MagicMock(returncode=-9)
        child.__enter__.return_value = child
        child.kill.side_effect = ended.set

        def silent(**kwargs):
            started.set()
            ended.wait()
            return None, b''

        child.communicate.side_effect = silent
        wait = process.HostReportWait(30, start_deadline=110, report_after_start=20,
                                      final_deadline=130)

        def poll(*args):
            started.wait()
            if not run.requested:
                os.pwrite(run.fd, b'S', 1)
            else:
                ended.set()
            return [], [], []

        with run.active(remote=True), mock.patch.object(process, 'time', self.clock), \
                mock.patch.object(process.select, 'select', poll), \
                mock.patch.object(process.subprocess, 'Popen', return_value=child):
            try:
                result = process._start_anchored_transport(['ssh'], 'script', wait)
            finally:
                ended.set()
        child.kill.assert_called_once_with()
        self.assertEqual(result.returncode, -9)


class RemoteStopTests(opencode._RemoteCase):
    def test_claude_proof_releases_only_confirmed_run_and_never_collects(self):
        for name, confirmed in (('a', True), ('b', False)):
            with self.subTest(confirmed=confirmed):
                dirs = claude._DirTransport()
                calls = []
                replies = []

                def transport(argv, script, timeout):
                    if script == remote._HOST_CANCEL_CLAIM_SCRIPT:
                        return _json_process(argv, dict(ok=True, state='LAUNCHED', boot_id='boot-1'))
                    if script == remote._HOST_HOLD_CHECK_SCRIPT:
                        return _json_process(argv, dict(ok=True, state=(
                            'TERMINATED' if confirmed else 'SAME_BOOT')))
                    calls.append('run')
                    replies.append(stop.request(case.store, case.args.task_id, OWNER))
                    raise subprocess.TimeoutExpired(argv, timeout,
                                                     output=claude.STARTED + b'B boot-1\nS\n')

                case = claude._Run(self.tmp, name=name, setting=claude._remote_setting(),
                                   dir_transport=dirs, process_transport=transport)
                case.store.root = self.tmp
                case.store.task['pm_session_id'] = OWNER
                with case.active(), mock.patch.object(stop, 'time', _FakeClock()), \
                        mock.patch.object(remote, 'time', _FakeClock()):
                    self.assertEqual(case.delegate(), 1)
                    held = remote._host_hold_path(claude._host_entry()['host']).exists()
                self.assertEqual(held, not confirmed)
                self.assertEqual(calls, ['run'])
                self.assertEqual(replies, [stop.ENDING])
                self.assertEqual(dirs.ops, ['prepare', 'remove'])
                self.assertEqual((case.d6 / 'src.py').read_bytes(), claude.ORIGINAL)
                dev = case.developer
                self.assertEqual(dev['error_code'], stop.STOPPED if confirmed else
                                 remote.REMOTE_PROCESS_CLEANUP_UNCONFIRMED)
                self.assertEqual(dev['execution']['cleanup_status'],
                                 'CONFIRMED' if confirmed else 'UNKNOWN')
                self.assertTrue(stop.is_stop(dev))
                self.assertIsNone(cli._repair_run_stamp('one', dev, None))
                self.assertFalse(cli.worker_availability.route_failure(case.store.task))

    @stop.supervised
    def test_opencode_cancel_before_launch_never_retries_another_host_or_mac(self):
        calls = []
        store = opencode._Store()
        store.root = self.tmp
        developer = dict(assignment_id='attempt', state='DEVELOPER_DISPATCHING',
                         provider_profile='opencode')
        store.record.update(pm_session_id=OWNER, developer=developer)
        task_id = store.record['task_id']
        stop.current().bind(store, task_id, developer)

        def transport(argv, script, timeout):
            if script == remote._HOST_CANCEL_CLAIM_SCRIPT:
                return _json_process(argv, dict(ok=True, state='CANCELLED'))
            calls.append(stop.request(store, task_id, OWNER))
            raise ConnectionError()

        dirs = opencode._DirTransport()
        with mock.patch.object(stop, 'time', _FakeClock()), \
                mock.patch.object(cli.opencode_direct_developer, '_run_local') as local, \
                self.assertRaises(opencode.DirectOpenCodeError) as caught:
            self._run(process_transport=transport, dir_transport=dirs,
                      more_host_entries=(dict(self.entry, host='second.example'),),
                      overflow_to_local=True, dispatch_store=store)
        self.assertEqual(caught.exception.direct_opencode_code, stop.STOPPED)
        self.assertEqual(calls, [stop.ENDING])
        self.assertEqual(dirs.ops, ['prepare', 'remove'])
        local.assert_not_called()
        self.assertTrue(stop.current().proven)

    def test_no_quota_or_route_observation(self):
        class Store:
            record_worker_observation = mock.Mock()

            def get(self, task_id):
                return {'developer': self.dev}

        store = Store()
        store.dev = None

        def finish():
            store.dev = dict(provider_profile='opencode', error_code=stop.STOPPED,
                             state='DEVELOPER_OUTCOME_UNKNOWN',
                             execution={'cleanup_status': 'CONFIRMED'})

        with mock.patch.object(cli.worker_availability, 'observe') as observe:
            cli._with_quota_observation(store, 'one', finish)
        observe.assert_not_called()
