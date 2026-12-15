"""#4200: place_run gives every role one way to run over two executors.

No network and no real SSH. The prepared executor reaches the real remote
Developer run with scripted host transports (as its own tests do); the local
executor reaches the real local run entry with a stand-in runner, boundary
and snapshot (as the remote runner's own run_route test does). The last test
pins the host and local callers.
"""

from __future__ import annotations

import base64
import hashlib
import inspect
import json
import os
from pathlib import Path
import re
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

from llmtool import place_run
from llmtool import place_run_history
from llmtool import remote_developer_run as rdr
from llmtool.developer_routes import base as routes_base
from llmtool.developer_routes.claude import ClaudeRoute

import test_remote_launch_state_3897 as launch

_PACKAGE = Path(place_run.__file__).resolve().parent
SHA = launch.SHA
REF = launch.REF
STARTED = launch.STARTED
LAUNCHED_FRAMES = STARTED + b'B boot-1\nS\nO 3\nok\nE 0\nX 0\n'

# The values main's remote run uses when a direct caller gives only the time.
MAIN_BOUNDS = {
    'wall_seconds': 600,
    'prompt_bytes': 5 * 1024 * 1024,
    'stdout_bytes': routes_base.MAX_STDOUT_BYTES,
    'stderr_bytes': routes_base.MAX_STDERR_BYTES,
    'changed_entries': 1024,
    'changed_bytes': 5 * 1024 * 1024,
}
MODEL = 'claude-test-model'
SESSION = '12345678-1234-4123-8123-123456789abc'


def _git(*args):
    env = dict(os.environ, GIT_CONFIG_GLOBAL=os.devnull, GIT_CONFIG_NOSYSTEM='1',
               GIT_TERMINAL_PROMPT='0')
    return subprocess.run(['git', *map(str, args)], env=env, check=True,
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE
                          ).stdout.decode('utf-8').strip()


def _git_d6(root: Path) -> tuple[str, str]:
    """A small repository with a base commit and a head commit; returns (base, head)."""
    _git('init', '-q', root)
    (root / 'a.txt').write_bytes(b'alpha\n')
    _git('-C', root, 'add', '-A')
    _git('-C', root, '-c', 'user.name=Synthetic Author', '-c', 'user.email=author@example.invalid',
         '-c', 'commit.gpgsign=false', 'commit', '-q', '-m', 'base commit')
    base = _git('-C', root, 'rev-parse', 'HEAD')
    (root / 'a.txt').write_bytes(b'alpha\nnew line\n')
    _git('-C', root, 'add', '-A')
    _git('-C', root, '-c', 'user.name=Synthetic Author', '-c', 'user.email=author@example.invalid',
         '-c', 'commit.gpgsign=false', 'commit', '-q', '-m', 'add a line')
    return base, _git('-C', root, 'rev-parse', 'HEAD')


def _remote_ok(**extra):
    reply = {'ok': True, 'code': rdr.REMOTE_RUN_ACCEPTED, 'result': 'done', 'applied_paths': (),
             'removal': 'REMOVED', 'removal_confirmed': True, 'process_cleanup_confirmed': True,
             'launch_state': rdr.LAUNCH_STATE_LAUNCHED}
    reply.update(extra)
    return reply


class _Spy:
    """Records each call's keyword arguments, then calls ``target`` (if any)."""

    def __init__(self, target=None, reply=None):
        self.target = target
        self.reply = reply
        self.calls = []

    def __call__(self, *args, **kwargs):
        self.calls.append((args, kwargs))
        if self.target is not None:
            return self.target(*args, **kwargs)
        return self.reply


class _FakeBoundary:
    def prepare(self, root, write_paths, state_dirs):
        return (), '0' * 64

    def verify(self, root, write_paths, state_dirs, *, runner=None):
        return {'verified': True, 'policy_sha256': '0' * 64}


def _tree_snapshot(root):
    files = {}
    for path in sorted(Path(root).rglob('*')):
        if path.is_file():
            files[path.relative_to(root).as_posix()] = (
                0o644, hashlib.sha256(path.read_bytes()).hexdigest())
    return {'files': files, 'git_state': {'head': SHA}}


def _claude_runner(edits=None):
    """A stand-in for the CLI: applies ``edits`` to the D6, then answers like Claude."""
    line = json.dumps({
        'type': 'result', 'subtype': 'success', 'is_error': False, 'session_id': SESSION,
        'result': 'local ok', 'usage': {'input_tokens': 1, 'output_tokens': 1},
        'modelUsage': {MODEL: {'outputTokens': 1}},
    }, separators=(',', ':')).encode('utf-8') + b'\n'

    def runner(argv, cwd, env, timeout):
        runner.calls.append(timeout)
        for path, data in (edits or {}).items():
            (Path(cwd) / path).write_bytes(data)
        return 0, line, b''

    runner.calls = []
    runner.last_cleanup_status = 'CONFIRMED'
    return runner


class _LocalCase(unittest.TestCase):
    def setUp(self):
        handle = tempfile.TemporaryDirectory()
        self.addCleanup(handle.cleanup)
        self.tmp = Path(handle.name).resolve()
        self.d6 = self.tmp / 'd6'
        self.d6.mkdir()
        (self.d6 / 'target.txt').write_bytes(b'before\n')
        (self.d6 / 'other.txt').write_bytes(b'other\n')
        git_snap = mock.Mock(branch=REF, head=SHA, clean=True)
        for patcher in (
                mock.patch.object(routes_base.task_completion, 'collect_git_snapshot',
                                  return_value=git_snap),
                mock.patch.object(routes_base, '_git_status_paths', return_value=())):
            patcher.start()
            self.addCleanup(patcher.stop)

    def route_request(self, write_paths=('target.txt',), **extra):
        request = {
            'root': str(self.d6), 'model': MODEL, 'effort': 'medium',
            'expected_branch': REF, 'expected_head': SHA,
            'read_paths': ('target.txt',), 'write_paths': tuple(write_paths),
            'executable': '/local/bin/claude', 'prompt': 'hello',
            'timeout': MAIN_BOUNDS['wall_seconds'],
        }
        request.update(extra)
        return request

    def local(self, runner, *, write_paths=('target.txt',), bounds=None, run_route=None,
              snapshot=_tree_snapshot, gate=None, **request_extra):
        route_request = self.route_request(write_paths, **request_extra)
        executor = place_run.LocalExecutor(
            route=ClaudeRoute({'executable': '/local/bin/claude'}), route_request=route_request,
            gate=gate or (lambda: True), boundary=_FakeBoundary(), snapshot=snapshot,
            runner=runner, run_route=run_route)
        request = place_run.RunRequest(
            role='claude-developer', route='claude', d6_root=str(self.d6), head_sha=SHA,
            ref=REF, write_paths=tuple(write_paths),
            bounds=dict(MAIN_BOUNDS) if bounds is None else bounds, prompt='hello')
        return executor, request


class _PreparedCase(launch._HoldCleanupMixin, unittest.TestCase):
    def setUp(self):
        handle = tempfile.TemporaryDirectory()
        self.addCleanup(handle.cleanup)
        self.d6 = Path(handle.name) / 'd6'
        self.d6.mkdir()

    def run_fn(self, runner, _mapper):
        return runner(['/usr/local/bin/claude', '-p', 'hi'], str(self.d6), {}, 10)

    def direct(self, host, process_transport, dir_transport, run_remote=None, **extra):
        call = run_remote or rdr.run_remote_developer
        return call(host_entry=launch._host_entry(host), d6_root=self.d6, head_sha=SHA, ref=REF,
                    write_paths=extra.get('write_paths', ()), account_name='acct-alpha',
                    run_fn=self.run_fn, timeout=MAIN_BOUNDS['wall_seconds'],
                    dir_transport=dir_transport, process_transport=process_transport)

    def placed(self, host, process_transport, dir_transport, *, run_remote=None,
               write_paths=(), bounds=None, **request_extra):
        executor = place_run.PreparedExecutor(
            host_entry=launch._host_entry(host), account_name='acct-alpha', run_fn=self.run_fn,
            dir_transport=dir_transport, process_transport=process_transport,
            run_remote=run_remote)
        request = place_run.RunRequest(
            role='claude-developer', route='claude', d6_root=self.d6, head_sha=SHA, ref=REF,
            write_paths=write_paths, bounds=dict(MAIN_BOUNDS) if bounds is None else bounds,
            **request_extra)
        return place_run.run(request, executor)


class PreparedExecutorTests(_PreparedCase):
    """A1: the remote Developer run gets a direct call's inputs and its result is returned."""

    def test_the_remote_run_gets_the_inputs_of_a_direct_call(self):
        direct_spy = _Spy(rdr.run_remote_developer)
        placed_spy = _Spy(rdr.run_remote_developer)
        self.direct(self._fresh_host('pr-inputs-a.example'), launch._crafted(LAUNCHED_FRAMES),
                    launch._DirTransport(make_dir=False), run_remote=direct_spy)
        self.placed(self._fresh_host('pr-inputs-a.example'), launch._crafted(LAUNCHED_FRAMES),
                    launch._DirTransport(make_dir=False), run_remote=placed_spy)
        (_, direct_kwargs), = direct_spy.calls
        (_, placed_kwargs), = placed_spy.calls
        defaults = {name: parameter.default for name, parameter in
                    inspect.signature(rdr.run_remote_developer).parameters.items()
                    if parameter.default is not inspect.Parameter.empty}
        for name, value in direct_kwargs.items():
            if name not in ('dir_transport', 'process_transport'):
                self.assertEqual(placed_kwargs[name], value, name)
        # Every input the direct call left to the remote run's own value is
        # given explicitly, with that same value, when the bounds are main's.
        for name in set(placed_kwargs) - set(direct_kwargs):
            self.assertEqual(placed_kwargs[name], defaults[name], name)

    def test_launch_states_holds_and_refusals_are_the_remote_runs_own(self):
        uncertain = launch._crafted(STARTED + b'B boot-1\nN\nO 2\nokX 0\n')
        cases = {
            'launched': (lambda: launch._crafted(LAUNCHED_FRAMES), rdr.LAUNCH_STATE_LAUNCHED),
            'not_launched': (lambda: launch._crafted(STARTED + b'B boot-1\nR SANDBOX_UNAVAILABLE\n'),
                             rdr.LAUNCH_STATE_NOT_LAUNCHED),
            'uncertain': (lambda: (lambda argv, script, timeout: subprocess.CompletedProcess(
                list(argv), 0, b'{"ok":true,"state":"CANCELLED"}', b'')
                if script == rdr._HOST_CANCEL_CLAIM_SCRIPT else uncertain(argv, script, timeout)),
                rdr.LAUNCH_STATE_UNCERTAIN),
        }
        for name, (transport, state) in cases.items():
            with self.subTest(case=name):
                host = self._fresh_host(f'pr-{name.replace("_", "-")}.example')
                direct = self.direct(host, transport(), launch._DirTransport(make_dir=False))
                placed = self.placed(host, transport(), launch._DirTransport(make_dir=False))
                self.assertEqual(direct['launch_state'], state, direct)
                self.assertEqual(placed['remote'], direct)
                self.assertEqual((placed['ok'], placed['code'], placed['launch_state']),
                                 (direct['ok'], direct['code'], direct['launch_state']))
                self.assertEqual(placed['executor'], place_run.EXECUTOR_PREPARED)

    def test_an_unconfirmed_cleanup_keeps_the_place_held_as_on_main(self):
        """A5."""
        host = self._fresh_host('pr-held.example')

        def lost(argv, script, _timeout):
            if script == rdr._HOST_CANCEL_CLAIM_SCRIPT:
                return subprocess.CompletedProcess(
                    list(argv), 0, b'{"boot_id":"boot-1","ok":true,"state":"LAUNCHED"}', b'')
            raise subprocess.TimeoutExpired(cmd=list(argv), timeout=1,
                                            output=STARTED + b'B boot-1\nS\n')

        first = self.placed(host, lost, launch._DirTransport(make_dir=False))
        self.assertEqual(first['code'], rdr.REMOTE_PROCESS_CLEANUP_UNCONFIRMED)
        self.assertEqual(first['launch_state'], rdr.LAUNCH_STATE_LAUNCHED)
        self.assertEqual((first['held'], first['cleanup_confirmed']), (True, False))
        self.assertTrue(rdr._host_hold_path(host.casefold()).exists())
        never = launch._crafted(LAUNCHED_FRAMES)
        second = self.placed(host, never, launch._DirTransport(make_dir=False))
        self.assertEqual(second['code'], rdr.REMOTE_HOST_HELD)
        self.assertEqual(second['launch_state'], rdr.LAUNCH_STATE_NOT_LAUNCHED)
        # Only the hold check reached the host; nothing was launched.
        self.assertEqual(never.calls, [rdr._HOST_HOLD_CHECK_SCRIPT])

    def test_a_read_only_run_that_changes_a_file_is_refused(self):
        """A4, prepared executor."""
        host = self._fresh_host('pr-read-only.example')
        (self.d6 / 'a.txt').write_bytes(b'before\n')
        entry = {'path': 'a.txt', 'status': 'changed', 'kind': 'file', 'size': 6,
                 'executable': False, 'content_b64': 'Y2hhbmdl'}
        record = self.placed(host, launch._crafted(LAUNCHED_FRAMES),
                             _CollectingDirTransport([entry]), write_paths=())
        self.assertFalse(record['ok'])
        self.assertEqual(record['code'], 'REMOTE_RESULT_PATH_OUTSIDE_WRITE_PATHS')
        self.assertEqual(record['changed'], ())
        self.assertEqual((self.d6 / 'a.txt').read_bytes(), b'before\n')


class _CollectingDirTransport(launch._DirTransport):
    """The scripted run directory, with ``entries`` returned at collect."""

    def __init__(self, entries):
        super().__init__(make_dir=False)
        self.entries = entries

    def __call__(self, argv, script, timeout):
        words = list(argv)[list(argv).index('python3') + 5:]
        if words[0] == 'collect':
            self.ops.append('collect')
            payload = {'ok': True, 'entries': self.entries}
            return subprocess.CompletedProcess(list(argv), 0, json.dumps(payload).encode(), b'')
        return super().__call__(argv, script, timeout)


class LocalExecutorTests(_LocalCase):
    def test_the_local_run_entry_gets_the_same_gate_boundary_and_snapshot(self):
        """A2."""
        spy = _Spy(routes_base.run_route)
        runner = _claude_runner({'target.txt': b'after\n'})
        executor, request = self.local(runner, run_route=spy)
        record = place_run.run(request, executor)
        self.assertTrue(record['ok'], record)
        self.assertEqual(record['launch_state'], place_run.LAUNCHED)
        self.assertEqual(record['changed'], ('target.txt',))
        self.assertEqual(record['output'].summary, 'local ok')
        self.assertEqual(record['executor'], place_run.EXECUTOR_LOCAL)
        (args, kwargs), = spy.calls
        self.assertIs(args[0], executor.route)
        self.assertEqual(args[1], executor.route_request)
        self.assertIs(kwargs['gate'], executor.gate)
        self.assertIs(kwargs['boundary'], executor.boundary)
        self.assertIs(kwargs['runner'], runner)
        # The snapshot reaches the entry unchanged: each call is the caller's.
        root = str(self.d6)
        self.assertEqual(kwargs['snapshot'](root), _tree_snapshot(root))
        self.assertEqual(runner.calls, [MAIN_BOUNDS['wall_seconds']])
        self.assertEqual((self.d6 / 'target.txt').read_bytes(), b'after\n')

    def test_a_read_only_run_that_changes_a_file_is_refused(self):
        """A4, local executor."""
        executor, request = self.local(_claude_runner({'target.txt': b'after\n'}), write_paths=())
        record = place_run.run(request, executor)
        self.assertFalse(record['ok'])
        self.assertEqual(record['code'], 'CLAUDE_WRITE_SCOPE_VIOLATION')
        self.assertEqual(record['changed'], ())
        self.assertEqual(record['launch_state'], place_run.LAUNCHED)

    def test_a_refusal_before_the_launch_boundary_is_not_launched(self):
        runner = _claude_runner()
        executor, request = self.local(runner, gate=lambda: False)
        record = place_run.run(request, executor)
        self.assertEqual(record['code'], 'CLAUDE_DISPATCH_DENIED')
        self.assertEqual(record['launch_state'], place_run.NOT_LAUNCHED)
        self.assertEqual(runner.calls, [])


class BoundTests(_PreparedCase):
    """A3: each limit reaches the executor; a missing one refuses before any launch."""

    GIVEN = {'wall_seconds': 77, 'prompt_bytes': 333, 'stdout_bytes': 4444,
             'stderr_bytes': 555, 'changed_entries': 6, 'changed_bytes': 7777}

    def test_each_limit_reaches_the_prepared_executor(self):
        spy = _Spy(reply=_remote_ok())
        record = self.placed('pr-bounds.example', None, None, run_remote=spy,
                             bounds=dict(self.GIVEN))
        self.assertTrue(record['ok'], record)
        self.assertEqual(record['bounds'], self.GIVEN)
        (_, kwargs), = spy.calls
        self.assertEqual(
            {name: kwargs[name] for name in ('timeout', 'max_prompt_bytes', 'max_stdout_bytes',
                                             'max_stderr_bytes', 'max_entries', 'max_total_bytes',
                                             'max_file_bytes')},
            {'timeout': 77, 'max_prompt_bytes': 333, 'max_stdout_bytes': 4444,
             'max_stderr_bytes': 555, 'max_entries': 6, 'max_total_bytes': 7777,
             'max_file_bytes': 7777})

    def test_a_missing_limit_is_refused_before_anything_is_launched(self):
        for name in place_run.BOUND_KEYS:
            for kind in ('prepared', 'local'):
                with self.subTest(limit=name, executor=kind):
                    limits = dict(MAIN_BOUNDS)
                    del limits[name]
                    spy = _Spy(reply=_remote_ok())
                    if kind == 'prepared':
                        record = self.placed('pr-missing.example', None, None,
                                             run_remote=spy, bounds=limits)
                    else:
                        case = _LocalCase('setUp')
                        case.setUp()
                        self.addCleanup(case.doCleanups)
                        executor, request = case.local(_claude_runner(), run_route=spy,
                                                       bounds=limits)
                        record = place_run.run(request, executor)
                    self.assertEqual(record['code'], place_run.PLACE_RUN_BOUND_MISSING)
                    self.assertEqual(record['launch_state'], place_run.NOT_LAUNCHED)
                    self.assertEqual(spy.calls, [])

    def test_a_prompt_over_its_limit_is_refused_before_anything_is_launched(self):
        spy = _Spy(reply=_remote_ok())
        record = self.placed('pr-prompt.example', None, None, run_remote=spy,
                             bounds={**MAIN_BOUNDS, 'prompt_bytes': 4}, prompt='hello')
        self.assertEqual(record['code'], place_run.PLACE_RUN_PROMPT_TOO_LARGE)
        self.assertEqual(spy.calls, [])


class LocalBoundTests(_LocalCase):
    def test_each_limit_reaches_the_local_executor(self):
        runner = _claude_runner({'target.txt': b'after\n', 'other.txt': b'changed\n'})
        both = ('target.txt', 'other.txt')
        cases = {
            'wall_seconds': ({'wall_seconds': 77}, None, [77]),
            'changed_entries': ({'changed_entries': 1}, place_run.PLACE_RUN_CHANGED_ENTRIES_EXCEEDED,
                                None),
            'changed_bytes': ({'changed_bytes': 5}, place_run.PLACE_RUN_CHANGED_BYTES_EXCEEDED, None),
            'prompt_bytes': ({'prompt_bytes': 4}, place_run.PLACE_RUN_PROMPT_TOO_LARGE, []),
            # A smaller valid stream bound is held (A10); the runner's answer
            # is well under these values.
            'stdout_bytes': ({'stdout_bytes': 4444}, None, [MAIN_BOUNDS['wall_seconds']]),
            'stderr_bytes': ({'stderr_bytes': 555}, None, [MAIN_BOUNDS['wall_seconds']]),
        }
        for name, (change, code, calls) in cases.items():
            with self.subTest(limit=name):
                (self.d6 / 'target.txt').write_bytes(b'before\n')
                (self.d6 / 'other.txt').write_bytes(b'other\n')
                runner.calls.clear()
                limits = {**MAIN_BOUNDS, **change}
                executor, request = self.local(runner, write_paths=both, bounds=limits,
                                               timeout=limits['wall_seconds'])
                record = place_run.run(request, executor)
                self.assertEqual(record['code'], code or place_run.PLACE_RUN_ACCEPTED, record)
                if calls is not None:
                    self.assertEqual(runner.calls, calls)


def _fake_default_runner(stdout, seen):
    """Stands in for the local entry's own runner and records the stream bounds it gets."""

    def runner(argv, cwd, env, timeout, **kwargs):
        seen.append({key: kwargs[key] for key in ('max_stdout_bytes', 'max_stderr_bytes')
                     if key in kwargs})
        return 0, stdout, b''

    runner.last_cleanup_status = 'CONFIRMED'
    return runner


class LocalStreamBoundTests(_LocalCase):
    """A10: the local executor holds a run to the stream bounds given."""

    LINE = _claude_runner()(None, None, None, 1)[1]

    def _placed(self, **change):
        seen = []
        runner = _fake_default_runner(self.LINE, seen)
        with mock.patch.object(routes_base, '_default_runner', runner):
            executor, request = self.local(None, bounds={**MAIN_BOUNDS, **change})
            record = place_run.run(request, executor)
        return record, seen

    def test_a_smaller_stream_bound_is_the_bound_the_run_is_held_to(self):
        record, seen = self._placed(stdout_bytes=4444, stderr_bytes=555)
        self.assertTrue(record['ok'], record)
        self.assertEqual(seen, [{'max_stdout_bytes': 4444, 'max_stderr_bytes': 555}])
        # An answer longer than the bound refuses the run.
        small = len(self.LINE) - 1
        record, seen = self._placed(stdout_bytes=small)
        self.assertFalse(record['ok'])
        self.assertEqual(record['code'], 'CLAUDE_RUNNER_RESULT_INVALID')
        self.assertEqual(seen, [{'max_stdout_bytes': small,
                                 'max_stderr_bytes': routes_base.MAX_STDERR_BYTES}])

    def test_the_local_runner_ends_a_stream_over_the_given_bound(self):
        argv = [sys.executable, '-I', '-c', 'import sys; sys.stdout.write("x" * 64)']
        code, out, err = routes_base._default_runner(argv, str(self.d6), {}, 60,
                                                     max_stdout_bytes=64)
        self.assertEqual((code, out), (0, b'x' * 64))
        with self.assertRaises(routes_base.RouteError) as ctx:
            routes_base._default_runner(argv, str(self.d6), {}, 60, max_stdout_bytes=63)
        self.assertEqual(ctx.exception.code, 'ROUTE_OUTPUT_TOO_LARGE')

    def test_a_larger_stream_bound_is_refused_before_launch(self):
        for change in ({'stdout_bytes': routes_base.MAX_STDOUT_BYTES + 1},
                       {'stderr_bytes': routes_base.MAX_STDERR_BYTES + 1}):
            with self.subTest(change=change):
                record, seen = self._placed(**change)
                self.assertEqual(record['code'], place_run.PLACE_RUN_BOUND_UNSUPPORTED)
                self.assertEqual(record['launch_state'], place_run.NOT_LAUNCHED)
                self.assertEqual(seen, [])

    def test_the_local_entry_without_a_value_keeps_mains_bounds(self):
        seen = []
        runner = _fake_default_runner(self.LINE, seen)
        with mock.patch.object(routes_base, '_default_runner', runner):
            result = routes_base.run_route(
                ClaudeRoute({'executable': '/local/bin/claude'}), self.route_request(),
                gate=lambda: True, boundary=_FakeBoundary(), snapshot=_tree_snapshot)
        self.assertEqual(result.summary, 'local ok')
        # No bound is passed, so the runner keeps its own defaults: main's maxima.
        self.assertEqual(seen, [{}])
        defaults = inspect.signature(routes_base._default_runner).parameters
        self.assertEqual((defaults['max_stdout_bytes'].default, defaults['max_stderr_bytes'].default),
                         (routes_base.MAX_STDOUT_BYTES, routes_base.MAX_STDERR_BYTES))

    def test_the_local_entry_refuses_a_bound_over_its_maximum_before_the_gate(self):
        gate = mock.Mock(return_value=True)
        with self.assertRaises(routes_base.RouteError) as ctx:
            routes_base.run_route(
                ClaudeRoute({'executable': '/local/bin/claude'}), self.route_request(),
                gate=gate, boundary=_FakeBoundary(), snapshot=_tree_snapshot,
                max_stdout_bytes=routes_base.MAX_STDOUT_BYTES + 1)
        self.assertEqual(ctx.exception.code, 'CLAUDE_REQUEST_INVALID')
        gate.assert_not_called()


class HistoryTests(_PreparedCase):
    """A6: history none writes nothing; extract writes outside the write list."""

    def test_history_none_writes_nothing_on_either_executor(self):
        transport = launch._DirTransport(make_dir=False)
        record = self.placed(self._fresh_host('pr-none.example'),
                             launch._crafted(LAUNCHED_FRAMES), transport)
        self.assertTrue(record['ok'], record)
        self.assertEqual(transport.ops, ['prepare', 'collect', 'remove'])
        self.assertEqual(record['history'], place_run_history.HISTORY_NONE)
        self.assertNotIn('history_extract', record)

        case = _LocalCase('setUp')
        case.setUp()
        self.addCleanup(case.doCleanups)
        with mock.patch.object(place_run_history, 'make_extract') as make, \
                mock.patch.object(place_run_history, 'write_private') as write:
            executor, request = case.local(_claude_runner({'target.txt': b'after\n'}))
            local = place_run.run(request, executor)
        self.assertTrue(local['ok'], local)
        make.assert_not_called()
        write.assert_not_called()
        self.assertEqual(local['history'], place_run_history.HISTORY_NONE)
        self.assertNotIn('history_extract', local)

    def test_extract_is_written_into_the_run_directory_outside_the_write_list(self):
        base, head = _git_d6(self.d6)
        transport = _HistoryDirTransport()
        executor = place_run.PreparedExecutor(
            host_entry=launch._host_entry(self._fresh_host('pr-extract.example')),
            account_name='acct-alpha', run_fn=self.run_fn, dir_transport=transport,
            process_transport=launch._crafted(LAUNCHED_FRAMES))
        request = place_run.RunRequest(
            role='claude-developer', route='claude', d6_root=self.d6, head_sha=head, ref='main',
            write_paths=(), bounds=dict(MAIN_BOUNDS), history='extract', base_sha=base,
            max_history_bytes=200)
        record = place_run.run(request, executor)
        self.assertTrue(record['ok'], record)
        self.assertEqual(transport.ops, ['prepare', 'history', 'collect', 'remove'])
        # A9: the arguments built for the place hold no part of the extract.
        self.assertEqual(transport.history_words,
                         ['history', str(MAIN_BOUNDS['wall_seconds']), '/tmp',
                          transport.directory])
        written = transport.history
        argv_text = ' '.join(transport.history_argv)
        for data in written.values():
            self.assertNotIn(base64.b64encode(data).decode('ascii'), argv_text)
        self.assertLessEqual(sum(map(len, written.values())), 200)
        self.assertIn(b'add a line', written['log'])
        self.assertIn(b'+new line', written['diff'])
        self.assertEqual(record['history'], 'extract')
        self.assertEqual(record['history_extract']['location'], rdr.HISTORY_DIR)
        self.assertEqual(record['history_extract']['bytes'], sum(map(len, written.values())))
        self.assertFalse((self.d6 / rdr.HISTORY_DIR).exists())
        self.assertNotIn('git_metadata_readable', record)

    def test_extract_is_written_into_a_private_state_directory_for_a_local_run(self):
        case = _LocalCase('setUp')
        case.setUp()
        self.addCleanup(case.doCleanups)
        shutil.rmtree(case.d6)
        case.d6.mkdir()
        base, head = _git_d6(case.d6)
        seen = {}

        def run_route(route, route_request, **kwargs):
            folder = place_run.LocalExecutor.history_location(executor)
            seen['folder'] = folder
            seen['inside_d6'] = Path(folder).resolve().is_relative_to(case.d6)
            seen['mode'] = stat.S_IMODE(os.stat(folder).st_mode)
            seen['files'] = {name: (Path(folder) / name).read_bytes() for name in ('log', 'diff')}
            kwargs['on_launch']()
            return mock.Mock(cleanup_status='CONFIRMED')

        executor = place_run.LocalExecutor(
            route=ClaudeRoute({'executable': '/local/bin/claude'}),
            route_request={**case.route_request(()), 'expected_head': head,
                           'expected_branch': 'main'},
            gate=lambda: True, boundary=_FakeBoundary(), snapshot=_tree_snapshot,
            run_route=run_route)
        request = place_run.RunRequest(
            role='claude-developer', route='claude', d6_root=str(case.d6), head_sha=head,
            ref='main', write_paths=(), bounds=dict(MAIN_BOUNDS), prompt='hello',
            history='extract', base_sha=base, max_history_bytes=150)
        record = place_run.run(request, executor)
        self.assertTrue(record['ok'], record)
        self.assertFalse(seen['inside_d6'])
        self.assertEqual(seen['mode'], 0o500)
        self.assertLessEqual(sum(map(len, seen['files'].values())), 150)
        self.assertIn(b'add a line', seen['files']['log'])
        self.assertEqual(record['history'], 'extract')
        self.assertEqual(record['history_extract']['bytes'], sum(map(len, seen['files'].values())))
        self.assertTrue(record['git_metadata_readable'])
        self.assertTrue(record['history_removed'])
        self.assertFalse(os.path.lexists(seen['folder']))


class _HistoryDirTransport(launch._DirTransport):
    """The scripted run directory that keeps the history extract and returns it unchanged."""

    def __init__(self):
        super().__init__(make_dir=False)
        self.history = None

    def __call__(self, argv, script, timeout):
        words = list(argv)[list(argv).index('python3') + 5:]
        if words[0] == 'prepare':
            # The commit is the run's own head, not the scripted default.
            self.ops.append('prepare')
            self.directory = words[3]
            payload = {'ok': True, 'directory': words[3], 'commit': words[5]}
        elif words[0] == 'history':
            self.ops.append('history')
            self.history_argv = list(argv)
            self.history_words = words
            # The extract comes inside the program text on standard input.
            line = script.split('\n', 1)[0]
            found = re.fullmatch(r'HISTORY_INPUT=\("(d[A-Za-z0-9+/=]*)","(d[A-Za-z0-9+/=]*)",\)',
                                 line)
            self.history = {name: base64.b64decode(word[1:])
                            for name, word in zip(rdr.HISTORY_FILES, found.groups())}
            payload = {'ok': True, 'history': rdr.HISTORY_DIR}
        elif words[0] == 'collect' and self.history is not None:
            self.ops.append('collect')
            payload = {'ok': True, 'entries': [
                {'path': f'{rdr.HISTORY_DIR}/{name}', 'status': 'added', 'kind': 'file',
                 'size': len(data), 'executable': False,
                 'content_b64': base64.b64encode(data).decode('ascii')}
                for name, data in self.history.items()]}
        else:
            return super().__call__(argv, script, timeout)
        return subprocess.CompletedProcess(list(argv), 0, json.dumps(payload).encode(), b'')


class CallerTests(unittest.TestCase):
    def test_exact_place_run_users(self):
        users = sorted(
            path.relative_to(_PACKAGE).as_posix() for path in _PACKAGE.rglob('*.py')
            if path.name not in ('place_run.py', 'place_run_history.py') and
            re.search(r'\bplace_run\b', path.read_text(encoding='utf-8')))
        self.assertEqual(users, ['developer_routes/claude.py', 'high_debug.py',
                                 'opencode_direct_developer.py', 'review_dispatch.py',
                                 'task_submission_cli.py'])


if __name__ == '__main__':
    unittest.main()
