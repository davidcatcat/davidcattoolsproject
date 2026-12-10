"""#3987: the OpenCode Developer module can run the same Task on a host.

Every host call goes through injected transports; no SSH, network or host
access happens. Every file lives under one temporary directory. Fixed,
non-secret values only.
"""

from __future__ import annotations

import base64
import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from llmtool import remote_developer_run as rdr
from llmtool import remote_run_process
from llmtool import worker_dispatch
from llmtool.opencode_direct_developer import (
    AGENT,
    MODEL,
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
        {'type': 'text', 'sessionID': SESSION, 'part': {'text': 'remote result'}},
        {'type': 'step_finish', 'sessionID': SESSION,
         'part': {'tokens': {'input': 5, 'output': 8}}},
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


class _Store:
    def __init__(self):
        self.record = {'task_id': 'a' * 32, 'run_id': 'b' * 32}

    def get(self, task_id):
        return dict(self.record)


class _Recorder:
    def __init__(self):
        self.calls = []

    def __call__(self, *args):
        self.calls.append(args)
        raise AssertionError('no host call is allowed here')


class _DirTransport:
    """Scripted host directory steps (prepare, collect, remove)."""

    def __init__(self):
        self.ops = []
        self.directory = None

    def __call__(self, argv, script, timeout):
        words = list(argv)[list(argv).index('python3') + 5:]
        op = words[0]
        self.ops.append(op)
        if op == 'prepare':
            self.directory = words[3]
            reply = {'ok': True, 'directory': words[3], 'commit': words[5]}
        elif op == 'collect':
            reply = {'ok': True, 'entries': []}
        elif op == 'remove':
            reply = {'ok': True, 'state': 'REMOVED'}
        else:
            raise AssertionError('unexpected host directory step')
        return subprocess.CompletedProcess(
            argv, 0, json.dumps(reply).encode('utf-8'), b'')


class _ProcessTransport:
    """Scripted remote CLI run: ok, failed, refused before start, or uncertain."""

    def __init__(self, mode='ok'):
        self.mode = mode
        self.runs = []
        self.host_checks = 0

    def __call__(self, argv, script, timeout):
        argv = list(argv)
        if argv[-1] != '-':
            # A host hold or cancel-claim check; none is expected in a fresh
            # temporary lock directory.
            self.host_checks += 1
            return subprocess.CompletedProcess(argv, 255, b'', b'')
        payload = _payload(script)
        self.runs.append(payload)
        if self.mode == 'not_started':
            return subprocess.CompletedProcess(
                argv, 0, STARTED + b'B boot-1\nR SANDBOX_UNAVAILABLE\n', b'')
        if self.mode == 'uncertain':
            return subprocess.CompletedProcess(
                argv, 0, STARTED + b'B boot-1\nT 0\n', b'')
        out = _events()
        code = 7 if self.mode == 'failed' else 0
        frames = (STARTED + b'B boot-1\nS\n' + b'O %d\n' % len(out) + out +
                  b'E 0\n' + b'X %d\n' % code)
        return subprocess.CompletedProcess(argv, 0, frames, b'')


class _RemoteCase(unittest.TestCase):
    def setUp(self):
        handle = tempfile.TemporaryDirectory()
        self.addCleanup(handle.cleanup)
        self.tmp = Path(handle.name).resolve()
        (self.tmp / 'tmp').mkdir()
        self.root = self.tmp / 'd6'
        self.root.mkdir()
        (self.root / 'source.py').write_text('VALUE = 1\n')
        self.entry = _host_entry()

    def _run(self, *, dir_transport=None, process_transport=None,
             dispatch_side_effect=None, **overrides):
        dir_t = dir_transport if dir_transport is not None else _DirTransport()
        proc_t = process_transport if process_transport is not None else _ProcessTransport()
        kwargs = {
            'root': self.root,
            'read_paths': ['source.py'],
            'write_paths': ['source.py'],
            'prompt': 'bounded task prompt',
            'prelaunch_validate': lambda: True,
            'dispatch_store': _Store(),
            'dispatch_task_id': 'a' * 32,
            'timeout_seconds': 5,
            'host_entry': self.entry,
            'head_sha': HEAD,
            'ref': REF,
            'dir_transport': dir_t,
            'process_transport': proc_t,
        }
        kwargs.update(overrides)
        with mock.patch.object(tempfile, 'tempdir', str(self.tmp / 'tmp')), \
                mock.patch('llmtool.opencode_direct_developer.worker_dispatch.'
                           'authorize_dispatch',
                           side_effect=dispatch_side_effect):
            return run(**kwargs), dir_t, proc_t


class RemoteSuccessTests(_RemoteCase):
    """Acceptance 1: the same Task settings and prompt, with its result."""

    def test_a_host_entry_runs_the_task_and_returns_its_result(self):
        result, dir_t, proc_t = self._run()

        self.assertEqual(result.exit_code, 0)
        self.assertEqual(result.session_id, SESSION)
        self.assertEqual(result.text, 'remote result')
        self.assertEqual(result.usage, {
            'prompt_tokens': 5, 'completion_tokens': 8, 'total_tokens': 13})
        self.assertEqual(result.usage_source, 'CLI_REPORTED')
        self.assertEqual(result.launch_state, 'LAUNCHED')
        self.assertEqual(dir_t.ops, ['prepare', 'collect', 'remove'])
        self.assertEqual(proc_t.host_checks, 0)
        self.assertEqual(len(proc_t.runs), 1)

        payload = proc_t.runs[0]
        self.assertEqual(payload['executable'], REMOTE_EXECUTABLE)
        self.assertEqual(payload['opencode_data_dir'], REMOTE_SIGNIN_DIR)
        self.assertNotIn('config_dir', payload)
        self.assertEqual(payload['args'], [
            'run', '--standalone', '--model', MODEL, '--agent', AGENT,
            '--format', 'json', '--title', 'llmtool-task-developer'])
        # The host gets exactly the settings and prompt a Mac run would get.
        self.assertEqual(
            base64.b64decode(payload['opencode_settings_b64']),
            _encoded_settings())
        self.assertEqual(
            base64.b64decode(payload['stdin_b64']), b'bounded task prompt')
        # A host entry lists Claude accounts; an OpenCode run names none.
        self.assertEqual(set(self.entry['config_dirs']), {'acct-alpha'})


class RemoteOutcomeTests(_RemoteCase):
    """Acceptance 2: the remote run's own code, and never a false not-started."""

    def test_a_run_that_could_not_start_keeps_its_code_and_is_not_attempted(self):
        with self.assertRaises(DirectOpenCodeError) as caught:
            self._run(process_transport=_ProcessTransport('not_started'))
        error = caught.exception
        self.assertEqual(error.direct_opencode_code,
                         remote_run_process.REMOTE_SANDBOX_UNAVAILABLE)
        self.assertFalse(error.attempted)
        self.assertEqual(error.launch_state, 'NOT_LAUNCHED')

    def test_a_launched_failure_keeps_the_remote_code_as_attempted(self):
        with self.assertRaises(DirectOpenCodeError) as caught:
            self._run(process_transport=_ProcessTransport('failed'))
        error = caught.exception
        self.assertEqual(error.direct_opencode_code, 'OPENCODE_PROVIDER_FAILED')
        self.assertTrue(error.attempted)
        self.assertEqual(error.launch_state, 'LAUNCHED')

    def test_an_uncertain_end_is_never_reported_as_not_started(self):
        with self.assertRaises(DirectOpenCodeError) as caught:
            self._run(process_transport=_ProcessTransport('uncertain'))
        error = caught.exception
        self.assertEqual(error.direct_opencode_code,
                         rdr.REMOTE_PROCESS_CLEANUP_UNCONFIRMED)
        self.assertTrue(error.attempted)
        self.assertEqual(error.launch_state, 'UNCERTAIN')


class RemoteRefusalTests(_RemoteCase):
    """Acceptance 3: Mac pre-start refusals also refuse before any connection."""

    def _assert_refused(self, code, *, patch_dispatch=None, **overrides):
        dir_t = _Recorder()
        proc_t = _Recorder()
        with self.assertRaises(DirectOpenCodeError) as caught:
            self._run(dir_transport=dir_t, process_transport=proc_t,
                      dispatch_side_effect=patch_dispatch, **overrides)
        self.assertEqual(caught.exception.direct_opencode_code, code)
        self.assertEqual(dir_t.calls, [])
        self.assertEqual(proc_t.calls, [])

    def test_a_mac_pre_start_refusal_also_refuses_the_host_run(self):
        self._assert_refused('OPENCODE_MODEL_INVALID', model='not a model')
        self._assert_refused('OPENCODE_SCOPE_INVALID', write_paths=['other.py'])
        self._assert_refused('OPENCODE_PROMPT_INVALID', prompt='')
        self._assert_refused('OPENCODE_D6_BINDING_CHANGED',
                             prelaunch_validate=lambda: False)

        def refuser():
            raise RuntimeError('spawn not authorized')
        self._assert_refused('OPENCODE_SPAWN_AUTHORIZATION_REFUSED',
                             spawn_authorization=refuser)

    def test_a_denied_dispatch_reaches_no_host(self):
        self._assert_refused(
            'OWNER_PAUSED',
            patch_dispatch=worker_dispatch.WorkerDispatchDenied('OWNER_PAUSED'))

    def test_an_invalid_source_refuses_before_any_connection(self):
        source = self.root / 'source.py'
        source.write_bytes(b'VALUE = \xff\n')
        try:
            self._assert_refused('OPENCODE_SOURCE_INVALID')
        finally:
            source.write_text('VALUE = 1\n')


if __name__ == '__main__':
    unittest.main()
