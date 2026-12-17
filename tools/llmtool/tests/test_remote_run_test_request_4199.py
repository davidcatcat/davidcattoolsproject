"""Duplex run channel with local stand-ins for SSH, host and directory service."""

import hashlib
import os
from pathlib import Path
import shlex
import sys
import tempfile
import threading
import unittest
from unittest import mock

from llmtool import remote_developer_run as developer
from llmtool import remote_run_process as process
from test_remote_developer_run_3718 import REF, SHA, _ScriptedDirTransport, _host_entry


# Use the generated host's actual command, listener and framing. In place of
# bwrap the host double runs the command directly from the bind source.
_HOST = r'''
_write_frame(b'LLMTOOL_RUN_V1:STARTED\nS\n')
args = []
listener = _request_listener(args, sys.executable)
assert args[0] == '--ro-bind' and args[2] == '/tmp/llmtool-tests'
command = os.path.join(args[1], 'request-tests')


def start():
    threading.Thread(target=_serve_requests, args=(listener,), daemon=True).start()


def submit(data):
    client = socket.socket(socket.AF_UNIX)
    client.connect(os.path.join(args[1], 'channel'))
    try:
        client.sendall(data)
        client.shutdown(socket.SHUT_WR)
    except OSError:
        pass
    return client


def invoke(*args):
    call = subprocess.run([command, *args], capture_output=True)
    assert not call.stderr
    return bytes([call.returncode]) + call.stdout


def finish(data):
    _write_frame(b'E %d\n' % len(data) + data)
    _write_frame(b'X 0\n')
'''


class RequestTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.work = Path(tmp.name)
        self.dirs = _ScriptedDirTransport()
        self.live = threading.Event()

    def run_host(self, body, handler):
        def transport(argv, script, wait):
            self.assertEqual(argv[-4:-1], ('-I', '-S', '-c'))
            program = script.split("if __name__ == '__main__':")[0] + _HOST + body
            program += '\n_remove_staging()\n'
            command = [sys.executable, *shlex.split(' '.join(argv[-4:]))]
            return process._start_anchored_transport(command, program, wait)

        def run(runner, mapper):
            self.live.set()
            try:
                return runner(['/usr/local/bin/claude'], None, {}, 30)
            finally:
                self.live.clear()

        with mock.patch.object(developer, '_lock_dir', return_value=self.work / 'locks'):
            return developer.run_remote_developer(
                host_entry=_host_entry(), d6_root=self.work, head_sha=SHA, ref=REF,
                write_paths=('existing.txt',), account_name='acct-alpha', run_fn=run,
                dir_transport=self.dirs, process_transport=transport, request_tests=handler)

    def test_command_and_record_during_run(self):
        calls = []
        digest = hashlib.sha256(b'whole output').hexdigest()

        def answer(directory, timeout):
            calls.append((directory, self.live.is_set()))
            return {'exit_code': 3, 'excerpt': 'a\n中'}, (3, digest)

        result = self.run_host('start()\nfinish(invoke())', answer)
        self.assertTrue(result['ok'], result)
        self.assertEqual(calls, [(self.dirs.directory, True)])
        self.assertEqual(result['result'], (0, b'', b'\x03' + 'a\n中'.encode()))
        self.assertEqual(result['test_requests'], {'count': 1, 'results': [(3, digest)]})

    def test_rejects_arguments_and_non_requests(self):
        callback = mock.Mock()
        result = self.run_host(r'''
start()
assert invoke('extra') == b'\x02'
for data in (b'../other/file', b'?echo hello', b'??'):
    with submit(data) as client:
        try:
            assert not client.recv(1)
        except OSError:
            pass
finish(b'\x00' * 4)
''', callback)
        self.assertTrue(result['ok'], result)
        callback.assert_not_called()
        self.assertEqual(result['test_requests']['count'], 0)

    def test_both_pending_before_service_and_ordered_refusals(self):
        events = []
        first_done = threading.Event()

        def answer(**kwargs):
            events.append('begin')
            if len(events) == 1:
                events.append('refused')
                first_done.set()
                return 'NOT_ALLOWED', None
            events.append('raised' if first_done.is_set() else 'overlap')
            raise ValueError('private detail')

        result = self.run_host(r'''
with submit(b'?') as first, submit(b'?') as second:
    start()
    a = first.makefile('rb').read()
    b = second.makefile('rb').read()
finish(a + b + b'continued')
''', answer)
        self.assertTrue(result['ok'], result)
        self.assertEqual(events, ['begin', 'refused', 'begin', 'raised'])
        self.assertEqual(result['result'][2], b'\x01NOT_ALLOWED\x01TEST_REQUEST_FAILEDcontinued')
        self.assertEqual([code for code, _ in result['test_requests']['results']], [1, 1])

    def test_confirmed_stop_removes_directory_while_answer_pending(self):
        entered = self.work / 'entered'
        os.mkfifo(entered)
        release = threading.Event()
        events = []

        def answer(**kwargs):
            events.append('entered')
            with entered.open('wb') as signal:
                signal.write(b'x')
            release.wait()
            events.append('finished')
            return 7, None

        try:
            result = self.run_host(f'''
start()
with submit(b'?') as client:
    with open({str(entered)!r}, 'rb') as signal:
        assert signal.read(1) == b'x'
    _write_frame(b'T 1\\n')
''', answer)
            self.assertEqual(result['code'], developer.REMOTE_RUN_TIMEOUT, result)
            self.assertTrue(result['process_cleanup_confirmed'])
            self.assertEqual(result['test_requests'], {'count': 1, 'results': []})
            self.assertEqual([c[0] for c in self.dirs.calls], ['prepare', 'remove'])
            self.assertEqual(events, ['entered'])
        finally:
            release.set()

    def test_disabled_sandbox_arguments(self):
        captured = []

        def transport(argv, script, wait):
            self.assertEqual(argv[-2:], ('python3', '-'))
            self.assertFalse(hasattr(wait, 'request_channel'))
            host = {'__name__': 'host_double'}
            exec(script, host)
            self.assertIsNone(host['_write_packet'])
            args, _, _ = host['_sandbox_plan'](str(self.work), None, sys.executable)
            captured.append(args)
            return mock.Mock(stdout=b'LLMTOOL_RUN_V1:STARTED\nS\nX 0\n', returncode=0)

        for options in ({}, {'requests': None}):
            runner = process.build_remote_runner(
                user='runner', host='build-host.example', remote_dir=str(self.work),
                remote_executable=sys.executable, expected_executable=sys.executable,
                transport=transport, **options)
            self.assertEqual(runner([sys.executable], None, {}, 30), (0, b'', b''))
        expected = [
            '--unshare-user', '--unshare-ipc', '--unshare-pid', '--unshare-uts',
            '--unshare-cgroup-try', '--die-with-parent', '--new-session',
            '--proc', '/proc', '--dev', '/dev', '--tmpfs', '/tmp',
        ]
        for path in ('/usr', '/bin', '/sbin', '/lib', '/lib32', '/lib64', '/etc',
                     '/run/systemd/resolve'):
            expected.extend(['--ro-bind-try', path, path])
        cli = os.path.realpath(sys.executable)
        work = os.path.realpath(self.work)
        expected.extend(['--ro-bind', cli, cli, '--bind', work, work, '--chdir', work])
        self.assertEqual(captured, [expected, expected])
