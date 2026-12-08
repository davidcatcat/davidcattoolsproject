"""#3718 R-4: the Claude route behind the explicit remote setting, its doctor line.

No real SSH, network or host access: every run-directory and process call goes
through an injected transport, local process creation is made to fail, and
every file written lives in a temporary directory (the host lock directory
included).
"""

from __future__ import annotations

import ast
import base64
import contextlib
import copy
import hashlib
import importlib
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest import mock

from llmtool import config as llmtool_config
from llmtool import doctor
from llmtool import remote_developer_run as rdr
from llmtool import remote_route_setting as rrs
from llmtool import task_submission_cli
from llmtool.developer_routes import ClaudeRoute, RouteError, run_route
from llmtool.developer_routes import base as route_base
from llmtool.developer_routes import claude as claude_module

HEAD_SHA = 'a' * 40
POLICY_SHA = 'b' * 64
SESSION_ID = '12345678-1234-4123-8123-1234567890ab'
MODEL_ID = 'claude-sonnet-4-20250514'
PROMPT = 'Update target.py as the Task asks.'
# A host name no other test module uses: the one-run-per-host admission set in
# remote_developer_run is process-global, so a shared name could couple modules.
HOST = 'r4-claude-route-host.example'
HOST_EXE = '/opt/claude/bin/claude'
LOCAL_PREFIX = ('/usr/bin/sandbox-exec', '-p', 'policy')
NEW_CONTENT = b'value = 2\n'


def _live_module(name):
    """The module a lazy ``from .. import <name>`` in llmtool code resolves to now.

    The Claude route and the doctor import the remote modules lazily. Another
    test module may have dropped and re-imported llmtool modules after this one
    was imported, so patches and state go to the module the production code
    will actually use, found the same way the import statement finds it.
    """
    package = importlib.import_module('llmtool')
    module = getattr(package, name, None)
    if module is None:
        module = importlib.import_module('llmtool.' + name)
    return module


def _clear_setting_caches():
    # The setting module reads its file on every call; only the shared
    # config cache is cleared so no other module's state leaks in.
    llmtool_config._YAML_CACHE.clear()


def _host_entry(**overrides):
    entry = {
        'host': HOST,
        'user': 'runner',
        'repo_path': '/srv/repo',
        'executable': HOST_EXE,
        'config_dirs': {'acct-alpha': '/srv/claude/alpha'},
    }
    entry.update(overrides)
    return entry


def _remote_setting(**overrides):
    value = {'runs_on': 'aws-ec2', 'account': 'acct-alpha', 'host': _host_entry()}
    value.update(overrides)
    return value


class _Boundary:
    def __init__(self):
        self.verify_runners = []

    def prepare(self, root, paths, state_dirs=()):
        return LOCAL_PREFIX, POLICY_SHA

    def verify(self, root, paths, state_dirs=(), *, runner):
        self.verify_runners.append(runner)
        return {'verified': True, 'policy_sha256': POLICY_SHA}


def _git_snapshot(_root=None):
    return SimpleNamespace(branch='task-branch', head=HEAD_SHA, clean=True)


def _dir_snapshot(root):
    files = {}
    for path in sorted(Path(root).rglob('*')):
        if path.is_file():
            files[path.relative_to(root).as_posix()] = hashlib.sha256(path.read_bytes()).hexdigest()
    return {'files': files}


def _result_event():
    return json.dumps({
        'type': 'result', 'subtype': 'success', 'is_error': False,
        'session_id': SESSION_ID, 'num_turns': 2, 'duration_ms': 150,
        'result': 'Edited target.py.',
        'usage': {'input_tokens': 100, 'output_tokens': 25},
        'modelUsage': {MODEL_ID: {'outputTokens': 25}},
    })


def _tool_event(name, key, value):
    return json.dumps({'type': 'assistant', 'message': {'role': 'assistant', 'content': [
        {'type': 'tool_use', 'id': 'toolu_01', 'name': name, 'input': {key: value}}]}})


def _decode_runner_payload(script):
    marker = "base64.b64decode('"
    start = script.index(marker) + len(marker)
    end = script.index("'", start)
    return json.loads(base64.b64decode(script[start:end]).decode('utf-8'))


def _dir_words(argv):
    return argv[argv.index('python3') + 5:]


class _DirTransport:
    """Scripted run-directory host: prepare, collect and remove answers."""

    def __init__(self, entries=None):
        self.entries = entries if entries is not None else [{
            'path': 'target.py', 'status': 'changed', 'kind': 'file',
            'size': len(NEW_CONTENT), 'executable': False,
            'content_b64': base64.b64encode(NEW_CONTENT).decode('ascii')}]
        self.directory = None
        self.ops = []

    def __call__(self, argv, script, timeout):
        words = _dir_words(argv)
        self.ops.append(words[0])
        if words[0] == 'prepare':
            self.directory = words[3]
            answer = {'ok': True, 'directory': words[3], 'commit': HEAD_SHA}
        elif words[0] == 'collect':
            answer = {'ok': True, 'entries': self.entries}
        elif words[0] == 'remove':
            answer = {'ok': True, 'state': 'REMOVED'}
        else:
            raise AssertionError('unexpected run-directory operation')
        return subprocess.CompletedProcess(argv, 0, json.dumps(answer).encode('utf-8'), b'')


class _ProcessTransport:
    """Scripted remote runner answer: the framed stream-json of one CLI run."""

    def __init__(self):
        self.calls = []

    def __call__(self, argv, script, timeout):
        self.calls.append((tuple(argv), script, timeout))
        payload = _decode_runner_payload(script)
        remote_dir = payload['dir']
        stream = ('\n'.join((
            _tool_event('Read', 'file_path', remote_dir + '/target.py'),
            _tool_event('Read', 'file_path', '/srv/other/notes.txt'),
            _tool_event('Glob', 'path', 'docs'),
            _result_event(),
        )) + '\n').encode('utf-8')
        frames = (b'LLMTOOL_RUN_V1:STARTED\nB boot-one\n' +
                  b'O %d\n' % len(stream) + stream + b'E 0\n' + b'X 0\n')
        return subprocess.CompletedProcess(argv, 0, frames, b'')


def _no_transport(*_args, **_kwargs):
    raise AssertionError('no transport call expected')


def _ssh_not_started(argv, script, timeout):
    """The local ssh process cannot be started: nothing ever reaches the host."""
    raise FileNotFoundError('ssh')


def _removal_answer(argv, confirmed):
    answer = ({'ok': True, 'state': 'ALREADY_GONE'} if confirmed
              else {'ok': False, 'code': 'REMOVE_FAILED'})
    return subprocess.CompletedProcess(argv, 0, json.dumps(answer).encode('utf-8'), b'')


def _uncertain_prepare(kind, removal):
    """A run-directory transport whose first prepare call ends uncertainly.

    ``kind`` is how the prepare call ends: ``exit_255`` (SSH's own exit with
    no answer: the connection may have dropped after the host ran it),
    ``timeout`` or ``os_error`` (any OS error other than a failed start).
    ``removal`` is ``confirmed``, ``failed`` (the host answers that it could
    not remove) or the same as the prepare call (``same``).
    """
    def prepare_end(argv, timeout):
        if kind == 'exit_255':
            return subprocess.CompletedProcess(argv, 255, b'', b'')
        if kind == 'timeout':
            raise subprocess.TimeoutExpired(argv, timeout)
        raise OSError('connection reset')

    def transport(argv, script, timeout):
        operation = _dir_words(argv)[0]
        transport.ops.append(operation)
        if operation == 'prepare' or removal == 'same':
            return prepare_end(argv, timeout)
        return _removal_answer(argv, removal == 'confirmed')

    transport.ops = []
    transport.__name__ = kind + '_then_removal_' + removal
    return transport


class _RouteFixture(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        base = Path(temp.name).resolve()
        self.home = base / 'home'
        (self.home / '.config/llmtool').mkdir(parents=True)
        self.root = base / 'd6'
        self.root.mkdir()
        (self.root / 'target.py').write_bytes(b'value = 1\n')
        self.locks = base / 'locks'
        self.local_exe = str(base / 'mac-bin' / 'claude')
        self.gate_calls = []
        # The remote run module the route's lazy import will use.
        self.rdr = _live_module('remote_developer_run')
        # A minimal process environment, so the executor's own variables never
        # reach build_env or the setting lookup.
        env = {'PATH': os.environ.get('PATH', os.defpath), 'HOME': str(self.home)}
        if 'TMPDIR' in os.environ:
            env['TMPDIR'] = os.environ['TMPDIR']
        for patcher in (
                mock.patch.dict(os.environ, env, clear=True),
                mock.patch('llmtool.config.Path.home', return_value=self.home),
                mock.patch.object(self.rdr, '_lock_dir', return_value=self.locks),
                mock.patch.object(route_base.task_completion, 'collect_git_snapshot',
                                  side_effect=_git_snapshot),
                mock.patch.object(route_base, '_git_status_paths', return_value=()),
                mock.patch.object(subprocess, 'Popen',
                                  side_effect=AssertionError('no local process expected'))):
            patcher.start()
            self.addCleanup(patcher.stop)

    def write_setting(self, value):
        text = value if isinstance(value, str) else json.dumps(value)
        _clear_setting_caches()
        (self.home / '.config/llmtool' / rrs.SETTING_FILE_NAME).write_text(text, encoding='utf-8')

    def route(self, dir_transport=None, process_transport=None):
        route = ClaudeRoute({'executable': self.local_exe})
        route.remote_dir_transport = dir_transport
        route.remote_process_transport = process_transport
        return route

    def request(self):
        return {'root': str(self.root), 'model': MODEL_ID, 'effort': 'medium',
                'expected_branch': 'task-branch', 'expected_head': HEAD_SHA,
                'read_paths': ['target.py'], 'write_paths': ['target.py'],
                'executable': self.local_exe, 'prompt': PROMPT, 'timeout': 30}

    def gate(self):
        self.gate_calls.append(True)
        return True

    # Not named ``run``: unittest calls TestCase.run to execute each test, so a
    # helper under that name would replace it and abort the test process.
    def run_claude(self, route, boundary=None, **kwargs):
        return run_route(route, self.request(), gate=self.gate,
                         boundary=boundary or _Boundary(), snapshot=_dir_snapshot, **kwargs)

    def expected_args(self):
        return ClaudeRoute({'executable': self.local_exe}).build_argv(
            self.local_exe, {'model': MODEL_ID, 'effort': 'medium', 'prompt': PROMPT})


class SettingTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name).resolve()
        (self.home / '.config/llmtool').mkdir(parents=True)
        self.path = self.home / '.config/llmtool' / rrs.SETTING_FILE_NAME
        llmtool_config._YAML_CACHE.clear()

    def test_absent_setting_means_the_mac(self):
        self.assertEqual(rrs.setting_path(self.home), self.path)
        self.assertIsNone(rrs.load_claude_route_setting(self.home))

    def test_explicit_mac_means_the_mac(self):
        self.path.write_text('runs_on: mac\n', encoding='utf-8')
        self.assertIsNone(rrs.load_claude_route_setting(self.home))

    def test_remote_selection_names_one_host_entry_and_account(self):
        self.path.write_text(json.dumps(_remote_setting()), encoding='utf-8')
        setting = rrs.load_claude_route_setting(self.home)
        self.assertEqual(setting.runs_on, 'aws-ec2')
        self.assertEqual(setting.account, 'acct-alpha')
        self.assertEqual(dict(setting.host_entry), _host_entry())

    def test_malformed_settings_refuse_with_one_fixed_code(self):
        cases = (
            '',
            'runs_on: aws-ec2\n',
            'runs_on: [unclosed\n',
            '- runs_on\n- aws-ec2\n',
            'runs_on: mac\naccount: acct-alpha\n',
            json.dumps(_remote_setting(runs_on='ec2')),
            json.dumps(_remote_setting(extra='x')),
            json.dumps(_remote_setting(account='acct-missing')),
            json.dumps(_remote_setting(account='')),
            json.dumps(_remote_setting(host=_host_entry(user='root'))),
            json.dumps(_remote_setting(host=_host_entry(port=2222))),
            json.dumps(_remote_setting(host=_host_entry(repo_path='relative/repo'))),
            json.dumps(_remote_setting(host='not-a-mapping')),
        )
        for text in cases:
            with self.subTest(text=text):
                llmtool_config._YAML_CACHE.clear()
                self.path.write_text(text, encoding='utf-8')
                with self.assertRaises(rrs.RemoteRouteSettingError) as caught:
                    rrs.load_claude_route_setting(self.home)
                self.assertEqual(caught.exception.code, 'REMOTE_ROUTE_SETTING_INVALID')
                self.assertEqual(str(caught.exception), 'REMOTE_ROUTE_SETTING_INVALID')

    def test_broken_symlink_setting_refuses(self):
        os.symlink(self.home / 'missing.yaml', self.path)
        with self.assertRaises(rrs.RemoteRouteSettingError):
            rrs.load_claude_route_setting(self.home)

    def load_in_bounded_thread(self, fifo):
        """Load the setting in a thread bounded to a few seconds; return the outcome.

        If the load blocks on the FIFO, a writer is opened without blocking so
        the stuck reader returns and nothing outlives the test.
        """
        outcome = {}

        def target():
            try:
                outcome['value'] = rrs.load_claude_route_setting(self.home)
            except BaseException as exc:  # recorded, checked by the caller
                outcome['error'] = exc

        thread = threading.Thread(target=target, daemon=True)
        thread.start()
        thread.join(5)
        blocked = thread.is_alive()
        if blocked:
            with contextlib.suppress(OSError):
                os.close(os.open(fifo, os.O_WRONLY | os.O_NONBLOCK))
            thread.join(5)
        return blocked, outcome

    @unittest.skipUnless(hasattr(os, 'mkfifo'), 'requires POSIX FIFO')
    def test_fifo_setting_refuses_promptly_with_the_fixed_code(self):
        os.mkfifo(self.path, 0o600)
        blocked, outcome = self.load_in_bounded_thread(self.path)
        self.assertFalse(blocked, 'loading a FIFO setting blocked')
        self.assertIsInstance(outcome.get('error'), rrs.RemoteRouteSettingError)
        self.assertEqual(outcome['error'].code, 'REMOTE_ROUTE_SETTING_INVALID')
        self.assertFalse(outcome['error'].remote_selected)

    @unittest.skipUnless(hasattr(os, 'mkfifo'), 'requires POSIX FIFO')
    def test_symlink_to_fifo_setting_refuses_promptly_with_the_fixed_code(self):
        fifo = self.home / 'pipe'
        os.mkfifo(fifo, 0o600)
        os.symlink(fifo, self.path)
        blocked, outcome = self.load_in_bounded_thread(fifo)
        self.assertFalse(blocked, 'loading a symlink-to-FIFO setting blocked')
        self.assertIsInstance(outcome.get('error'), rrs.RemoteRouteSettingError)
        self.assertEqual(outcome['error'].code, 'REMOTE_ROUTE_SETTING_INVALID')

    def test_directory_setting_refuses(self):
        self.path.mkdir()
        with self.assertRaises(rrs.RemoteRouteSettingError) as caught:
            rrs.load_claude_route_setting(self.home)
        self.assertFalse(caught.exception.remote_selected)

    def test_oversized_setting_refuses(self):
        self.path.write_bytes(b'#' * (64 * 1024 + 1))
        with self.assertRaises(rrs.RemoteRouteSettingError):
            rrs.load_claude_route_setting(self.home)

    def test_refusal_marks_remote_selection_only_from_a_parsed_remote_setting(self):
        cases = (
            ('runs_on: aws-ec2\n', True),
            (json.dumps(_remote_setting(extra='x')), True),
            (json.dumps(_remote_setting(account='acct-missing')), True),
            (json.dumps(_remote_setting(host=_host_entry(user='root'))), True),
            ('runs_on: mac\naccount: acct-alpha\n', False),
            (json.dumps(_remote_setting(runs_on='ec2')), False),
            ('runs_on: [unclosed\n', False),
            ('- runs_on\n- aws-ec2\n', False),
            ('', False),
            ('runs_on: aws-ec2\nruns_on: aws-ec2\n', False),
        )
        for text, remote in cases:
            with self.subTest(text=text):
                llmtool_config._YAML_CACHE.clear()
                self.path.write_text(text, encoding='utf-8')
                with self.assertRaises(rrs.RemoteRouteSettingError) as caught:
                    rrs.load_claude_route_setting(self.home)
                self.assertIs(caught.exception.remote_selected, remote)
                self.assertEqual(str(caught.exception), 'REMOTE_ROUTE_SETTING_INVALID')

    def test_more_host_entry_shapes_refuse(self):
        cases = (
            _remote_setting(host=_host_entry(base='relative/base')),
            _remote_setting(host=_host_entry(host='-bad.example')),
            _remote_setting(host=_host_entry(executable='/opt/../claude')),
            _remote_setting(host=_host_entry(config_dirs={})),
            _remote_setting(host=_host_entry(config_dirs={'acct-alpha': 'relative'})),
        )
        for value in cases:
            with self.subTest(value=value):
                self.path.write_text(json.dumps(value), encoding='utf-8')
                with self.assertRaises(rrs.RemoteRouteSettingError):
                    rrs.load_claude_route_setting(self.home)

    def test_yaml_aliases_and_duplicate_keys_refuse(self):
        for text in ('a: &x 1\nb: *x\n', 'runs_on: mac\nruns_on: mac\n'):
            with self.subTest(text=text):
                self.path.write_text(text, encoding='utf-8')
                with self.assertRaises(rrs.RemoteRouteSettingError):
                    rrs.load_claude_route_setting(self.home)

    def test_ssh_transport_passes_only_fixed_environment_and_drops_stderr(self):
        env = {'PATH': '/usr/bin', 'HOME': str(self.home), 'OTHER_NAME': 'x'}
        with mock.patch.dict(os.environ, env, clear=True), \
                mock.patch.object(rrs.subprocess, 'run',
                                  return_value=subprocess.CompletedProcess([], 0, b'', None)) as run:
            rrs.ssh_transport(('ssh', 'runner@' + HOST), 'print(1)', 7)
        args, kwargs = run.call_args
        self.assertEqual(args[0], ['ssh', 'runner@' + HOST])
        self.assertEqual(kwargs['input'], b'print(1)')
        self.assertEqual(kwargs['timeout'], 7)
        self.assertIs(kwargs['stderr'], subprocess.DEVNULL)
        self.assertEqual(kwargs['env'], {'PATH': '/usr/bin', 'HOME': str(self.home)})


class LocalRouteUnchangedTests(_RouteFixture):
    def test_no_setting_runs_locally_with_the_boundary_prefix(self):
        seen = []

        def local_runner(argv, cwd, env, timeout):
            seen.append(list(argv))
            return 0, (_result_event() + '\n').encode('utf-8'), b''

        route = self.route(_no_transport, _no_transport)
        boundary = _Boundary()
        result = self.run_claude(route, boundary=boundary, runner=local_runner)
        self.assertEqual(result.status, 'DONE')
        self.assertEqual(seen, [list(LOCAL_PREFIX) + self.expected_args()])
        self.assertIs(boundary.verify_runners[0], local_runner)
        self.assertIsNone(route.process_runner({'root': str(self.root)}))
        self.assertEqual(route.launch_prefix(LOCAL_PREFIX), LOCAL_PREFIX)
        self.assertEqual((self.root / 'target.py').read_bytes(), b'value = 1\n')

    def test_explicit_mac_setting_runs_locally(self):
        self.write_setting('runs_on: mac\n')
        seen = []

        def local_runner(argv, cwd, env, timeout):
            seen.append(list(argv))
            return 0, (_result_event() + '\n').encode('utf-8'), b''

        result = self.run_claude(self.route(_no_transport, _no_transport), runner=local_runner)
        self.assertEqual(result.status, 'DONE')
        self.assertEqual(seen, [list(LOCAL_PREFIX) + self.expected_args()])

    def test_default_hooks_keep_the_former_choice(self):
        class _Plain(ClaudeRoute):
            pass

        plain = _Plain({'executable': self.local_exe})
        self.assertIsNone(route_base.DeveloperRoute.process_runner(plain, {}))
        self.assertEqual(route_base.DeveloperRoute.launch_prefix(plain, LOCAL_PREFIX),
                         LOCAL_PREFIX)


class RemoteRouteRunTests(_RouteFixture):
    def setUp(self):
        super().setUp()
        self.write_setting(_remote_setting())

    def test_remote_run_uses_same_args_maps_stream_and_applies_through_checks(self):
        dir_t, proc_t = _DirTransport(), _ProcessTransport()
        boundary = _Boundary()
        result = self.run_claude(self.route(dir_t, proc_t), boundary=boundary)

        # Same CLI arguments and prompt, on the host executable, in the run directory.
        self.assertEqual(len(proc_t.calls), 1)
        ssh_argv, script, _timeout = proc_t.calls[0]
        self.assertIn('runner@' + HOST, ssh_argv)
        payload = _decode_runner_payload(script)
        self.assertEqual(payload['args'], self.expected_args()[1:])
        self.assertIn(PROMPT, payload['args'])
        self.assertEqual(payload['executable'], HOST_EXE)
        self.assertEqual(payload['dir'], dir_t.directory)
        self.assertEqual(payload['config_dir'], '/srv/claude/alpha')
        self.assertEqual(dir_t.ops, ['prepare', 'collect', 'remove'])
        # Boundary probes keep the caller's (default) runner; no local prefix or process.
        self.assertIs(boundary.verify_runners[0], route_base._default_runner)
        # The mapped stream reached the existing collector and parser.
        self.assertEqual(result.status, 'DONE')
        self.assertEqual(result.summary, 'Edited target.py.')
        self.assertEqual(result.session_id, SESSION_ID)
        self.assertEqual(result.outside_reads,
                         {'count': 2, 'targets': ('[outside-repo]', 'docs')})
        # The applied file was judged by the existing second snapshot.
        self.assertEqual(result.changed_files, ('target.py',))
        self.assertEqual(result.cleanup_status, 'CONFIRMED')
        self.assertEqual((self.root / 'target.py').read_bytes(), NEW_CONTENT)
        self.assertEqual(self.gate_calls, [True])

    def test_existing_write_scope_check_judges_the_applied_result(self):
        original = self.rdr._apply_entries_to_d6

        def apply_with_stray(d6_root, entries):
            original(d6_root, entries)
            (Path(d6_root) / 'stray.txt').write_text('extra\n', encoding='utf-8')

        with mock.patch.object(self.rdr, '_apply_entries_to_d6', side_effect=apply_with_stray):
            with self.assertRaises(RouteError) as caught:
                self.run_claude(self.route(_DirTransport(), _ProcessTransport()))
        self.assertEqual(caught.exception.code, 'CLAUDE_WRITE_SCOPE_VIOLATION')
        self.assertIn('stray.txt', caught.exception.facts['changed_files'])

    def test_remote_result_screen_refusal_keeps_its_own_code_and_no_provider_result(self):
        entries = [{'path': 'other.py', 'status': 'added', 'kind': 'file', 'size': 3,
                    'executable': False,
                    'content_b64': base64.b64encode(b'x=1').decode('ascii')}]
        route = self.route(_DirTransport(entries), _ProcessTransport())
        with self.assertRaises(RouteError) as caught:
            self.run_claude(route)
        self.assertEqual(caught.exception.code, 'REMOTE_RESULT_PATH_OUTSIDE_WRITE_PATHS')
        self.assertIs(caught.exception.facts['provider_called'], True)
        self.assertIsNone(caught.exception.provider_evidence)
        self.assertIsNone(route.cli_fields)
        self.assertFalse((self.root / 'other.py').exists())
        self.assertEqual((self.root / 'target.py').read_bytes(), b'value = 1\n')

    def test_on_child_cannot_combine_with_the_remote_runner(self):
        with self.assertRaises(RouteError) as caught:
            self.run_claude(self.route(_no_transport, _no_transport), on_child=lambda _pid: None)
        self.assertEqual(caught.exception.code, 'CLAUDE_REQUEST_INVALID')


class RemoteRefusalTests(_RouteFixture):
    def assert_refused_before_provider(self, code, *, dir_transport=None, gate_called=True):
        proc_calls = []

        def proc_t(argv, script, timeout):
            proc_calls.append(script)
            raise AssertionError('the CLI must not be launched')

        route = self.route(dir_transport or _no_transport, proc_t)
        with self.assertRaises(RouteError) as caught:
            self.run_claude(route)
        self.assertEqual(caught.exception.code, code)
        self.assertEqual(proc_calls, [])
        self.assertIsNone(caught.exception.provider_evidence)
        self.assertIsNone(caught.exception.execution_facts)
        self.assertEqual(self.gate_calls, [True] if gate_called else [])
        self.assertEqual((self.root / 'target.py').read_bytes(), b'value = 1\n')
        return caught.exception

    def test_malformed_setting_refuses_before_the_gate(self):
        for text in ('runs_on: aws-ec2\n', 'runs_on: [unclosed\n',
                     json.dumps(_remote_setting(account='acct-missing'))):
            with self.subTest(text=text):
                self.gate_calls.clear()
                self.write_setting(text)
                self.assert_refused_before_provider('REMOTE_ROUTE_SETTING_INVALID',
                                                    gate_called=False)

    def test_unavailable_host_refuses_with_its_own_code(self):
        """A first call that never started, or an uncertain first call whose
        removal the merged run confirmed, is an unavailable host."""
        self.write_setting(_remote_setting())
        transports = [_ssh_not_started]
        transports += [_uncertain_prepare(kind, 'confirmed')
                       for kind in ('exit_255', 'timeout', 'os_error')]
        for transport in transports:
            with self.subTest(transport=transport.__name__):
                self.gate_calls.clear()
                exc = self.assert_refused_before_provider('REMOTE_HOST_UNAVAILABLE',
                                                          dir_transport=transport)
                self.assertIs(exc.facts['provider_called'], False)
                self.assertEqual(exc.facts['remote_outcome'], 'DEVELOPER_UNAVAILABLE')
                self.assertEqual(claude_module.remote_refusal_outcome(exc),
                                 'DEVELOPER_UNAVAILABLE')
                if transport is not _ssh_not_started:
                    self.assertEqual(transport.ops, ['prepare', 'remove'])
                    self.assertIs(exc.facts['removal_confirmed'], True)

    def test_uncertain_first_call_with_unconfirmed_removal_keeps_the_cleanup_code(self):
        """Review v1 F1 and security v94 F1: a first prepare call that timed out,
        ended with SSH's exit 255 and no answer, or failed with any OS error
        other than a failed start may have created the run directory on the
        host; when its removal cannot be confirmed the cleanup-uncertain code
        stays and the outcome is unknown, never an unavailable host."""
        self.write_setting(_remote_setting())
        for kind in ('exit_255', 'timeout', 'os_error'):
            for removal in ('failed', 'same'):
                transport = _uncertain_prepare(kind, removal)
                with self.subTest(transport=transport.__name__):
                    self.gate_calls.clear()
                    exc = self.assert_refused_before_provider('REMOTE_REMOVAL_UNCONFIRMED',
                                                              dir_transport=transport)
                    self.assertEqual(transport.ops, ['prepare', 'remove'])
                    self.assertIs(exc.facts['provider_called'], False)
                    self.assertIs(exc.facts['removal_confirmed'], False)
                    self.assertIs(exc.facts['process_cleanup_confirmed'], True)
                    self.assertEqual(exc.facts['remote_code'], 'REMOTE_REMOVAL_UNCONFIRMED')
                    self.assertEqual(exc.facts['remote_outcome'], 'DEVELOPER_OUTCOME_UNKNOWN')
                    self.assertEqual(claude_module.remote_refusal_outcome(exc),
                                     'DEVELOPER_OUTCOME_UNKNOWN')

    def test_exit_255_probe_is_uncertain_and_only_a_failed_start_is_not_started(self):
        cases = (
            (lambda a, s, t: subprocess.CompletedProcess(a, 255, b'', b''), 'UNCERTAIN'),
            (lambda a, s, t: subprocess.CompletedProcess(a, 255, b'{}', b''), 'REACHED'),
            (lambda a, s, t: subprocess.CompletedProcess(a, 0, b'{}', b''), 'REACHED'),
            (_uncertain_prepare('timeout', 'same'), 'UNCERTAIN'),
            (_uncertain_prepare('os_error', 'same'), 'UNCERTAIN'),
            (_ssh_not_started, 'NOT_STARTED'),
        )
        argv = ['ssh', '--', 'runner@' + HOST, 'python3', '-I', '-S', '-E', '-', 'prepare']
        for transport, expected in cases:
            with self.subTest(expected=expected):
                probe = claude_module._HostReachProbe(transport)
                with contextlib.suppress(OSError, subprocess.TimeoutExpired):
                    probe(argv, 'print(1)', 5)
                self.assertEqual(probe.first, expected)

    def test_default_ssh_call_is_the_setting_modules_public_one(self):
        self.write_setting(_remote_setting())
        calls = []

        def ssh_unreachable(argv, script, timeout):
            calls.append(tuple(argv))
            raise FileNotFoundError('ssh')

        proc_calls = []

        def proc_t(argv, script, timeout):
            proc_calls.append(script)
            raise AssertionError('the CLI must not be launched')

        route = self.route(None, proc_t)
        with mock.patch.object(_live_module('remote_route_setting'), 'ssh_transport',
                               side_effect=ssh_unreachable):
            with self.assertRaises(RouteError) as caught:
                self.run_claude(route)
        self.assertEqual(caught.exception.code, 'REMOTE_HOST_UNAVAILABLE')
        self.assertGreaterEqual(len(calls), 1)
        self.assertEqual(calls[0][0], 'ssh')
        self.assertIn('runner@' + HOST, calls[0])
        self.assertEqual(proc_calls, [])
        self.assertEqual((self.root / 'target.py').read_bytes(), b'value = 1\n')

    def test_busy_host_refuses_with_its_own_code(self):
        self.write_setting(_remote_setting())
        fd = self.rdr._acquire_host_lock(HOST)
        self.assertIsNotNone(fd)
        try:
            self.assert_refused_before_provider('REMOTE_HOST_BUSY')
        finally:
            self.rdr._release_host_lock(HOST, fd)

    def test_held_host_refuses_with_its_own_code(self):
        self.write_setting(_remote_setting())
        self.rdr._persist_host_hold(HOST, {'host': HOST})
        self.assert_refused_before_provider('REMOTE_HOST_HELD')

    def test_remote_refusal_reaches_the_task_record_under_its_own_code(self):
        self.write_setting(_remote_setting())
        fd = self.rdr._acquire_host_lock(HOST)
        try:
            exc = self.assert_refused_before_provider('REMOTE_HOST_BUSY')
        finally:
            self.rdr._release_host_lock(HOST, fd)
        developer = {'execution': None, 'usage': None}
        task_submission_cli._claude_route_refusal_record(
            developer, exc, exc.code, model=MODEL_ID, result=None, owner_gate_denied=False)
        self.assertEqual(developer['error_code'], 'REMOTE_HOST_BUSY')
        self.assertIsNone(developer['execution'])
        self.assertIsNone(developer['usage'])
        self.assertIsNone(developer['artifact'])

    def test_remote_codes_keep_their_identity(self):
        self.assertEqual(claude_module._remote_route_code('CONNECTION_FAILED'),
                         'REMOTE_CONNECTION_FAILED')
        self.assertEqual(claude_module._remote_route_code('REMOTE_HOST_BUSY'), 'REMOTE_HOST_BUSY')
        self.assertEqual(claude_module._remote_route_code('not a code'), 'REMOTE_RUN_FAILED')
        self.assertEqual(claude_module._remote_route_code(None), 'REMOTE_RUN_FAILED')


class _RecordingStore:
    """Keeps a copy of each Task store update the refusal writer makes."""

    def __init__(self):
        self.updates = []

    def update(self, task_id, **changes):
        self.updates.append((task_id, copy.deepcopy(changes)))
        return changes


class _RemoveUnconfirmedDirTransport(_DirTransport):
    """The run succeeds, but the host cannot confirm the run directory's removal."""

    def __call__(self, argv, script, timeout):
        words = _dir_words(argv)
        if words[0] == 'remove':
            self.ops.append('remove')
            answer = {'ok': False, 'code': 'REMOVE_FAILED'}
            return subprocess.CompletedProcess(argv, 0, json.dumps(answer).encode('utf-8'), b'')
        return super().__call__(argv, script, timeout)


class DelegateRefusalStateTests(_RouteFixture):
    """The Claude delegate's refusal writers store the outcome a remote cause means."""

    def refused(self, route, **kwargs):
        with self.assertRaises(RouteError) as caught:
            self.run_claude(route, **kwargs)
        return caught.exception

    def record_refusal(self, exc, route):
        """Run the delegate's two refusal writers as run_task_claude_delegate does."""
        store = _RecordingStore()
        developer = {'provider_profile': 'claude', 'state': 'DEVELOPER_DISPATCHING',
                     'execution': None, 'usage': None}
        task_submission_cli._claude_route_refusal_record(
            developer, exc, exc.code, model=MODEL_ID, result=None, owner_gate_denied=False)
        task_submission_cli._persist_claude_route_refusal(
            store, 'task-r4', developer, exc, exc.code, route=route, result=None,
            owner_gate_denied=False)
        self.assertEqual(len(store.updates), 1)
        task_id, changes = store.updates[0]
        self.assertEqual(task_id, 'task-r4')
        self.assertEqual(set(changes), {'developer'})
        return changes['developer']

    def assert_no_provider_result(self, stored):
        self.assertEqual(stored['provider_type'], 'claude-cli')
        self.assertIsNone(stored['artifact'])
        self.assertIsNone(stored['artifact_sha256'])
        self.assertIsNone(stored['usage'])
        self.assertIsNone(stored['execution'])
        self.assertNotIn('blocked_reason', stored)
        self.assertNotIn('progress', stored)

    def test_unavailable_host_is_stored_as_an_unavailable_outcome(self):
        self.write_setting(_remote_setting())
        transports = (_ssh_not_started, _uncertain_prepare('exit_255', 'confirmed'),
                      _uncertain_prepare('timeout', 'confirmed'))
        for transport in transports:
            with self.subTest(transport=transport.__name__):
                route = self.route(transport, _no_transport)
                exc = self.refused(route)
                self.assertEqual(exc.code, 'REMOTE_HOST_UNAVAILABLE')
                stored = self.record_refusal(exc, route)
                self.assertEqual(stored['state'], 'DEVELOPER_UNAVAILABLE')
                self.assertEqual(stored['error_code'], 'REMOTE_HOST_UNAVAILABLE')
                self.assert_no_provider_result(stored)

    def test_exit_255_with_unconfirmed_removal_is_stored_as_unknown(self):
        """Security v94 F1, through the delegate's refusal writers: SSH's exit
        255 with no answer on the first prepare call, then a removal that is
        not confirmed, is an unknown outcome, never an unavailable host."""
        self.write_setting(_remote_setting())
        for removal in ('failed', 'same'):
            transport = _uncertain_prepare('exit_255', removal)
            with self.subTest(transport=transport.__name__):
                route = self.route(transport, _no_transport)
                exc = self.refused(route)
                self.assertEqual(exc.code, 'REMOTE_REMOVAL_UNCONFIRMED')
                self.assertEqual(transport.ops, ['prepare', 'remove'])
                stored = self.record_refusal(exc, route)
                self.assertEqual(stored['state'], 'DEVELOPER_OUTCOME_UNKNOWN')
                self.assertEqual(stored['error_code'], 'REMOTE_REMOVAL_UNCONFIRMED')
                self.assert_no_provider_result(stored)

    def test_busy_and_held_hosts_are_stored_as_unavailable_outcomes(self):
        self.write_setting(_remote_setting())
        fd = self.rdr._acquire_host_lock(HOST)
        try:
            route = self.route(_no_transport, _no_transport)
            busy = self.refused(route)
        finally:
            self.rdr._release_host_lock(HOST, fd)
        self.assertEqual(busy.code, 'REMOTE_HOST_BUSY')
        stored = self.record_refusal(busy, route)
        self.assertEqual(stored['state'], 'DEVELOPER_UNAVAILABLE')
        self.assertEqual(stored['error_code'], 'REMOTE_HOST_BUSY')

        self.rdr._persist_host_hold(HOST, {'host': HOST})
        route = self.route(_no_transport, _no_transport)
        held = self.refused(route)
        self.assertEqual(held.code, 'REMOTE_HOST_HELD')
        stored = self.record_refusal(held, route)
        self.assertEqual(stored['state'], 'DEVELOPER_UNAVAILABLE')
        self.assertEqual(stored['error_code'], 'REMOTE_HOST_HELD')
        self.assert_no_provider_result(stored)

    def test_unconfirmed_cleanup_is_stored_as_an_unknown_outcome(self):
        self.write_setting(_remote_setting())
        dir_t = _RemoveUnconfirmedDirTransport()
        route = self.route(dir_t, _ProcessTransport())
        exc = self.refused(route)
        self.assertEqual(exc.code, 'REMOTE_REMOVAL_UNCONFIRMED')
        self.assertEqual(dir_t.ops, ['prepare', 'collect', 'remove'])
        self.assertIs(exc.facts['provider_called'], True)
        stored = self.record_refusal(exc, route)
        self.assertEqual(stored['state'], 'DEVELOPER_OUTCOME_UNKNOWN')
        self.assertEqual(stored['error_code'], 'REMOTE_REMOVAL_UNCONFIRMED')
        self.assert_no_provider_result(stored)

    def test_first_call_timeout_with_unconfirmed_removal_is_stored_as_unknown(self):
        """Review v1 F1, through the delegate's refusal writers."""
        self.write_setting(_remote_setting())

        def ssh_timeout_remove_failed(argv, script, timeout):
            if _dir_words(argv)[0] == 'prepare':
                raise subprocess.TimeoutExpired(argv, timeout)
            answer = {'ok': False, 'code': 'REMOVE_FAILED'}
            return subprocess.CompletedProcess(argv, 0, json.dumps(answer).encode('utf-8'), b'')

        route = self.route(ssh_timeout_remove_failed, _no_transport)
        exc = self.refused(route)
        self.assertEqual(exc.code, 'REMOTE_REMOVAL_UNCONFIRMED')
        stored = self.record_refusal(exc, route)
        self.assertEqual(stored['state'], 'DEVELOPER_OUTCOME_UNKNOWN')
        self.assertEqual(stored['error_code'], 'REMOTE_REMOVAL_UNCONFIRMED')
        self.assert_no_provider_result(stored)

    def test_uncertain_remote_run_is_stored_as_an_unknown_outcome(self):
        self.write_setting(_remote_setting())
        route = self.route(_no_transport, _no_transport)
        with mock.patch.object(self.rdr, 'run_remote_developer',
                               side_effect=RuntimeError('lost')):
            exc = self.refused(route)
        self.assertEqual(exc.code, 'REMOTE_RUN_RESULT_UNKNOWN')
        stored = self.record_refusal(exc, route)
        self.assertEqual(stored['state'], 'DEVELOPER_OUTCOME_UNKNOWN')
        self.assertEqual(stored['error_code'], 'REMOTE_RUN_RESULT_UNKNOWN')
        self.assert_no_provider_result(stored)

    def test_local_route_refusal_keeps_the_blocked_state(self):
        def local_runner(argv, cwd, env, timeout):
            return 0, b'not stream json\n', b''

        route = self.route(_no_transport, _no_transport)
        exc = self.refused(route, runner=local_runner)
        self.assertTrue(exc.code.startswith('CLAUDE_'))
        self.assertIsNone(claude_module.remote_refusal_outcome(exc))
        stored = self.record_refusal(exc, route)
        self.assertEqual(stored['state'], 'BLOCKED')
        self.assertEqual(stored['error_code'], exc.code)

    def test_owner_gate_denial_keeps_the_blocked_state(self):
        self.write_setting(_remote_setting())
        route = self.route(_ssh_not_started, _no_transport)
        exc = self.refused(route)
        store = _RecordingStore()
        developer = {'provider_profile': 'claude', 'state': 'DEVELOPER_DISPATCHING',
                     'execution': None, 'usage': None}
        task_submission_cli._claude_route_refusal_record(
            developer, exc, 'CLAUDE_DISPATCH_DENIED', model=MODEL_ID, result=None,
            owner_gate_denied=True)
        task_submission_cli._persist_claude_route_refusal(
            store, 'task-r4', developer, exc, 'CLAUDE_DISPATCH_DENIED', route=route,
            result=None, owner_gate_denied=True)
        self.assertEqual(store.updates[0][1]['developer']['state'], 'BLOCKED')

    def test_outcome_needs_a_remote_code_and_the_remote_fact(self):
        unavailable = claude_module.REMOTE_OUTCOME_UNAVAILABLE
        cases = (
            (RouteError('REMOTE_HOST_BUSY', facts={'remote_outcome': unavailable}), unavailable),
            (RouteError('CLAUDE_OUTPUT_INVALID', facts={'remote_outcome': unavailable}), None),
            (RouteError('REMOTE_HOST_BUSY'), None),
            (RouteError('REMOTE_HOST_BUSY', facts={'remote_outcome': 'BLOCKED'}), None),
            (ValueError('REMOTE_HOST_BUSY'), None),
        )
        for exc, expected in cases:
            with self.subTest(exc=repr(exc)):
                self.assertEqual(claude_module.remote_refusal_outcome(exc), expected)

    def test_outcome_classification_of_the_merged_run_codes(self):
        unavailable = claude_module.REMOTE_OUTCOME_UNAVAILABLE
        unknown = claude_module.REMOTE_OUTCOME_UNKNOWN
        clean = {'provider_called': False, 'cleanup_confirmed': True, 'removal_confirmed': True}
        cases = (
            ('REMOTE_HOST_UNAVAILABLE', clean, unavailable),
            ('REMOTE_HOST_UNAVAILABLE', dict(clean, removal_confirmed=False), unknown),
            ('REMOTE_HOST_UNAVAILABLE', dict(clean, cleanup_confirmed=False), unknown),
            ('REMOTE_HOST_BUSY', clean, unavailable),
            ('REMOTE_HOST_HELD', dict(clean, cleanup_confirmed=False), unavailable),
            ('REMOTE_HOST_ENTRY_INVALID', clean, unavailable),
            ('REMOTE_PROCESS_CLEANUP_UNCONFIRMED', dict(clean, cleanup_confirmed=False), unknown),
            ('REMOTE_REMOVAL_UNCONFIRMED', dict(clean, removal_confirmed=False), unknown),
            ('REMOTE_RUN_RESULT_UNKNOWN', clean, unknown),
            ('REMOTE_RUN_TIMEOUT', dict(clean, provider_called=True), unknown),
        )
        for code, flags, expected in cases:
            with self.subTest(code=code):
                self.assertEqual(claude_module._remote_outcome(code, **flags), expected)


class _DelegateStore:
    """A Task store stand-in that refuses every write; the tests below end before one."""

    def __init__(self, task):
        self.task = task
        self.writes = []

    def get(self, _task_id):
        return copy.deepcopy(self.task)

    def _write(self, *args, **kwargs):
        self.writes.append((args, kwargs))
        raise AssertionError('no Task write expected')

    update = compare_and_update = d6_bind_compare_and_update = _write


class DelegateSettingOrderTests(_RouteFixture):
    """F1 (security review v92): the delegate reads the setting before any Mac CLI lookup."""

    ACCEPTANCE = ['record the bounded result']

    def delegate_until_route(self, which_answer=None):
        """Run the real delegate with its pre-setting gates stubbed; the write
        isolation step is made to fail, so the run ends before any Task write
        and any provider call. ``which_answer`` is what the Mac CLI lookup
        returns (None: no Mac CLI). Returns (error, store, routes, boundary
        calls, Mac CLI lookups)."""
        which_calls = []

        def which(name, *args, **kwargs):
            which_calls.append(name)
            return which_answer

        task = {
            'schema_version': 2, 'task_id': 'c' * 32, 'run_id': 'd' * 32,
            'state': 'PM_RESPONDED', 'response': 'PM response', 'request': 'Claude request',
            'task_binding': {'contract_digest': 'e' * 64},
            'pm_assignment': {'route': 'claude', 'risk': 'LOW', 'goal': 'Claude goal',
                              'acceptance': list(self.ACCEPTANCE)},
            'developer': None, 'completion': None,
        }
        store = _DelegateStore(task)
        registration = SimpleNamespace(task_id='executor-d6', root=str(self.root),
                                       trusted_agent_id='claude-developer')
        snapshot = SimpleNamespace(head=HEAD_SHA)
        args = SimpleNamespace(
            task_id=task['task_id'], owner_ref=None, mode='direct', context_stdin=False,
            selection_source='PM', acceptance=list(self.ACCEPTANCE),
            egress_basis='Approved non-sensitive Task context.',
            read_path=['target.py'], write_path=['target.py'], repair_packet=None)
        routes = []
        real_route = task_submission_cli._DiagnosedClaudeRoute

        def make_route(route_config):
            route = real_route(route_config)
            routes.append(route)
            return route

        boundary_calls = []

        def no_boundary(**kwargs):
            boundary_calls.append(kwargs)
            raise RuntimeError('stop before the run')

        allowed = SimpleNamespace(allowed=True, reason_code='OWNER_POLICY_ALLOWED')
        cli = task_submission_cli
        patches = (
            mock.patch.object(cli, '_delegate_timeout', return_value=30),
            mock.patch.object(cli.task_completion, 'validate_task_binding'),
            mock.patch.object(cli, '_delegate_d6_binding', return_value=(registration, snapshot)),
            mock.patch.object(cli.worker_dispatch, 'evaluate', return_value=allowed),
            mock.patch.object(cli, '_assignment_paths',
                              return_value=(['target.py'], ['target.py'])),
            mock.patch.object(cli, '_validate_delegate_workflow_grants'),
            mock.patch.object(cli, 'load_route_config', return_value={
                'routes': {'claude': {'denied_dirs': ['.claude']}}}),
            mock.patch.object(cli, '_claude_developer_profile',
                              return_value=(MODEL_ID, 'medium', str(self.home / 'claude-cfg'))),
            mock.patch.object(cli, '_DiagnosedClaudeRoute', side_effect=make_route),
            mock.patch.object(cli, 'for_platform', side_effect=no_boundary),
            mock.patch.object(cli.shutil, 'which', side_effect=which),
        )
        with contextlib.ExitStack() as stack:
            for patcher in patches:
                stack.enter_context(patcher)
            with self.assertRaises(task_submission_cli.LLMToolError) as caught:
                task_submission_cli.run_task_claude_delegate(args, store=store)
        return caught.exception, store, routes, boundary_calls, which_calls

    def test_remote_selection_needs_no_mac_cli_and_uses_the_host_cli(self):
        self.write_setting(_remote_setting())
        error, store, routes, boundary_calls, which_calls = self.delegate_until_route()
        self.assertEqual(str(error), 'BLOCKED_WRITE_ISOLATION')
        self.assertEqual(which_calls, [])
        self.assertEqual(len(routes), 1)
        self.assertEqual(routes[0].config['executable'], HOST_EXE)
        pinned = routes[0].pinned_remote_setting
        self.assertEqual(pinned.host_entry, _host_entry())
        self.assertEqual(pinned.account, 'acct-alpha')
        self.assertEqual(len(boundary_calls), 1)
        self.assertEqual(store.writes, [])

    def test_malformed_setting_refuses_with_its_code_without_a_mac_cli(self):
        for text in ('runs_on: aws-ec2\n', 'runs_on: [unclosed\n',
                     json.dumps(_remote_setting(account='acct-missing'))):
            with self.subTest(text=text):
                self.write_setting(text)
                error, store, routes, boundary_calls, which_calls = self.delegate_until_route()
                self.assertEqual(str(error), 'REMOTE_ROUTE_SETTING_INVALID')
                self.assertEqual(which_calls, [])
                self.assertEqual(routes, [])
                self.assertEqual(boundary_calls, [])
                self.assertEqual(store.writes, [])

    def test_absent_setting_keeps_the_mac_cli_lookup_and_its_refusal(self):
        error, store, routes, boundary_calls, which_calls = self.delegate_until_route()
        self.assertEqual(str(error), 'Claude executable is unavailable')
        self.assertEqual(which_calls, ['claude'])
        self.assertEqual(routes, [])
        self.assertEqual(boundary_calls, [])
        self.assertEqual(store.writes, [])

    def test_absent_setting_uses_the_mac_cli_and_pins_the_mac(self):
        error, store, routes, _boundary, which_calls = self.delegate_until_route(
            which_answer=self.local_exe)
        self.assertEqual(which_calls, ['claude'])
        self.assertEqual(str(error), 'BLOCKED_WRITE_ISOLATION')
        self.assertEqual(routes[0].config['executable'], self.local_exe)
        self.assertIsNone(routes[0].pinned_remote_setting)
        self.assertEqual(store.writes, [])

    def test_explicit_mac_setting_keeps_the_mac_cli_lookup(self):
        self.write_setting({'runs_on': 'mac'})
        error, _store, routes, _boundary, which_calls = self.delegate_until_route()
        self.assertEqual(str(error), 'Claude executable is unavailable')
        self.assertEqual(which_calls, ['claude'])
        self.assertEqual(routes, [])


class PinnedSettingTests(_RouteFixture):
    """The route refuses when the setting changed after the delegate chose the executable."""

    def test_remote_setting_after_a_mac_choice_refuses_before_the_gate(self):
        self.write_setting(_remote_setting())
        route = self.route(_no_transport, _no_transport)
        route.pinned_remote_setting = None
        with self.assertRaises(RouteError) as caught:
            self.run_claude(route)
        self.assertEqual(caught.exception.code, 'REMOTE_ROUTE_SETTING_INVALID')
        self.assertEqual(self.gate_calls, [])
        self.assertEqual((self.root / 'target.py').read_bytes(), b'value = 1\n')

    def test_mac_setting_after_a_remote_choice_refuses_before_the_gate(self):
        self.write_setting(_remote_setting())
        pinned = _live_module('remote_route_setting').load_claude_route_setting()
        self.assertIsNotNone(pinned)
        (self.home / '.config/llmtool' / rrs.SETTING_FILE_NAME).unlink()

        def local_runner(argv, cwd, env, timeout):
            raise AssertionError('no local run expected')

        route = self.route(_no_transport, _no_transport)
        route.pinned_remote_setting = pinned
        with self.assertRaises(RouteError) as caught:
            self.run_claude(route, runner=local_runner)
        self.assertEqual(caught.exception.code, 'REMOTE_ROUTE_SETTING_INVALID')
        self.assertEqual(self.gate_calls, [])

    def test_matching_remote_pin_runs_remotely(self):
        self.write_setting(_remote_setting())
        route = self.route(_ssh_not_started, _no_transport)
        # The setting module the route's lazy import uses, so both reads compare.
        route.pinned_remote_setting = (
            _live_module('remote_route_setting').load_claude_route_setting())
        self.assertIsNotNone(route.pinned_remote_setting)
        with self.assertRaises(RouteError) as caught:
            self.run_claude(route)
        self.assertEqual(caught.exception.code, 'REMOTE_HOST_UNAVAILABLE')

    def test_matching_mac_pin_runs_locally(self):
        local_calls = []

        def local_runner(argv, cwd, env, timeout):
            local_calls.append(argv)
            return 0, b'not stream json\n', b''

        route = self.route(_no_transport, _no_transport)
        route.pinned_remote_setting = None
        with self.assertRaises(RouteError) as caught:
            self.run_claude(route, runner=local_runner)
        self.assertEqual(caught.exception.code, 'CLAUDE_OUTPUT_INVALID')
        self.assertEqual(len(local_calls), 1)


class StreamMappingTests(unittest.TestCase):
    def test_only_read_tool_paths_are_mapped(self):
        remote = '/tmp/llmtool-run-dir.' + '0' * 32 + '/files'
        mapper = rdr._build_mapper(remote)
        lines = [
            _tool_event('Read', 'file_path', remote + '/pkg/a.py'),
            _tool_event('Grep', 'path', '/etc'),
            _tool_event('Glob', 'path', 'relative/dir'),
            _tool_event('Edit', 'file_path', remote + '/pkg/a.py'),
            'not json',
            _result_event(),
        ]
        stdout = ('\n'.join(lines) + '\n').encode('utf-8')
        mapped = claude_module._map_remote_stream(stdout, mapper, '/work/d6').split(b'\n')
        self.assertEqual(json.loads(mapped[0])['message']['content'][0]['input'],
                         {'file_path': '/work/d6/pkg/a.py'})
        self.assertEqual(json.loads(mapped[1])['message']['content'][0]['input'],
                         {'path': claude_module.OUTSIDE_REPO_PLACEHOLDER})
        for index in (2, 3, 4, 5):
            self.assertEqual(mapped[index], lines[index].encode('utf-8'))
        self.assertEqual(mapped[6], b'')


def _check_answer(**fields):
    answer = {'ok': True, 'present': True, 'version': '2.1.0', 'signed_in': True}
    answer.update(fields)
    return json.dumps(answer).encode('utf-8')


class DoctorLineTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name).resolve()
        self.user = self.base / 'user'
        (self.user / '.config/llmtool').mkdir(parents=True)
        self.project = self.base / 'project'
        self.project.mkdir()
        self.state = self.base / 'state'
        for patcher in (mock.patch('llmtool.config.Path.home', return_value=self.user),
                        mock.patch('llmtool.config.Path.cwd', return_value=self.project)):
            patcher.start()
            self.addCleanup(patcher.stop)
        self.calls = []

    def write_setting(self, value):
        text = value if isinstance(value, str) else json.dumps(value)
        _clear_setting_caches()
        (self.user / '.config/llmtool' / rrs.SETTING_FILE_NAME).write_text(text, encoding='utf-8')

    def transport(self, stdout=None, returncode=0, exc=None):
        def call(argv, script, timeout):
            self.calls.append((tuple(argv), script, timeout))
            if exc is not None:
                raise exc
            return subprocess.CompletedProcess(argv, returncode,
                                               _check_answer() if stdout is None else stdout, b'')
        return call

    def test_no_line_without_the_remote_setting(self):
        self.assertIsNone(doctor.remote_claude_line(transport=self.transport()))
        self.write_setting('runs_on: mac\n')
        self.assertIsNone(doctor.remote_claude_line(transport=self.transport()))
        self.assertEqual(self.calls, [])

    def test_line_reports_present_version_and_signed_in_from_one_bounded_call(self):
        self.write_setting(_remote_setting())
        line = doctor.remote_claude_line(transport=self.transport())
        self.assertEqual(line, 'claude_route=aws-ec2 remote_cli=present version=2.1.0 signed_in=yes')
        self.assertEqual(len(self.calls), 1)
        argv, script, timeout = self.calls[0]
        self.assertEqual(argv[0], 'ssh')
        self.assertIn('BatchMode=yes', argv)
        self.assertIn('ConnectTimeout=10', argv)
        self.assertIn('runner@' + HOST, argv)
        self.assertEqual(timeout, rrs.CHECK_TIMEOUT_SECONDS)
        self.assertEqual(_decode_runner_payload(script),
                         {'executable': HOST_EXE, 'config_dir': '/srv/claude/alpha'})

    def test_line_reports_missing_cli_and_unknown_fields(self):
        self.write_setting(_remote_setting())
        line = doctor.remote_claude_line(transport=self.transport(
            _check_answer(present=False, version=None, signed_in=None)))
        self.assertEqual(line, 'claude_route=aws-ec2 remote_cli=missing version=unknown '
                               'signed_in=unknown')
        line = doctor.remote_claude_line(transport=self.transport(
            _check_answer(version=None, signed_in=False)))
        self.assertEqual(line, 'claude_route=aws-ec2 remote_cli=present version=unknown '
                               'signed_in=no')

    def test_failures_show_a_fixed_code_and_no_host_output(self):
        marker = 'HOST-OUTPUT-MARKER'
        self.write_setting(_remote_setting())
        cases = (
            (self.transport(exc=subprocess.TimeoutExpired('ssh', 60)),
             'REMOTE_CLI_CHECK_UNAVAILABLE'),
            (self.transport(exc=OSError(marker)), 'REMOTE_CLI_CHECK_UNAVAILABLE'),
            (self.transport(stdout=marker.encode(), returncode=255),
             'REMOTE_CLI_CHECK_UNAVAILABLE'),
            (self.transport(stdout=marker.encode(), returncode=1), 'REMOTE_CLI_CHECK_FAILED'),
            (self.transport(stdout=marker.encode()), 'REMOTE_CLI_CHECK_ANSWER_INVALID'),
            (self.transport(stdout=_check_answer(version=marker)),
             'REMOTE_CLI_CHECK_ANSWER_INVALID'),
            (self.transport(stdout=_check_answer(extra=marker)),
             'REMOTE_CLI_CHECK_ANSWER_INVALID'),
            (self.transport(stdout=json.dumps({'ok': False, 'code': 'ROOT_REFUSED'}).encode()),
             'REMOTE_CLI_CHECK_FAILED'),
            (self.transport(stdout=b'x' * 5000), 'REMOTE_CLI_CHECK_ANSWER_INVALID'),
        )
        for transport, code in cases:
            with self.subTest(code=code):
                line = doctor.remote_claude_line(transport=transport)
                self.assertEqual(line, 'claude_route=aws-ec2 remote_cli=unknown code=' + code)
                self.assertNotIn(marker, line)

    def test_malformed_setting_line_makes_no_call(self):
        self.write_setting('runs_on: aws-ec2\n')
        line = doctor.remote_claude_line(transport=self.transport())
        self.assertEqual(line, 'claude_route=invalid code=REMOTE_ROUTE_SETTING_INVALID')
        self.assertEqual(self.calls, [])

    def test_malformed_remote_settings_show_the_invalid_line_and_make_no_call(self):
        for value in (_remote_setting(extra='x'), _remote_setting(account='acct-missing'),
                      _remote_setting(host=_host_entry(user='root'))):
            with self.subTest(value=value):
                self.write_setting(value)
                line = doctor.remote_claude_line(transport=self.transport())
                self.assertEqual(line, 'claude_route=invalid code=REMOTE_ROUTE_SETTING_INVALID')
        self.assertEqual(self.calls, [])

    def test_malformed_mac_setting_shows_no_line_and_makes_no_call(self):
        for text in ('runs_on: mac\naccount: acct-alpha\n', 'runs_on: mac\nextra: x\n'):
            with self.subTest(text=text):
                self.write_setting(text)
                self.assertIsNone(doctor.remote_claude_line(transport=self.transport()))
                # Dispatch still refuses it; the doctor only hides the line.
                with self.assertRaises(rrs.RemoteRouteSettingError):
                    rrs.load_claude_route_setting()
        self.assertEqual(self.calls, [])

    def test_unidentified_selection_shows_no_line_and_makes_no_call(self):
        for text in ('', 'runs_on: [unclosed\n', '- runs_on\n- aws-ec2\n',
                     json.dumps(_remote_setting(runs_on='ec2')), 'a: &x 1\nb: *x\n'):
            with self.subTest(text=text):
                self.write_setting(text)
                self.assertIsNone(doctor.remote_claude_line(transport=self.transport()))
        self.assertEqual(self.calls, [])

    def test_doctor_output_shows_the_invalid_line_only_for_a_malformed_remote_setting(self):
        fake = self.transport()
        live_setting = _live_module('remote_route_setting')
        with mock.patch.dict(os.environ, {'LLMTOOL_HOME': str(self.state)}, clear=True), \
                mock.patch.object(live_setting, 'ssh_transport', side_effect=fake):
            self.write_setting('runs_on: mac\naccount: acct-alpha\n')
            text, _degraded, _overall = doctor.doctor_output()
            self.assertNotIn('claude_route=', text)
            self.write_setting('runs_on: [unclosed\n')
            text, _degraded, _overall = doctor.doctor_output()
            self.assertNotIn('claude_route=', text)
            self.write_setting(_remote_setting(extra='x'))
            text, _degraded, _overall = doctor.doctor_output()
            self.assertEqual(text.splitlines()[-1],
                             'claude_route=invalid code=REMOTE_ROUTE_SETTING_INVALID')
        self.assertEqual(self.calls, [])

    def test_doctor_output_shows_the_line_only_with_the_remote_setting(self):
        fake = self.transport()
        # The SSH transport of the setting module the doctor's lazy import uses.
        live_setting = _live_module('remote_route_setting')
        with mock.patch.dict(os.environ, {'LLMTOOL_HOME': str(self.state)}, clear=True), \
                mock.patch.object(live_setting, 'ssh_transport', side_effect=fake):
            text, _degraded, _overall = doctor.doctor_output()
            self.assertNotIn('claude_route=', text)
            self.write_setting(_remote_setting())
            text, _degraded, _overall = doctor.doctor_output()
            self.assertEqual(text.splitlines()[-1],
                             'claude_route=aws-ec2 remote_cli=present version=2.1.0 signed_in=yes')
            text, _degraded, _overall = doctor.doctor_output(include_remote_cli=False)
            self.assertNotIn('claude_route=', text)
        self.assertEqual(len(self.calls), 1)

    def check_line_with_local_cli(self, logged_in, auth_exit):
        """The doctor line from the real check script, run locally against a
        POSIX shell stand-in whose ``auth status`` prints ``logged_in`` and exits
        with ``auth_exit``. The check script starts the CLI with only its fixed
        environment names, which a Python interpreter may not run under."""
        fake_cli = self.base / ('fake-claude-%s-%d' % (str(logged_in).lower(), auth_exit))
        fake_cli.write_text(
            '#!/bin/sh\n'
            'if [ "$#" -eq 1 ] && [ "$1" = "--version" ]; then\n'
            "    echo '2.3.4 (Claude Code)'\n"
            '    exit 0\n'
            'fi\n'
            'if [ "$#" -eq 2 ] && [ "$1" = "auth" ] && [ "$2" = "status" ]; then\n'
            "    echo '{\"loggedIn\": %s}'\n"
            '    exit %d\n'
            'fi\n'
            'exit 2\n' % (str(logged_in).lower(), auth_exit), encoding='utf-8')
        os.chmod(fake_cli, 0o755)
        config_dir = self.base / 'claude-config'
        config_dir.mkdir(exist_ok=True)
        self.write_setting(_remote_setting())
        marker = "base64.b64decode('"
        self.calls.clear()

        def local_python(argv, script, timeout):
            # The setting names host paths; the payload is checked, then pointed
            # at the local stand-ins (temporary paths need not match host rules).
            self.calls.append(tuple(argv))
            self.assertEqual(_decode_runner_payload(script),
                             {'executable': HOST_EXE, 'config_dir': '/srv/claude/alpha'})
            start = script.index(marker) + len(marker)
            end = script.index("'", start)
            local_payload = base64.b64encode(json.dumps(
                {'executable': str(fake_cli), 'config_dir': str(config_dir)}).encode('ascii'))
            local_script = script[:start] + local_payload.decode('ascii') + script[end:]
            return subprocess.run([sys.executable, '-I', '-'],
                                  input=local_script.encode('utf-8'),
                                  stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                  timeout=timeout, check=False)

        line = doctor.remote_claude_line(transport=local_python)
        self.assertEqual(len(self.calls), 1)
        return line

    @unittest.skipIf(os.name != 'posix' or os.geteuid() == 0, 'needs a non-root POSIX user')
    def test_check_script_counts_a_sign_in_report_only_from_a_successful_exit(self):
        prefix = 'claude_route=aws-ec2 remote_cli=present version=2.3.4 signed_in='
        cases = (
            (True, 0, 'yes'),
            (False, 0, 'no'),
            # A non-zero exit gives unknown, even when the output claims a sign-in.
            (True, 1, 'unknown'),
            (False, 1, 'unknown'),
        )
        for logged_in, auth_exit, expected in cases:
            with self.subTest(logged_in=logged_in, auth_exit=auth_exit):
                self.assertEqual(self.check_line_with_local_cli(logged_in, auth_exit),
                                 prefix + expected)


_PACKAGE_DIR = Path(__file__).resolve().parents[1] / 'llmtool'
_R4_SOURCES = ('developer_routes/claude.py', 'remote_route_setting.py', 'doctor.py',
               'developer_routes/base.py')


def _imported_llmtool_names(tree):
    """Names bound by relative imports of llmtool modules (``from .. import x``)."""
    names = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.ImportFrom) and node.level > 0:
            names.update(alias.asname or alias.name for alias in node.names)
    return names


class R3BoundaryTests(unittest.TestCase):
    """The R-4 modules reach the host only through the merged remote run."""

    def test_r4_modules_never_name_the_inner_remote_run_modules(self):
        for rel in _R4_SOURCES:
            text = (_PACKAGE_DIR / rel).read_text(encoding='utf-8')
            for inner in ('remote_run_dir', 'remote_run_process', 'remote_run_result'):
                with self.subTest(module=rel, inner=inner):
                    self.assertNotIn(inner, text)

    def test_claude_route_and_setting_use_no_private_name_of_another_module(self):
        for rel in ('developer_routes/claude.py', 'remote_route_setting.py'):
            tree = ast.parse((_PACKAGE_DIR / rel).read_text(encoding='utf-8'))
            imported = _imported_llmtool_names(tree)
            private = sorted(
                node.value.id + '.' + node.attr for node in ast.walk(tree)
                if isinstance(node, ast.Attribute) and isinstance(node.value, ast.Name) and
                node.value.id in imported and node.attr.startswith('_'))
            private_imports = sorted(
                alias.name for node in ast.walk(tree)
                if isinstance(node, ast.ImportFrom) and node.level > 0
                for alias in node.names if alias.name.startswith('_'))
            with self.subTest(module=rel):
                self.assertEqual(private, [])
                self.assertEqual(private_imports, [])


class ModuleShapeTests(unittest.TestCase):
    def test_no_helper_takes_the_name_of_a_testcase_method(self):
        reserved = {name for name in dir(unittest.TestCase)
                    if not name.startswith(('test', '__'))}
        allowed = {'setUp', 'tearDown', 'setUpClass', 'tearDownClass'}
        module = sys.modules[__name__]
        for name in dir(module):
            value = getattr(module, name)
            if not (isinstance(value, type) and issubclass(value, unittest.TestCase)):
                continue
            for attr in vars(value):
                with self.subTest(cls=name, attr=attr):
                    self.assertFalse(attr in reserved and attr not in allowed)


if __name__ == '__main__':
    unittest.main()
