"""#3987: an unreachable OpenCode host is remade on the Mac in the same call.

Every host call goes through injected transports; no SSH, network or host
access happens. The Mac CLI is a fixed local script under one temporary
directory. Fixed, non-secret values only (Owner #763 A).
"""

from __future__ import annotations

import base64
import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from llmtool import remote_developer_run as rdr
from llmtool import worker_dispatch
from llmtool.opencode_direct_developer import (
    DirectOpenCodeError,
    configuration,
    run,
)

HEAD = 'd' * 40
REF = 'refs/heads/task-3987'
SESSION = 'ses_Abc123'
STARTED = b'LLMTOOL_RUN_V1:STARTED\n'
REMOTE_EXECUTABLE = '/usr/local/bin/opencode'
REMOTE_SIGNIN_DIR = '/srv/opencode'


def _payload(script):
    marker = "base64.b64decode('"
    start = script.index(marker) + len(marker)
    end = script.index("'", start)
    return json.loads(base64.b64decode(script[start:end]).decode('utf-8'))


def _encoded_settings():
    return json.dumps(
        configuration(read_paths=['source.py'], write_paths=['source.py']),
        ensure_ascii=True, sort_keys=True, separators=(',', ':'), allow_nan=False,
    ).encode('ascii')


def _events():
    lines = (
        {'type': 'step_start', 'sessionID': SESSION},
        {'type': 'text', 'sessionID': SESSION, 'part': {'text': 'mac result'}},
        {'type': 'step_finish', 'sessionID': SESSION,
         'part': {'tokens': {'input': 3, 'output': 4}}},
    )
    return b''.join(json.dumps(event).encode('utf-8') + b'\n' for event in lines)


def _host_entry():
    return {
        'host': 'opencode-host.example',
        'user': 'runner',
        'repo_path': '/srv/repo',
        'executable': REMOTE_EXECUTABLE,
        'config_dirs': {'acct-alpha': '/srv/claude/alpha'},
        'opencode_data_dir': REMOTE_SIGNIN_DIR,
    }


def _words(argv):
    return list(argv)[list(argv).index('python3') + 5:]


def _mac_script(tmp):
    """A local stand-in CLI: records its version and run calls, emits events."""
    marker = tmp / 'mac-cli-calls'
    event_lines = [json.dumps(event) for event in (
        {'type': 'step_start', 'sessionID': SESSION},
        {'type': 'text', 'sessionID': SESSION, 'part': {'text': 'mac result'}},
        {'type': 'step_finish', 'sessionID': SESSION,
         'part': {'tokens': {'input': 3, 'output': 4}}},
    )]
    script = tmp / 'fake-opencode'
    script.write_text('\n'.join((
        f'#!{sys.executable}',
        'import sys',
        f'MARKER = {str(marker)!r}',
        'if "--version" in sys.argv:',
        '    with open(MARKER, "a", encoding="utf-8") as handle:',
        '        handle.write("version\\n")',
        '    print("opencode v0.0.1")',
        '    raise SystemExit(0)',
        'sys.stdin.buffer.read()',
        'with open(MARKER, "a", encoding="utf-8") as handle:',
        '    handle.write("run\\n")',
        f'for line in {event_lines!r}:',
        '    sys.stdout.write(line + "\\n")',
        'sys.stdout.flush()',
        'raise SystemExit(0)',
    )) + '\n', encoding='utf-8')
    script.chmod(0o755)
    return script, marker


class _Store:
    def __init__(self):
        self.record = {'task_id': 'a' * 32, 'run_id': 'b' * 32}

    def get(self, task_id):
        return dict(self.record)


class _Recorder:
    def __init__(self):
        self.calls = []
        self.runs = []

    def __call__(self, *args):
        self.calls.append(args)
        raise AssertionError('no host call is allowed here')


class _Unreachable:
    """Every host directory call fails like an unreachable host."""

    def __init__(self, kind, root=None):
        self.kind = kind
        self.root = root
        self.ops = []

    def __call__(self, argv, script, timeout):
        self.ops.append(_words(argv)[0])
        if self.root is not None:
            (self.root / 'source.py').write_text('VALUE = 2\n')
        if self.kind == 'timeout':
            raise subprocess.TimeoutExpired(argv, timeout)
        raise OSError('host unreachable')


class _Dirs:
    """Scripted host directory steps (prepare, collect, remove)."""

    def __init__(self, prepare_reply=None):
        self.prepare_reply = prepare_reply
        self.ops = []

    def __call__(self, argv, script, timeout):
        words = _words(argv)
        op = words[0]
        self.ops.append(op)
        if op == 'prepare':
            if self.prepare_reply is not None:
                reply = self.prepare_reply
            else:
                reply = {'ok': True, 'directory': words[3], 'commit': words[5]}
        elif op == 'collect':
            reply = {'ok': True, 'entries': []}
        elif op == 'remove':
            reply = {'ok': True, 'state': 'REMOVED'}
        else:
            raise AssertionError('unexpected host directory step')
        return subprocess.CompletedProcess(
            argv, 0, json.dumps(reply).encode('utf-8'), b'')


class _Process:
    """Scripted remote CLI run: ok, failed, timed out before start, uncertain."""

    def __init__(self, mode='ok'):
        self.mode = mode
        self.runs = []
        self.host_checks = 0

    def __call__(self, argv, script, timeout):
        argv = list(argv)
        if argv[-1] != '-':
            # A host hold or cancel-claim check; it never clears a hold here.
            self.host_checks += 1
            return subprocess.CompletedProcess(argv, 255, b'', b'')
        self.runs.append(_payload(script))
        if self.mode == 'timeout_before_start':
            return subprocess.CompletedProcess(
                argv, 0, STARTED + b'B boot-1\nN\nT 1\n', b'')
        if self.mode == 'uncertain':
            return subprocess.CompletedProcess(
                argv, 0, STARTED + b'B boot-1\nT 0\n', b'')
        out = _events()
        code = 7 if self.mode == 'failed' else 0
        frames = (STARTED + b'B boot-1\nS\n' + b'O %d\n' % len(out) + out +
                  b'E 0\n' + b'X %d\n' % code)
        return subprocess.CompletedProcess(argv, 0, frames, b'')


class _Case(unittest.TestCase):
    def setUp(self):
        handle = tempfile.TemporaryDirectory()
        self.addCleanup(handle.cleanup)
        self.tmp = Path(handle.name).resolve()
        (self.tmp / 'tmp').mkdir()
        self.root = self.tmp / 'd6'
        self.root.mkdir()
        (self.root / 'source.py').write_text('VALUE = 1\n')
        self.executable, self.marker = _mac_script(self.tmp)
        self.entry = _host_entry()
        self.auth_calls = []
        self.prelaunch_calls = 0

    def _authorize(self, *args):
        self.auth_calls.append(args)
        return mock.Mock()

    def _prelaunch(self):
        self.prelaunch_calls += 1
        return True

    def _run(self, *, dir_transport, process_transport, **overrides):
        kwargs = {
            'root': self.root,
            'read_paths': ['source.py'],
            'write_paths': ['source.py'],
            'prompt': 'bounded task prompt',
            'prelaunch_validate': self._prelaunch,
            'dispatch_store': _Store(),
            'dispatch_task_id': 'a' * 32,
            'timeout_seconds': 5,
            'executable': self.executable,
            'host_entry': self.entry,
            'head_sha': HEAD,
            'ref': REF,
            'dir_transport': dir_transport,
            'process_transport': process_transport,
        }
        kwargs.update(overrides)
        with mock.patch.object(tempfile, 'tempdir', str(self.tmp / 'tmp')), \
                mock.patch.object(worker_dispatch, 'authorize_dispatch',
                                  side_effect=self._authorize):
            return run(**kwargs)

    def _marks(self):
        if not self.marker.exists():
            return []
        return self.marker.read_text(encoding='utf-8').splitlines()


class FallbackTests(_Case):
    """Acceptance 1 and 5: an unreachable host is remade on the Mac."""

    def _assert_mac_result(self, result, dir_t, proc_t):
        self.assertEqual(result.exit_code, 0)
        self.assertEqual(result.session_id, SESSION)
        self.assertEqual(result.text, 'mac result')
        self.assertEqual(result.usage, {
            'prompt_tokens': 3, 'completion_tokens': 4, 'total_tokens': 7})
        self.assertEqual(result.executed_on, 'MAC')
        self.assertEqual(result.fallback_reason, 'HOST_UNREACHABLE')
        self.assertEqual(dir_t.ops, ['prepare', 'remove'])
        self.assertEqual(proc_t.runs, [])
        self.assertEqual(self._marks(), ['version', 'run'])

    def test_a_connection_failure_before_start_runs_on_the_mac(self):
        dir_t = _Unreachable('connection')
        proc_t = _Recorder()
        result = self._run(dir_transport=dir_t, process_transport=proc_t)
        self._assert_mac_result(result, dir_t, proc_t)
        self.assertEqual(proc_t.calls, [])

    def test_a_process_connection_failure_proved_not_started_runs_on_the_mac(self):
        remote = {
            'ok': False,
            'code': 'REMOTE_CONNECTION_FAILED',
            'removal': None,
            'removal_confirmed': True,
            'process_cleanup_confirmed': True,
            'launch_state': 'NOT_LAUNCHED',
        }
        dir_t = _Recorder()
        proc_t = _Recorder()
        with mock.patch.object(rdr, 'run_remote_developer', return_value=remote):
            result = self._run(dir_transport=dir_t, process_transport=proc_t)
        self.assertEqual(result.executed_on, 'MAC')
        self.assertEqual(result.fallback_reason, 'HOST_UNREACHABLE')
        self.assertEqual(dir_t.calls, [])
        self.assertEqual(proc_t.calls, [])
        self.assertEqual(self._marks(), ['version', 'run'])

    def test_a_timeout_before_start_runs_on_the_mac(self):
        dir_t = _Dirs()
        proc_t = _Process('timeout_before_start')
        result = self._run(dir_transport=dir_t, process_transport=proc_t)
        self.assertEqual(result.exit_code, 0)
        self.assertEqual(result.executed_on, 'MAC')
        self.assertEqual(result.fallback_reason, 'HOST_UNREACHABLE')
        self.assertEqual(dir_t.ops, ['prepare', 'remove'])
        self.assertEqual(len(proc_t.runs), 1)
        self.assertEqual(self._marks(), ['version', 'run'])


class NoFallbackTests(_Case):
    """Acceptance 2: a started or uncertain host run is never remade."""

    def assert_remote_error(self, process_transport, code, launch_state):
        with self.assertRaises(DirectOpenCodeError) as caught:
            self._run(dir_transport=_Dirs(), process_transport=process_transport)
        error = caught.exception
        self.assertEqual(error.direct_opencode_code, code)
        self.assertTrue(error.attempted)
        self.assertEqual(error.launch_state, launch_state)
        self.assertIsNone(error.fallback_reason)
        self.assertEqual(self._marks(), [])

    def test_a_launched_failure_is_never_remade(self):
        self.assert_remote_error(_Process('failed'), 'OPENCODE_PROVIDER_FAILED',
                                 'LAUNCHED')

    def test_an_uncertain_start_is_never_remade(self):
        self.assert_remote_error(_Process('uncertain'),
                                 rdr.REMOTE_PROCESS_CLEANUP_UNCONFIRMED,
                                 'UNCERTAIN')


class HostRefusalTests(_Case):
    """Acceptance 3: a reached host's refusal is never remade on the Mac."""

    def assert_refused(self, code, *, dir_transport=None, process_transport=None,
                       **overrides):
        with self.assertRaises(DirectOpenCodeError) as caught:
            self._run(dir_transport=dir_transport or _Recorder(),
                      process_transport=process_transport or _Recorder(),
                      **overrides)
        error = caught.exception
        self.assertEqual(error.direct_opencode_code, code)
        self.assertIsNone(error.fallback_reason)
        self.assertEqual(self._marks(), [])

    def test_an_invalid_entry_is_never_remade(self):
        self.assert_refused('REMOTE_HOST_ENTRY_INVALID',
                            host_entry={**self.entry, 'user': 'root'})

    def test_a_busy_host_is_never_remade(self):
        key = self.entry['host'].casefold()
        with mock.patch.object(tempfile, 'tempdir', str(self.tmp / 'tmp')):
            fd = rdr._acquire_host_lock(key)
            self.assertIsNotNone(fd)
            try:
                self.assert_refused('REMOTE_HOST_BUSY')
            finally:
                rdr._release_host_lock(key, fd)

    def test_a_held_host_is_never_remade(self):
        key = self.entry['host'].casefold()
        with mock.patch.object(tempfile, 'tempdir', str(self.tmp / 'tmp')):
            rdr._persist_host_hold(key, {
                'host': key, 'user': self.entry['user'],
                'remote_dir': '/srv/repo/llmtool-run-dir.' + 'a' * 32 + '/files',
                'base': '/tmp',
                'launch_record_path': '/tmp/llmtool-run-launch.' + 'a' * 32,
            })
            try:
                self.assert_refused('REMOTE_HOST_HELD',
                                    process_transport=_Process())
            finally:
                rdr._clear_host_hold(key)

    def test_a_failed_preparation_is_never_remade(self):
        self.assert_refused(
            'COMMIT_UNAVAILABLE',
            dir_transport=_Dirs(prepare_reply={
                'ok': False, 'code': 'COMMIT_UNAVAILABLE'}))


class FallbackCheckTests(_Case):
    """Acceptance 4: the Mac run passes the checks, authorized/started once."""

    def test_the_mac_run_rechecks_and_is_authorized_and_started_once(self):
        dir_t = _Dirs()
        proc_t = _Process('timeout_before_start')
        result = self._run(dir_transport=dir_t, process_transport=proc_t)

        self.assertEqual(result.exit_code, 0)
        self.assertEqual(result.executed_on, 'MAC')
        self.assertEqual(len(self.auth_calls), 1)
        self.assertGreaterEqual(self.prelaunch_calls, 1)
        # One version check and exactly one Mac process start.
        self.assertEqual(self._marks(), ['version', 'run'])
        # The Mac run used the Task's own settings, as a first Mac run would.
        self.assertEqual(
            base64.b64decode(proc_t.runs[0]['opencode_settings_b64']),
            _encoded_settings())

    def test_the_mac_run_rescreens_the_sources(self):
        dir_t = _Unreachable('connection', root=self.root)
        with self.assertRaises(DirectOpenCodeError) as caught:
            self._run(dir_transport=dir_t, process_transport=_Recorder())
        self.assertEqual(caught.exception.direct_opencode_code,
                         'OPENCODE_SOURCE_CHANGED')
        self.assertEqual(len(self.auth_calls), 1)
        self.assertEqual(self._marks(), ['version'])


if __name__ == '__main__':
    unittest.main()
