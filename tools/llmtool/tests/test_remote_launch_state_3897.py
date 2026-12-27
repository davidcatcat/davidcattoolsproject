"""Tests for #3897: remote run launch state and host-side sandbox confinement.

Launch state: every ``run_remote_developer`` result names ``launch_state``
(LAUNCHED, NOT_LAUNCHED or UNCERTAIN); NOT_LAUNCHED only when provable.

Confinement: the host script runs the CLI only inside the host sandbox tool,
with a fixed bind plan, a pre-launch probe and refusals. The host script runs
locally here; the sandbox tool is a recording stand-in that skips the sandbox
options and runs the command after "--", so the built command is pinned
exactly. One test uses the real tool when the host has a working one.
"""

from __future__ import annotations

import base64
import functools
import json
import os
import pwd
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from llmtool import remote_developer_run as rdr
from llmtool import remote_run_process as rrp
from llmtool.developer_routes.base import RouteError

SHA = 'b' * 40
REF = 'refs/heads/task-branch'
STARTED = b'LLMTOOL_RUN_V1:STARTED\n'

EXPECTED_FLAGS = [
    '--unshare-user', '--unshare-ipc', '--unshare-pid', '--unshare-uts',
    '--unshare-cgroup-try', '--die-with-parent', '--new-session',
]
EXPECTED_SYSTEM_RO = ['/usr', '/bin', '/sbin', '/lib', '/lib32', '/lib64', '/etc', '/run/systemd/resolve']

_STANDIN_SANDBOX_TAIL = (
    'args = sys.argv[1:]\n'
    'cwd = None\n'
    'i = 0\n'
    'while i < len(args):\n'
    '    a = args[i]\n'
    '    if a == "--":\n'
    '        i += 1\n'
    '        break\n'
    '    if a == "--chdir":\n'
    '        cwd = args[i + 1]\n'
    '    if a in ("--proc", "--dev", "--tmpfs", "--chdir"):\n'
    '        i += 2\n'
    '    elif a in ("--ro-bind", "--ro-bind-try", "--bind", "--bind-try"):\n'
    '        i += 3\n'
    '    else:\n'
    '        i += 1\n'
    'else:\n'
    '    sys.exit(125)\n'
    'cmd = args[i:]\n'
    'if not cmd:\n'
    '    sys.exit(125)\n'
    'if cwd is not None:\n'
    '    os.chdir(cwd)\n'
    'os.execv(cmd[0], cmd)\n'
)


_PROBE_COMMANDS = ('/usr/bin/true', '/bin/true')
_LAUNCH_INTERPRETERS = ('/usr/bin/python3', '/bin/python3')


def _make_sandbox_tool(directory: Path, *, log_path: Path | None = None,
                       watch_path: Path | None = None, exit_code: int | None = None,
                       fail_run: bool = False, drop_status_fd: bool = False,
                       status_bytes: bytes | None = None) -> Path:
    """A stand-in sandbox tool that records each call and then runs the command.

    ``fail_run``: the probe passes, but the real run fails as a sandbox setup
    failure would (exit 1 before running the command). ``drop_status_fd``: the
    probe passes, but the real run closes every inherited extra descriptor
    before running the command, so the launch step cannot report readiness.
    ``status_bytes``: the probe passes, but the real run writes exactly these
    bytes to the launch step's status descriptor and exits 0 without running
    the command (a launch step that stopped at that point).
    """
    lines = ['import json, os, sys']
    if log_path is not None:
        watch = 'None' if watch_path is None else f'os.path.exists({str(watch_path)!r})'
        lines.append(
            f'with open({str(log_path)!r}, "a", encoding="utf-8") as fh:\n'
            f'    fh.write(json.dumps({{"argv": sys.argv, "watch_exists": {watch}}}) + "\\n")'
        )
    if exit_code is not None:
        lines.append(f'sys.exit({exit_code})')
    if fail_run:
        lines.append(f'if {rrp.SANDBOX_PROBE_STEP!r} not in sys.argv:\n    sys.exit(1)')
    if drop_status_fd:
        lines.append(
            f'if {rrp.SANDBOX_PROBE_STEP!r} not in sys.argv:\n'
            '    os.closerange(3, 256)'
        )
    if status_bytes is not None:
        lines.append(
            f'if {rrp.SANDBOX_PROBE_STEP!r} not in sys.argv:\n'
            '    _cmd = sys.argv[sys.argv.index("--") + 1:]\n'
            f'    os.write(int(_cmd[5]), {status_bytes!r})\n'
            '    sys.exit(0)'
        )
    tool = directory / 'bwrap'
    tool.write_text(f'#!{sys.executable} -IS\n' + '\n'.join(lines) + '\n' + _STANDIN_SANDBOX_TAIL,
                    encoding='utf-8')
    tool.chmod(0o755)
    return tool


def _read_log(log_path: Path) -> list[dict]:
    if not log_path.exists():
        return []
    return [json.loads(line) for line in log_path.read_text(encoding='utf-8').splitlines() if line]


def _make_cli(directory: Path, name: str, marker: Path) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    cli = directory / name
    cli.write_text(
        f'#!{sys.executable}\n'
        'import json, os, sys\n'
        f'open({str(marker)!r}, "w", encoding="utf-8").write(json.dumps({{"cwd": os.getcwd()}}))\n'
        'sys.stdout.buffer.write(b"ok\\n")\n',
        encoding='utf-8',
    )
    cli.chmod(0o755)
    return cli


_KEEP_HOME = object()


def _run_host_script_locally(argv, script, timeout, *, pw_dir=_KEEP_HOME, env_home=_KEEP_HOME):
    """Run the host script with this Python; on non-Linux, stand in for Linux and prctl.

    ``pw_dir``: None makes the account lookup fail; a string makes it name
    that home. ``env_home``: None removes HOME; a string sets it.
    """
    with tempfile.TemporaryDirectory() as site_tmp:
        env = dict(os.environ)
        site_text = ''
        if pw_dir is not _KEEP_HOME:
            site_text += 'import os, pwd\n'
            if pw_dir is None:
                site_text += (
                    'def _llmtool_getpwuid(_uid):\n'
                    '    raise KeyError("no account entry")\n'
                )
            else:
                site_text += (
                    'def _llmtool_getpwuid(uid):\n'
                    '    return pwd.struct_passwd(("llmtool-test", "x", uid, os.getgid(), "", '
                    f'{pw_dir!r}, "/bin/sh"))\n'
                )
            site_text += 'pwd.getpwuid = _llmtool_getpwuid\n'
        if env_home is None:
            env.pop('HOME', None)
        elif env_home is not _KEEP_HOME:
            env['HOME'] = env_home
        if not sys.platform.startswith('linux'):
            site_text += (
                'import ctypes, sys\n'
                'sys.platform = "linux"\n'
                '_orig_cdll = ctypes.CDLL\n'
                'class _FakeLibc:\n'
                '    def __init__(self, real):\n'
                '        self._real = real\n'
                '    def __getattr__(self, name):\n'
                '        return getattr(self._real, name)\n'
                '    def prctl(self, *_args):\n'
                '        return 0\n'
                'def _patched_cdll(name, *args, **kwargs):\n'
                '    if name is None:\n'
                '        return _FakeLibc(_orig_cdll(name, *args, **kwargs))\n'
                '    return _orig_cdll(name, *args, **kwargs)\n'
                'ctypes.CDLL = _patched_cdll\n'
                'import builtins, io\n'
                '_orig_open = builtins.open\n'
                'def _patched_open(file, *args, **kwargs):\n'
                '    if file == "/proc/sys/kernel/random/boot_id":\n'
                '        return io.StringIO("boot-standin-1\\n")\n'
                '    return _orig_open(file, *args, **kwargs)\n'
                'builtins.open = _patched_open\n'
            )
        if site_text:
            (Path(site_tmp) / 'sitecustomize.py').write_text(site_text, encoding='utf-8')
            existing = env.get('PYTHONPATH', '')
            env['PYTHONPATH'] = f'{site_tmp}{os.pathsep}{existing}' if existing else site_tmp
        proc = subprocess.run(
            [sys.executable, '-'],
            input=script.encode('utf-8'),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=env,
            timeout=timeout,
            check=False,
        )
        return subprocess.CompletedProcess(list(argv), proc.returncode, proc.stdout, proc.stderr)


def _login_home() -> str | None:
    """The login home the host script uses here, or None when it is unknown or '/'."""
    try:
        home = pwd.getpwuid(os.getuid()).pw_dir
    except KeyError:
        home = None
    if type(home) is not str or not home.startswith('/'):
        home = os.environ.get('HOME')
    if type(home) is not str or not home.startswith('/'):
        return None
    home = os.path.realpath(home)
    if home == '/' or rrp._ABS_POSIX_PATH_RE.fullmatch(home) is None:
        return None
    return home


def _within(path: str, top: str) -> bool:
    if top == '/':
        return True
    return path == top or path.startswith(top + '/')


def _split_sandbox_argv(argv: list[str]):
    """Return (options, binds, command) of one recorded sandbox tool call."""
    args = argv[1:]
    sep = args.index('--')
    options, command = args[:sep], args[sep + 1:]
    binds = []
    i = 0
    while i < len(options):
        opt = options[i]
        if opt in ('--ro-bind', '--ro-bind-try', '--bind', '--bind-try'):
            binds.append((opt, options[i + 1], options[i + 2]))
            i += 3
        elif opt in ('--proc', '--dev', '--tmpfs', '--chdir'):
            i += 2
        else:
            i += 1
    return options, binds, command


def _assert_launch_step(test: unittest.TestCase, command: list[str], cli_argv: list[str], *,
                        config_dir: str | None) -> None:
    """The sandboxed command is the system-Python launch step, then the CLI exactly."""
    test.assertIn(command[0], _LAUNCH_INTERPRETERS)
    test.assertEqual(command[1:4], ['-I', '-S', '-c'])
    step = command[4]
    test.assertEqual(step, rrp.SANDBOX_LAUNCH_STEP)
    test.assertIn("os.write(fd, b'R')", step)
    test.assertIn('os.execve(argv[0], argv, env)', step)
    # The ready byte is written before the forked child execs the CLI, and
    # the launch report follows only from the child's exec outcome.
    test.assertLess(step.index("os.write(fd, b'R')"), step.index('os.fork()'))
    test.assertLess(step.index('os.fork()'), step.index('os.execve('))
    test.assertLess(step.index('os.execve('), step.index('os.write(fd, report)'))
    test.assertTrue(command[5].isdigit())
    env = json.loads(command[6])
    test.assertTrue(set(env) <= set(rrp.FIXED_HOST_ENV_NAMES) | {'CLAUDE_CONFIG_DIR'})
    test.assertEqual(env.get('CLAUDE_CONFIG_DIR'), config_dir)
    test.assertEqual(command[7:], cli_argv)


class _DirTransport:
    """Scripted run-directory host program: prepare makes the directory locally."""

    def __init__(self, *, make_dir: bool = True):
        self.make_dir = make_dir
        self.directory: str | None = None
        self.ops: list[str] = []

    def __call__(self, argv, _script, _timeout):
        words = list(argv)[list(argv).index('python3') + 5:]
        op = words[0]
        self.ops.append(op)
        if op == 'prepare':
            self.directory = words[3]
            if self.make_dir:
                Path(self.directory).mkdir(parents=True, exist_ok=True)
            payload = {'ok': True, 'directory': self.directory, 'commit': SHA}
        elif op == 'collect':
            payload = {'ok': True, 'entries': []}
        elif op == 'remove':
            if self.make_dir and self.directory is not None:
                shutil.rmtree(Path(self.directory).parent, ignore_errors=True)
            payload = {'ok': True, 'state': 'REMOVED'}
        else:
            raise AssertionError(f'unexpected dir op {op}')
        return subprocess.CompletedProcess(list(argv), 0, json.dumps(payload).encode('utf-8'), b'')


def _host_entry(host: str, **overrides):
    entry = {
        'host': host,
        'user': 'runner',
        'repo_path': '/srv/repo',
        'executable': '/usr/local/bin/claude',
        'config_dirs': {'acct-alpha': '/srv/claude/alpha'},
    }
    entry.update(overrides)
    return entry


def _crafted(frames: bytes):
    calls = []

    def transport(argv, script, timeout):
        calls.append(script)
        return subprocess.CompletedProcess(list(argv), 0, frames, b'')

    transport.calls = calls
    return transport


def _runner(transport, **overrides):
    kwargs = {
        'host': 'host.example',
        'user': 'runner',
        'remote_executable': '/usr/local/bin/claude',
        'remote_dir': '/srv/work',
        'expected_executable': '/local/claude',
        'transport': transport,
    }
    kwargs.update(overrides)
    return rrp.build_remote_runner(**kwargs)


class _HoldCleanupMixin:
    def _fresh_host(self, host: str) -> str:
        hold_path = rdr._host_hold_path(host.casefold())
        hold_path.unlink(missing_ok=True)
        self.addCleanup(lambda: hold_path.unlink(missing_ok=True))
        return host


class RunnerLaunchStateTests(unittest.TestCase):
    """The runner names the launch state each call proves."""

    def test_spawn_frame_means_launched(self):
        runner = _runner(_crafted(STARTED + b'B boot-1\nS\nO 2\nokE 0\nX 0\n'))
        code, out, _err = runner(['/local/claude', '-p'], '/local/d6', {}, 10)
        self.assertEqual((code, out), (0, b'ok'))
        self.assertEqual(runner.last_launch_state, rrp.LAUNCH_STATE_LAUNCHED)

    def test_spawn_frame_then_lost_stream_is_launched(self):
        def lost(argv, _s, _t):
            raise subprocess.TimeoutExpired(cmd=list(argv), timeout=1, output=STARTED + b'B boot-1\nS\n')

        runner = _runner(lost)
        with self.assertRaises(RouteError) as ctx:
            runner(['/local/claude'], '/local/d6', {}, 10)
        self.assertEqual(ctx.exception.code, rrp.REMOTE_CONNECTION_LOST)
        self.assertEqual(runner.last_launch_state, rrp.LAUNCH_STATE_LAUNCHED)

    def test_not_spawned_frame_means_not_launched(self):
        runner = _runner(_crafted(STARTED + b'N\nE 4\nfailX 127\n'))
        code, _out, err = runner(['/local/claude'], '/local/d6', {}, 10)
        self.assertEqual((code, err), (127, b'fail'))
        self.assertEqual(runner.last_launch_state, rrp.LAUNCH_STATE_NOT_LAUNCHED)

    def test_every_host_refusal_means_not_launched(self):
        cases = {
            b'R HOST_UNSUPPORTED': rrp.REMOTE_HOST_UNSUPPORTED,
            b'R SUBREAPER_FAILED': rrp.REMOTE_SUBREAPER_FAILED,
            b'R DIRECTORY_MISSING': rrp.REMOTE_DIRECTORY_MISSING,
            b'R LAUNCH_DECISION_EXISTS': rrp.REMOTE_LAUNCH_DECISION_EXISTS,
            b'R BOOT_ID_UNAVAILABLE': rrp.REMOTE_CONNECTION_FAILED,
            b'R LAUNCH_RECORD_FAILED': rrp.REMOTE_CONNECTION_FAILED,
            b'R SANDBOX_UNAVAILABLE': rrp.REMOTE_SANDBOX_UNAVAILABLE,
            b'R SANDBOX_REFUSED': rrp.REMOTE_SANDBOX_REFUSED,
        }
        for frame, code in cases.items():
            with self.subTest(frame=frame):
                runner = _runner(_crafted(STARTED + frame + b'\n'))
                with self.assertRaises(RouteError) as ctx:
                    runner(['/local/claude'], '/local/d6', {}, 10)
                self.assertEqual(ctx.exception.code, code)
                self.assertEqual(runner.last_launch_state, rrp.LAUNCH_STATE_NOT_LAUNCHED)
                self.assertEqual(runner.last_cleanup_status, 'CONFIRMED')

    def test_prelaunch_deadline_frame_means_not_launched(self):
        runner = _runner(_crafted(STARTED + b'N\nT 1\n'))
        with self.assertRaises(TimeoutError):
            runner(['/local/claude'], '/local/d6', {}, 10)
        self.assertEqual(runner.last_launch_state, rrp.LAUNCH_STATE_NOT_LAUNCHED)

    def test_refused_before_transport_means_not_launched(self):
        transport = _crafted(STARTED + b'S\nX 0\n')
        runner = _runner(transport)
        with self.assertRaises(RouteError):
            runner(['/other/claude'], '/local/d6', {}, 10)
        self.assertEqual(transport.calls, [])
        self.assertEqual(runner.last_launch_state, rrp.LAUNCH_STATE_NOT_LAUNCHED)

    def test_unproven_outcomes_are_uncertain_never_not_launched(self):
        def refused_connection(_argv, _s, _t):
            raise ConnectionError('refused')

        def timeout_without_output(argv, _s, _t):
            raise subprocess.TimeoutExpired(cmd=list(argv), timeout=1, output=b'')

        def timeout_after_start(argv, _s, _t):
            raise subprocess.TimeoutExpired(cmd=list(argv), timeout=1, output=STARTED + b'B boot-1\n')

        cases = {
            'connection_error': refused_connection,
            'timeout_no_output': timeout_without_output,
            'timeout_after_start_frame': timeout_after_start,
            'no_start_header': _crafted(b'garbage\n'),
            'cut_before_spawn_frame': _crafted(STARTED + b'B boot-1\n'),
            'exit_without_spawn_frame': _crafted(STARTED + b'O 2\nokX 0\n'),
            'non_bytes_stdout': lambda argv, _s, _t: subprocess.CompletedProcess(list(argv), 0, 'text', b''),
        }
        for name, transport in cases.items():
            with self.subTest(case=name):
                runner = _runner(transport)
                try:
                    runner(['/local/claude'], '/local/d6', {}, 10)
                except (RouteError, TimeoutError):
                    pass
                self.assertEqual(runner.last_launch_state, rrp.LAUNCH_STATE_UNCERTAIN)

    def test_contradictory_frames_are_refused_and_keep_spawn(self):
        for frames in (STARTED + b'S\nN\nX 0\n', STARTED + b'S\nS\nX 0\n',
                       STARTED + b'S\nR SANDBOX_REFUSED\n'):
            with self.subTest(frames=frames):
                runner = _runner(_crafted(frames))
                with self.assertRaises(RouteError) as ctx:
                    runner(['/local/claude'], '/local/d6', {}, 10)
                self.assertEqual(ctx.exception.code, rrp.REMOTE_CONNECTION_LOST)
                self.assertEqual(runner.last_launch_state, rrp.LAUNCH_STATE_LAUNCHED)

    def test_spawn_frame_after_not_spawned_frame_is_launched(self):
        # The later spawn frame contradicts the earlier "started nothing":
        # the CLI may have started, so this is never NOT_LAUNCHED.
        runner = _runner(_crafted(STARTED + b'N\nS\nX 0\n'))
        with self.assertRaises(RouteError) as ctx:
            runner(['/local/claude'], '/local/d6', {}, 10)
        self.assertEqual(ctx.exception.code, rrp.REMOTE_CONNECTION_LOST)
        self.assertEqual(runner.last_launch_state, rrp.LAUNCH_STATE_LAUNCHED)

    def test_contradictory_not_spawned_evidence_is_uncertain(self):
        cases = {
            'output_after_not_spawned': STARTED + b'N\nO 2\nokX 0\n',
            'cleanup_unconfirmed_after_not_spawned': STARTED + b'N\nT 0\n',
            'output_limit_after_not_spawned': STARTED + b'N\nL stdout 1\n',
            'refusal_after_not_spawned': STARTED + b'N\nR SANDBOX_UNAVAILABLE\n',
            'repeated_not_spawned': STARTED + b'N\nN\nX 127\n',
            'boot_frame_after_not_spawned': STARTED + b'N\nB boot-1\nX 127\n',
            'frames_after_closing_deadline_frame': STARTED + b'N\nT 1\nX 0\n',
            'cut_after_not_spawned': STARTED + b'N\n',
            'cut_after_not_spawned_message': STARTED + b'N\nE 4\nfail',
        }
        for name, frames in cases.items():
            with self.subTest(case=name):
                runner = _runner(_crafted(frames))
                with self.assertRaises((RouteError, TimeoutError)):
                    runner(['/local/claude'], '/local/d6', {}, 10)
                self.assertEqual(runner.last_launch_state, rrp.LAUNCH_STATE_UNCERTAIN)

    def test_contradictory_not_spawned_in_partial_output_is_uncertain(self):
        def lost(argv, _s, _t):
            raise subprocess.TimeoutExpired(cmd=list(argv), timeout=1, output=STARTED + b'N\nO 2\nok')

        runner = _runner(lost)
        with self.assertRaises((RouteError, TimeoutError)):
            runner(['/local/claude'], '/local/d6', {}, 10)
        self.assertEqual(runner.last_launch_state, rrp.LAUNCH_STATE_UNCERTAIN)

    def test_refusal_followed_by_spawn_frame_is_launched_not_refused(self):
        # Review F2: the whole stream is checked before a refusal counts. A
        # later spawn frame contradicts it, and the CLI may have started.
        for frames in (STARTED + b'R SANDBOX_UNAVAILABLE\nS\n',
                       STARTED + b'B boot-1\nR SANDBOX_UNAVAILABLE\nS\nO 2\nokX 0\n',
                       STARTED + b'R SANDBOX_REFUSED\nS\nX 0\n'):
            with self.subTest(frames=frames):
                runner = _runner(_crafted(frames))
                with self.assertRaises(RouteError) as ctx:
                    runner(['/local/claude'], '/local/d6', {}, 10)
                self.assertEqual(ctx.exception.code, rrp.REMOTE_CONNECTION_LOST)
                self.assertEqual(runner.last_launch_state, rrp.LAUNCH_STATE_LAUNCHED)

    def test_refusal_followed_by_spawn_frame_in_partial_output_is_launched(self):
        def lost(argv, _s, _t):
            raise subprocess.TimeoutExpired(
                cmd=list(argv), timeout=1, output=STARTED + b'R SANDBOX_UNAVAILABLE\nS\n')

        runner = _runner(lost)
        with self.assertRaises((RouteError, TimeoutError)):
            runner(['/local/claude'], '/local/d6', {}, 10)
        self.assertEqual(runner.last_launch_state, rrp.LAUNCH_STATE_LAUNCHED)

    def test_refusal_not_last_or_after_output_is_uncertain(self):
        cases = {
            'exit_after_refusal': STARTED + b'R SANDBOX_UNAVAILABLE\nX 0\n',
            'output_after_refusal': STARTED + b'R SANDBOX_UNAVAILABLE\nO 2\nok',
            'second_refusal': STARTED + b'R SANDBOX_UNAVAILABLE\nR SANDBOX_REFUSED\n',
            'not_spawned_after_refusal': STARTED + b'R SANDBOX_UNAVAILABLE\nN\nX 127\n',
            'boot_frame_after_refusal': STARTED + b'R SANDBOX_UNAVAILABLE\nB boot-1\n',
            'deadline_after_refusal': STARTED + b'R SANDBOX_UNAVAILABLE\nT 1\n',
            'cut_frame_after_refusal': STARTED + b'R SANDBOX_UNAVAILABLE\nS',
            'refusal_after_output': STARTED + b'O 2\nokR SANDBOX_UNAVAILABLE\n',
            'refusal_after_stderr': STARTED + b'E 2\nnoR SANDBOX_UNAVAILABLE\n',
            'not_spawned_after_output': STARTED + b'O 2\nokN\nX 127\n',
        }
        for name, frames in cases.items():
            with self.subTest(case=name):
                runner = _runner(_crafted(frames))
                with self.assertRaises((RouteError, TimeoutError)) as ctx:
                    runner(['/local/claude'], '/local/d6', {}, 10)
                if isinstance(ctx.exception, RouteError):
                    self.assertNotIn(ctx.exception.code, (rrp.REMOTE_SANDBOX_UNAVAILABLE, rrp.REMOTE_SANDBOX_REFUSED))
                self.assertEqual(runner.last_launch_state, rrp.LAUNCH_STATE_UNCERTAIN)

    def test_refusal_in_partial_output_followed_by_more_frames_is_uncertain(self):
        def lost(argv, _s, _t):
            raise subprocess.TimeoutExpired(
                cmd=list(argv), timeout=1, output=STARTED + b'R SANDBOX_UNAVAILABLE\nX 0\n')

        runner = _runner(lost)
        with self.assertRaises((RouteError, TimeoutError)):
            runner(['/local/claude'], '/local/d6', {}, 10)
        self.assertEqual(runner.last_launch_state, rrp.LAUNCH_STATE_UNCERTAIN)

    def test_refusal_as_complete_last_frame_is_not_launched(self):
        for frames in (STARTED + b'R SANDBOX_UNAVAILABLE\n', STARTED + b'B boot-1\nR SANDBOX_UNAVAILABLE\n'):
            with self.subTest(frames=frames):
                runner = _runner(_crafted(frames))
                with self.assertRaises(RouteError) as ctx:
                    runner(['/local/claude'], '/local/d6', {}, 10)
                self.assertEqual(ctx.exception.code, rrp.REMOTE_SANDBOX_UNAVAILABLE)
                self.assertEqual(runner.last_launch_state, rrp.LAUNCH_STATE_NOT_LAUNCHED)


class LaunchStepTests(unittest.TestCase):
    """The launch step reports the CLI exec outcome, not just sandbox readiness (review F1)."""

    def _run_step(self, cli: Path, *, umask: int = -1):
        # The umask is set in the child only; -1 keeps the one of this process.
        status_r, status_w = os.pipe()
        try:
            env = {'PATH': os.environ.get('PATH', '/usr/bin:/bin')}
            proc = subprocess.run(
                [sys.executable, '-I', '-S', '-c', rrp.SANDBOX_LAUNCH_STEP,
                 str(status_w), json.dumps(env), str(cli), 'arg-one'],
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                pass_fds=(status_w,),
                umask=umask,
                timeout=30,
                check=False,
            )
            os.close(status_w)
            status_w = None
            chunks = []
            while True:
                chunk = os.read(status_r, 64)
                if not chunk:
                    break
                chunks.append(chunk)
        finally:
            if status_w is not None:
                os.close(status_w)
            os.close(status_r)
        return proc, b''.join(chunks)

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)

    def test_successful_exec_reports_launched_and_keeps_exit_status(self):
        cli = self.tmp / 'cli'
        cli.write_text(
            f'#!{sys.executable}\n'
            'import sys\n'
            'sys.stdout.write(" ".join(sys.argv[1:]))\n'
            'sys.exit(3)\n',
            encoding='utf-8',
        )
        cli.chmod(0o755)
        proc, status = self._run_step(cli)
        self.assertEqual(status, b'RL')
        self.assertEqual(proc.returncode, 3)
        self.assertEqual(proc.stdout, b'arg-one')

    def test_cli_with_missing_interpreter_reports_exec_failure(self):
        marker = self.tmp / 'ran'
        cli = self.tmp / 'cli'
        cli.write_text(
            '#!/nonexistent-llmtool-interpreter/python3\n'
            f'open({str(marker)!r}, "w").write("ran")\n',
            encoding='utf-8',
        )
        cli.chmod(0o755)
        proc, status = self._run_step(cli)
        self.assertEqual(status, b'RE')
        self.assertEqual(proc.returncode, 127)
        self.assertFalse(marker.exists())

    def test_missing_cli_reports_exec_failure(self):
        proc, status = self._run_step(self.tmp / 'absent-cli')
        self.assertEqual(status, b'RE')
        self.assertEqual(proc.returncode, 127)

    def test_cli_ended_by_signal_ends_launch_step_by_the_same_signal(self):
        cli = self.tmp / 'cli'
        cli.write_text(
            f'#!{sys.executable}\n'
            'import os, signal\n'
            'os.kill(os.getpid(), signal.SIGTERM)\n',
            encoding='utf-8',
        )
        cli.chmod(0o755)
        proc, status = self._run_step(cli)
        self.assertEqual(status, b'RL')
        self.assertEqual(proc.returncode, -15)

    def _cli_umask(self, umask: int) -> bytes:
        cli = self.tmp / 'cli'
        cli.write_text(
            f'#!{sys.executable}\n'
            'import os, sys\n'
            'sys.stdout.write(format(os.umask(0o077), "03o"))\n',
            encoding='utf-8',
        )
        cli.chmod(0o755)
        proc, status = self._run_step(cli, umask=umask)
        self.assertEqual(status, b'RL')
        self.assertEqual(proc.returncode, 0)
        return proc.stdout

    def test_group_writable_umask_is_tightened_for_the_cli(self):
        self.assertEqual(self._cli_umask(0o002), b'022')

    def test_stricter_umask_is_kept_for_the_cli(self):
        self.assertEqual(self._cli_umask(0o077), b'077')


class RunResultLaunchStateTests(_HoldCleanupMixin, unittest.TestCase):
    """Every run_remote_developer result names its launch state."""

    def _run(self, host, process_transport, run_fn=None, **kwargs):
        d6 = Path(self._tmp) / 'd6'
        d6.mkdir(exist_ok=True)
        if run_fn is None:
            def run_fn(runner, _mapper):
                return runner(['/usr/local/bin/claude', '-p', 'hi'], str(d6), {}, 10)
        params = {
            'host_entry': _host_entry(host),
            'd6_root': d6,
            'head_sha': SHA,
            'ref': REF,
            'write_paths': (),
            'account_name': 'acct-alpha',
            'run_fn': run_fn,
            'dir_transport': _DirTransport(make_dir=False),
            'process_transport': process_transport,
        }
        params.update(kwargs)
        return rdr.run_remote_developer(**params)

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self._tmp = tmp.name

    def test_launched_run_reports_launched(self):
        host = self._fresh_host('ls-launched.example')
        res = self._run(host, _crafted(STARTED + b'B boot-1\nS\nO 3\nok\nE 0\nX 0\n'))
        self.assertTrue(res['ok'], res)
        self.assertEqual(res['launch_state'], rdr.LAUNCH_STATE_LAUNCHED)

    def test_launched_then_lost_reports_launched(self):
        host = self._fresh_host('ls-launched-lost.example')

        def lost(argv, script, _t):
            if script == rdr._HOST_CANCEL_CLAIM_SCRIPT:
                return subprocess.CompletedProcess(
                    list(argv), 0, b'{"boot_id":"boot-1","ok":true,"state":"LAUNCHED"}', b'')
            raise subprocess.TimeoutExpired(cmd=list(argv), timeout=1, output=STARTED + b'B boot-1\nS\n')

        res = self._run(host, lost)
        self.assertEqual(res['code'], rdr.REMOTE_PROCESS_CLEANUP_UNCONFIRMED)
        self.assertEqual(res['launch_state'], rdr.LAUNCH_STATE_LAUNCHED)

    def test_runs_that_reach_no_host_process_report_not_launched(self):
        host = self._fresh_host('ls-none.example')
        never = _crafted(STARTED + b'S\nX 0\n')
        results = {
            'invalid_host_entry': self._run(host, never, host_entry={'host': host}),
            'missing_account': self._run(host, never, account_name='acct-absent'),
            'invalid_argument': self._run(host, never, head_sha='nothex'),
            'run_fn_never_calls_runner': self._run(host, never, run_fn=lambda _r, _m: 'no call'),
            'prepare_failed': self._run(
                host, never,
                dir_transport=lambda argv, _s, _t: subprocess.CompletedProcess(list(argv), 1, b'', b'')),
        }
        self.assertEqual(never.calls, [])
        for name, res in results.items():
            with self.subTest(case=name):
                self.assertEqual(res['launch_state'], rdr.LAUNCH_STATE_NOT_LAUNCHED, res)
        self.assertTrue(results['run_fn_never_calls_runner']['ok'])

    def test_busy_and_held_hosts_report_not_launched(self):
        host = self._fresh_host('ls-busy.example')
        fd = rdr._acquire_host_lock(host.casefold())
        self.assertIsNotNone(fd)
        try:
            busy = self._run(host, _crafted(STARTED + b'S\nX 0\n'))
        finally:
            rdr._release_host_lock(host.casefold(), fd)
        self.assertEqual(busy['code'], rdr.REMOTE_HOST_BUSY)
        self.assertEqual(busy['launch_state'], rdr.LAUNCH_STATE_NOT_LAUNCHED)

        rdr._persist_host_hold(host.casefold(), {'host': host.casefold()})
        held = self._run(host, _crafted(STARTED + b'S\nX 0\n'))
        self.assertEqual(held['code'], rdr.REMOTE_HOST_HELD)
        self.assertEqual(held['launch_state'], rdr.LAUNCH_STATE_NOT_LAUNCHED)

    def test_host_refusal_reports_not_launched(self):
        host = self._fresh_host('ls-refused.example')
        res = self._run(host, _crafted(STARTED + b'B boot-1\nR SANDBOX_UNAVAILABLE\n'))
        self.assertEqual(res['code'], rrp.REMOTE_SANDBOX_UNAVAILABLE)
        self.assertTrue(res['process_cleanup_confirmed'])
        self.assertEqual(res['launch_state'], rdr.LAUNCH_STATE_NOT_LAUNCHED)
        self.assertFalse(rdr._host_hold_path(host.casefold()).exists())

    def test_hold_write_failure_before_transport_reports_not_launched(self):
        host = self._fresh_host('ls-hold-write.example')
        transport = _crafted(STARTED + b'S\nX 0\n')
        with mock.patch.object(rdr, '_persist_host_hold', side_effect=OSError('disk full')):
            res = self._run(host, transport)
        self.assertEqual(transport.calls, [])
        self.assertEqual(res['launch_state'], rdr.LAUNCH_STATE_NOT_LAUNCHED)

    def test_missing_launch_record_after_attempt_is_uncertain(self):
        # The launch step was attempted; the cancel claim then found no launch
        # record and created the cancel. That is not proof of a non-launch here.
        host = self._fresh_host('ls-missing-record.example')

        def fail_then_cancel(argv, script, _t):
            if script == rdr._HOST_CANCEL_CLAIM_SCRIPT:
                return subprocess.CompletedProcess(list(argv), 0, b'{"ok":true,"state":"CANCELLED"}', b'')
            raise ConnectionError('dropped')

        res = self._run(host, fail_then_cancel)
        self.assertEqual(res['code'], rrp.REMOTE_CONNECTION_FAILED)
        self.assertEqual(res['launch_state'], rdr.LAUNCH_STATE_UNCERTAIN)

    def test_unreadable_launch_record_after_attempt_is_uncertain(self):
        host = self._fresh_host('ls-unreadable-record.example')

        def fail_then_unreadable(argv, script, _t):
            if script == rdr._HOST_CANCEL_CLAIM_SCRIPT:
                return subprocess.CompletedProcess(
                    list(argv), 0, b'{"code":"LAUNCH_RECORD_UNREADABLE","ok":false}', b'')
            raise subprocess.TimeoutExpired(cmd=list(argv), timeout=1, output=STARTED + b'B boot-1\n')

        res = self._run(host, fail_then_unreadable)
        self.assertEqual(res['code'], rdr.REMOTE_PROCESS_CLEANUP_UNCONFIRMED)
        self.assertEqual(res['launch_state'], rdr.LAUNCH_STATE_UNCERTAIN)

    def test_launch_decision_record_without_spawn_frame_is_uncertain(self):
        host = self._fresh_host('ls-record-launch.example')

        def fail_then_launched_record(argv, script, _t):
            if script == rdr._HOST_CANCEL_CLAIM_SCRIPT:
                return subprocess.CompletedProcess(
                    list(argv), 0, b'{"boot_id":"boot-1","ok":true,"state":"LAUNCHED"}', b'')
            raise ConnectionError('dropped')

        res = self._run(host, fail_then_launched_record)
        self.assertEqual(res['code'], rdr.REMOTE_PROCESS_CLEANUP_UNCONFIRMED)
        self.assertEqual(res['launch_state'], rdr.LAUNCH_STATE_UNCERTAIN)

    def test_contradictory_frames_make_the_run_uncertain(self):
        host = self._fresh_host('ls-contradictory.example')

        def contradictory(argv, script, _t):
            if script == rdr._HOST_CANCEL_CLAIM_SCRIPT:
                return subprocess.CompletedProcess(list(argv), 0, b'{"ok":true,"state":"CANCELLED"}', b'')
            return subprocess.CompletedProcess(list(argv), 0, STARTED + b'B boot-1\nN\nO 2\nokX 0\n', b'')

        res = self._run(host, contradictory)
        self.assertFalse(res['ok'])
        self.assertEqual(res['launch_state'], rdr.LAUNCH_STATE_UNCERTAIN)

    def _fake_runner_build(self, *, cleanup_status):
        """A stand-in runner that reaches the transport, then names NOT_LAUNCHED."""

        def build(**kwargs):
            transport = kwargs['transport']

            def runner(argv, _cwd, _env, call_timeout):
                transport(('ssh',), 'host script', call_timeout)
                runner.last_launch_state = rrp.LAUNCH_STATE_NOT_LAUNCHED
                runner.last_cleanup_status = cleanup_status
                raise RouteError(rrp.REMOTE_CONNECTION_LOST, facts={'result_known': False})

            runner.last_launch_state = rrp.LAUNCH_STATE_NOT_LAUNCHED
            runner.last_cleanup_status = 'UNKNOWN'
            return runner

        return build

    def test_not_launched_call_with_unconfirmed_cleanup_is_uncertain(self):
        host = self._fresh_host('ls-unconfirmed-cleanup.example')

        def claim_cancelled(argv, script, _t):
            if script == rdr._HOST_CANCEL_CLAIM_SCRIPT:
                return subprocess.CompletedProcess(list(argv), 0, b'{"ok":true,"state":"CANCELLED"}', b'')
            return subprocess.CompletedProcess(list(argv), 0, b'', b'')

        with mock.patch.object(rrp, 'build_remote_runner', self._fake_runner_build(cleanup_status='UNKNOWN')):
            res = self._run(host, claim_cancelled)
        self.assertEqual(res['code'], rrp.REMOTE_CONNECTION_LOST)
        self.assertEqual(res['launch_state'], rdr.LAUNCH_STATE_UNCERTAIN)

    def test_launch_record_held_on_host_contradicts_not_launched(self):
        for name, claim_reply in (
            ('launch_record', b'{"boot_id":"boot-1","ok":true,"state":"LAUNCHED"}'),
            ('unreadable_record', b'{"code":"LAUNCH_RECORD_UNREADABLE","ok":false}'),
        ):
            with self.subTest(case=name):
                host = self._fresh_host(f'ls-claim-{name.replace("_", "-")}.example')

                def claim(argv, script, _t, reply=claim_reply):
                    if script == rdr._HOST_CANCEL_CLAIM_SCRIPT:
                        return subprocess.CompletedProcess(list(argv), 0, reply, b'')
                    return subprocess.CompletedProcess(list(argv), 0, b'', b'')

                with mock.patch.object(rrp, 'build_remote_runner',
                                       self._fake_runner_build(cleanup_status='UNKNOWN')):
                    res = self._run(host, claim)
                self.assertEqual(res['code'], rdr.REMOTE_PROCESS_CLEANUP_UNCONFIRMED)
                self.assertEqual(res['launch_state'], rdr.LAUNCH_STATE_UNCERTAIN)

    def test_run_state_combines_calls(self):
        combine = rdr._combined_launch_state
        launched, not_launched, uncertain = (
            rdr.LAUNCH_STATE_LAUNCHED, rdr.LAUNCH_STATE_NOT_LAUNCHED, rdr.LAUNCH_STATE_UNCERTAIN)
        self.assertEqual(combine([]), not_launched)
        self.assertEqual(combine([not_launched, not_launched]), not_launched)
        self.assertEqual(combine([not_launched, uncertain]), uncertain)
        self.assertEqual(combine([uncertain, launched]), launched)
        self.assertEqual(combine(['SOMETHING_ELSE']), uncertain)

        host = self._fresh_host('ls-two-calls.example')
        answers = [STARTED + b'R SANDBOX_REFUSED\n', STARTED + b'S\nX 0\n']

        def two_answers(argv, _s, _t):
            return subprocess.CompletedProcess(list(argv), 0, answers.pop(0), b'')

        def run_twice(runner, _mapper):
            try:
                runner(['/usr/local/bin/claude', '-p', 'one'], '/local', {}, 10)
            except RouteError:
                pass
            return runner(['/usr/local/bin/claude', '-p', 'two'], '/local', {}, 10)

        res = self._run(host, two_answers, run_fn=run_twice)
        self.assertTrue(res['ok'], res)
        self.assertEqual(res['launch_state'], launched)


class SandboxCommandTests(unittest.TestCase):
    """The host script builds and runs the confined command."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.remote_dir = self.tmp / 'host_base' / 'llmtool-run-dir.0123' / 'files'
        self.remote_dir.mkdir(parents=True)
        self.other_run = self.tmp / 'host_base' / 'llmtool-run-dir.4567' / 'files'
        self.other_run.mkdir(parents=True)
        self.config_dir = self.tmp / 'accounts' / 'acct-alpha'
        self.config_dir.mkdir(parents=True)
        self.launch_record = self.tmp / 'host_base' / 'llmtool-run-launch.0123'
        self.marker = self.tmp / 'cli_ran.json'
        self.cli = _make_cli(self.tmp / 'install', 'claude', self.marker)
        self.log = self.tmp / 'sandbox_calls.jsonl'
        tools = self.tmp / 'tools'
        tools.mkdir()
        self.tool = _make_sandbox_tool(tools, log_path=self.log, watch_path=self.launch_record)

    def _runner(self, **overrides):
        kwargs = {
            'host': 'host.example',
            'user': 'runner',
            'remote_executable': str(self.cli),
            'remote_dir': str(self.remote_dir),
            'expected_executable': '/local/claude',
            'config_dir': str(self.config_dir),
            'launch_record_path': str(self.launch_record),
            'sandbox_executable': str(self.tool),
            'transport': _run_host_script_locally,
        }
        kwargs.update(overrides)
        return rrp.build_remote_runner(**kwargs)

    def _expected_options(self, run_real, cfg_real, cli_real):
        options = list(EXPECTED_FLAGS)
        options += ['--proc', '/proc', '--dev', '/dev', '--tmpfs', '/tmp']
        for path in EXPECTED_SYSTEM_RO:
            options += ['--ro-bind-try', path, path]
        options += ['--ro-bind', cli_real, cli_real]
        options += ['--bind', run_real, run_real]
        if cfg_real is not None:
            options += ['--bind-try', cfg_real, cfg_real]
            # #3915: each config behaviour path is a read-only mount over it.
            for name, _kind in rrp.SANDBOX_CONFIG_BEHAVIOUR_PATHS:
                options += ['--ro-bind', os.path.join(cfg_real, name), os.path.join(cfg_real, name)]
        options += ['--chdir', run_real]
        return options

    def test_built_command_confines_the_cli_exactly(self):
        runner = self._runner()
        code, out, _err = runner(['/local/claude', '-p', '--', 'hello'], '/local/d6', {}, 20)
        self.assertEqual((code, out), (0, b'ok\n'))
        self.assertEqual(runner.last_launch_state, rrp.LAUNCH_STATE_LAUNCHED)

        run_real = os.path.realpath(self.remote_dir)
        cfg_real = os.path.realpath(self.config_dir)
        cli_real = os.path.realpath(self.cli)
        calls = _read_log(self.log)
        self.assertEqual(len(calls), 2)
        probe, run = calls
        expected = self._expected_options(run_real, cfg_real, cli_real)

        # The probe runs the same confinement with the confinement probe, before
        # the launch record exists; the CLI runs only after the record is made.
        probe_sep = probe['argv'].index('--')
        self.assertEqual(probe['argv'][1:probe_sep], expected)
        probe_cmd = probe['argv'][probe_sep + 1:]
        self.assertIn(probe_cmd[0], _LAUNCH_INTERPRETERS)
        self.assertEqual(probe_cmd[1:5], ['-I', '-S', '-c', rrp.SANDBOX_PROBE_STEP])
        self.assertFalse(probe['watch_exists'])
        self.assertEqual(run['argv'][:len(expected) + 2], [str(self.tool), *expected, '--'])
        # #3915 F1: the CLI gets the resolved (protected) config path.
        _assert_launch_step(self, run['argv'][len(expected) + 2:], [cli_real, '-p', '--', 'hello'],
                            config_dir=cfg_real)
        self.assertTrue(run['watch_exists'])
        self.assertEqual(os.path.realpath(json.loads(self.marker.read_text(encoding='utf-8'))['cwd']), run_real)

    def test_each_writable_and_read_only_bind(self):
        runner = self._runner()
        runner(['/local/claude'], '/local/d6', {}, 20)
        options, binds, _command = _split_sandbox_argv(_read_log(self.log)[-1]['argv'])
        for _opt, src, dest in binds:
            self.assertEqual(src, dest)
        writable = [src for opt, src, _ in binds if opt in ('--bind', '--bind-try')]
        read_only = [src for opt, src, _ in binds if opt in ('--ro-bind', '--ro-bind-try')]
        self.assertEqual(writable, [os.path.realpath(self.remote_dir), os.path.realpath(self.config_dir)])
        cfg_real = os.path.realpath(self.config_dir)
        self.assertEqual(read_only, EXPECTED_SYSTEM_RO + [os.path.realpath(self.cli)] + [
            os.path.join(cfg_real, name) for name, _kind in rrp.SANDBOX_CONFIG_BEHAVIOUR_PATHS
        ])
        # Fresh private /tmp, /proc and /dev; network is kept; the sandbox ends with the run.
        self.assertEqual(options[options.index('--tmpfs') + 1], '/tmp')
        for flag in ('--unshare-user', '--unshare-pid', '--die-with-parent'):
            self.assertIn(flag, options)
        for flag in ('--unshare-net', '--unshare-all', '--share-net'):
            self.assertNotIn(flag, options)

    def test_without_config_dir_only_run_dir_is_writable(self):
        runner = self._runner(config_dir=None)
        runner(['/local/claude'], '/local/d6', {}, 20)
        _options, binds, _command = _split_sandbox_argv(_read_log(self.log)[-1]['argv'])
        writable = [src for opt, src, _ in binds if opt in ('--bind', '--bind-try')]
        self.assertEqual(writable, [os.path.realpath(self.remote_dir)])

    def test_other_home_paths_and_other_runs_are_not_visible(self):
        home = _login_home()
        if home is None:
            self.skipTest('login home is not a plain absolute path')
        runner = self._runner()
        runner(['/local/claude'], '/local/d6', {}, 20)
        _options, binds, _command = _split_sandbox_argv(_read_log(self.log)[-1]['argv'])
        hidden = [
            home + '/.ssh',
            home + '/llmtool-other-home-path',
            str(os.path.realpath(self.other_run)),
            str(os.path.realpath(self.launch_record)),
            str(os.path.realpath(self.tmp / 'host_base')),
        ]
        for _opt, src, _dest in binds:
            self.assertNotEqual(src, '/')
            self.assertFalse(_within(home, src), f'bind exposes the whole login home: {src}')
            for path in hidden:
                self.assertFalse(_within(path, src), f'{path} visible through {src}')

    def test_payload_names_the_sandbox_tool_and_defaults_to_bwrap(self):
        seen = []

        def capture(argv, script, _t):
            seen.append(script)
            return subprocess.CompletedProcess(list(argv), 0, STARTED + b'S\nX 0\n', b'')

        _runner(capture)(['/local/claude'], '/local/d6', {}, 10)
        _runner(capture, sandbox_executable='/opt/sandbox/bwrap')(['/local/claude'], '/local/d6', {}, 10)
        payloads = [
            json.loads(base64.b64decode(s.split("base64.b64decode('", 1)[1].split("'", 1)[0]))
            for s in seen
        ]
        self.assertEqual(rrp.SANDBOX_EXECUTABLE, '/usr/bin/bwrap')
        self.assertEqual(payloads[0]['sandbox_executable'], '/usr/bin/bwrap')
        self.assertEqual(payloads[1]['sandbox_executable'], '/opt/sandbox/bwrap')

    def test_invalid_sandbox_tool_path_is_refused_at_build(self):
        for bad in ('', 'bwrap', '/usr/bin/../bwrap', '/usr/bin/bwrap/', '/usr/bin/b wrap', 7):
            with self.subTest(bad=bad):
                with self.assertRaises(RouteError) as ctx:
                    _runner(None, sandbox_executable=bad)
                self.assertEqual(ctx.exception.code, rrp.REMOTE_TARGET_INVALID)

    def _assert_refused_before_launch(self, runner, code):
        with self.assertRaises(RouteError) as ctx:
            runner(['/local/claude'], '/local/d6', {}, 20)
        self.assertEqual(ctx.exception.code, code)
        self.assertEqual(runner.last_launch_state, rrp.LAUNCH_STATE_NOT_LAUNCHED)
        self.assertEqual(runner.last_cleanup_status, 'CONFIRMED')
        self.assertFalse(self.marker.exists())
        self.assertFalse(self.launch_record.exists())

    def test_each_bind_plan_refusal(self):
        home = _login_home()
        inside_run_cli_marker = self.tmp / 'inside_run_ran.json'
        cases = {
            'config_dir_inside_run_dir': {'config_dir': str(self.remote_dir / 'cfg')},
            'config_dir_contains_run_dir': {'config_dir': str(self.tmp / 'host_base')},
            'config_dir_under_system_path': {'config_dir': '/usr/llmtool-absent-config'},
            'config_dir_contains_system_path': {'config_dir': '/run'},
            'run_dir_is_filesystem_top': {'remote_dir': '/', 'config_dir': None},
            'cli_inside_run_dir': {
                'remote_executable': str(_make_cli(self.remote_dir / 'bin', 'claude', inside_run_cli_marker)),
            },
            'cli_inside_config_dir': {
                'remote_executable': str(_make_cli(self.config_dir / 'bin', 'claude', inside_run_cli_marker)),
            },
            'cli_missing': {'remote_executable': str(self.tmp / 'install' / 'absent-claude')},
            'cli_not_a_file': {'remote_executable': str(self.tmp / 'install')},
        }
        if home is not None:
            cases['config_dir_is_login_home'] = {'config_dir': home}
            cases['config_dir_inside_ssh_dir'] = {'config_dir': home + '/.ssh/llmtool-absent'}
            if os.path.dirname(home) != '/':
                cases['config_dir_contains_login_home'] = {'config_dir': os.path.dirname(home)}
        for name, overrides in cases.items():
            with self.subTest(case=name):
                self.log.unlink(missing_ok=True)
                runner = self._runner(**overrides)
                self._assert_refused_before_launch(runner, rrp.REMOTE_SANDBOX_REFUSED)
                self.assertEqual(_read_log(self.log), [])
                self.assertFalse(inside_run_cli_marker.exists())

    def test_missing_sandbox_tool_is_unavailable_before_launch(self):
        runner = self._runner(sandbox_executable=str(self.tmp / 'tools' / 'absent-bwrap'))
        self._assert_refused_before_launch(runner, rrp.REMOTE_SANDBOX_UNAVAILABLE)

    def test_non_executable_sandbox_tool_is_unavailable_before_launch(self):
        self.tool.chmod(0o644)
        runner = self._runner()
        self._assert_refused_before_launch(runner, rrp.REMOTE_SANDBOX_UNAVAILABLE)
        self.assertEqual(_read_log(self.log), [])

    def test_failing_sandbox_tool_is_unavailable_before_launch(self):
        failing_dir = self.tmp / 'failing'
        failing_dir.mkdir()
        failing = _make_sandbox_tool(failing_dir, log_path=self.log, watch_path=self.launch_record, exit_code=1)
        runner = self._runner(sandbox_executable=str(failing))
        self._assert_refused_before_launch(runner, rrp.REMOTE_SANDBOX_UNAVAILABLE)
        calls = _read_log(self.log)
        self.assertEqual(len(calls), 1)
        self.assertIn(rrp.SANDBOX_PROBE_STEP, calls[0]['argv'])
        self.assertFalse(calls[0]['watch_exists'])

    def _home_transport(self, **home):
        return functools.partial(_run_host_script_locally, **home)

    def _assert_launches(self, runner):
        code, out, _err = runner(['/local/claude'], '/local/d6', {}, 20)
        self.assertEqual((code, out), (0, b'ok\n'))
        self.assertEqual(runner.last_launch_state, rrp.LAUNCH_STATE_LAUNCHED)
        self.marker.unlink()
        self.launch_record.unlink()
        Path(str(self.launch_record) + '.terminated').unlink(missing_ok=True)

    def test_account_lookup_failure_uses_login_environment_home(self):
        home = self.tmp / 'login-home'
        (home / '.ssh').mkdir(parents=True)
        transport = self._home_transport(pw_dir=None, env_home=str(home))
        self._assert_launches(self._runner(transport=transport))
        for name, cfg in (('config_dir_is_home', home), ('config_dir_in_ssh', home / '.ssh' / 'cfg')):
            with self.subTest(case=name):
                self.log.unlink(missing_ok=True)
                runner = self._runner(transport=transport, config_dir=str(cfg))
                self._assert_refused_before_launch(runner, rrp.REMOTE_SANDBOX_REFUSED)
                self.assertEqual(_read_log(self.log), [])

    def test_unknown_login_home_is_refused_before_launch(self):
        for name, env_home in (('home_unset', None), ('home_relative', 'relative-home')):
            with self.subTest(case=name):
                self.log.unlink(missing_ok=True)
                transport = self._home_transport(pw_dir=None, env_home=env_home)
                runner = self._runner(transport=transport)
                self._assert_refused_before_launch(runner, rrp.REMOTE_SANDBOX_REFUSED)
                self.assertEqual(_read_log(self.log), [])

    def test_login_home_inside_or_holding_a_system_bind_is_refused(self):
        # The fixed read-only system binds would expose the login home (and its
        # SSH material) when the home lies inside one of them, or one of them
        # lies inside the home; such layouts are refused before any launch.
        for name, home in (
            ('home_under_usr', '/usr/home/llmtool-runner'),
            ('home_under_etc', '/etc/llmtool-runner-home'),
            ('home_is_a_system_path', '/usr'),
            ('home_holds_a_system_path', '/run'),
        ):
            with self.subTest(case=name):
                self.log.unlink(missing_ok=True)
                runner = self._runner(transport=self._home_transport(pw_dir=home))
                self._assert_refused_before_launch(runner, rrp.REMOTE_SANDBOX_REFUSED)
                self.assertEqual(_read_log(self.log), [])

    def test_bind_holding_the_resolved_ssh_material_is_refused(self):
        # ~/.ssh resolves outside the login home; a bind that holds that
        # target, or lies inside it, is refused just like one inside ~/.ssh.
        home = self.tmp / 'login-home'
        home.mkdir()
        ssh_target = self.tmp / 'private' / 'ssh'
        ssh_target.mkdir(parents=True)
        (home / '.ssh').symlink_to(ssh_target)
        transport = self._home_transport(pw_dir=str(home))
        self._assert_launches(self._runner(transport=transport))
        cases = {
            'config_dir_holds_ssh_target': {'config_dir': str(self.tmp / 'private')},
            'config_dir_is_ssh_target': {'config_dir': str(ssh_target)},
            'config_dir_inside_ssh_target': {'config_dir': str(ssh_target / 'cfg')},
            'cli_inside_ssh_target': {
                'remote_executable': str(_make_cli(ssh_target / 'bin', 'claude', self.tmp / 'ssh_cli_ran.json')),
            },
        }
        for name, overrides in cases.items():
            with self.subTest(case=name):
                self.log.unlink(missing_ok=True)
                runner = self._runner(transport=transport, **overrides)
                self._assert_refused_before_launch(runner, rrp.REMOTE_SANDBOX_REFUSED)
                self.assertEqual(_read_log(self.log), [])
                self.assertFalse((self.tmp / 'ssh_cli_ran.json').exists())

    def _assert_unavailable_after_launch_step(self, tool):
        runner = self._runner(sandbox_executable=str(tool))
        with self.assertRaises(RouteError) as ctx:
            runner(['/local/claude'], '/local/d6', {}, 20)
        self.assertEqual(ctx.exception.code, rrp.REMOTE_SANDBOX_UNAVAILABLE)
        self.assertEqual(runner.last_launch_state, rrp.LAUNCH_STATE_NOT_LAUNCHED)
        self.assertEqual(runner.last_cleanup_status, 'CONFIRMED')
        self.assertFalse(self.marker.exists())
        # The launch step was reached and then closed with a confirmed end.
        self.assertTrue(self.launch_record.exists())
        terminated = json.loads(Path(str(self.launch_record) + '.terminated').read_text(encoding='utf-8'))
        self.assertIs(terminated['terminated'], True)
        calls = _read_log(self.log)
        self.assertEqual(len(calls), 2)
        self.assertIn(rrp.SANDBOX_PROBE_STEP, calls[0]['argv'])
        self.assertTrue(calls[1]['watch_exists'])

    def test_sandbox_failing_after_a_passing_probe_is_unavailable(self):
        failing_dir = self.tmp / 'fails-on-run'
        failing_dir.mkdir()
        tool = _make_sandbox_tool(failing_dir, log_path=self.log, watch_path=self.launch_record, fail_run=True)
        self._assert_unavailable_after_launch_step(tool)

    def test_sandbox_without_ready_report_never_starts_the_cli(self):
        dropping_dir = self.tmp / 'drops-status'
        dropping_dir.mkdir()
        tool = _make_sandbox_tool(dropping_dir, log_path=self.log, watch_path=self.launch_record,
                                  drop_status_fd=True)
        self._assert_unavailable_after_launch_step(tool)

    def _capturing_transport(self, seen):
        def transport(argv, script, timeout):
            result = _run_host_script_locally(argv, script, timeout)
            seen.append(result.stdout)
            return result

        return transport

    def test_cli_exec_failure_after_ready_is_not_launched_and_never_spawned(self):
        # Review F1: a CLI whose interpreter is missing passes the sandbox
        # setup (ready byte) but its exec fails. The host must not report a
        # launch: no spawn frame, a not-launched report and exit 127.
        cli = self.tmp / 'install' / 'broken-claude'
        cli.write_text(
            '#!/nonexistent-llmtool-interpreter/python3\n'
            f'open({str(self.marker)!r}, "w").write("ran")\n',
            encoding='utf-8',
        )
        cli.chmod(0o755)
        seen = []
        runner = self._runner(remote_executable=str(cli), transport=self._capturing_transport(seen))
        code, out, err = runner(['/local/claude', '-p'], '/local/d6', {}, 20)
        self.assertEqual((code, out), (127, b''))
        self.assertEqual(err, b'the sandboxed CLI could not be started\n')
        self.assertEqual(runner.last_launch_state, rrp.LAUNCH_STATE_NOT_LAUNCHED)
        self.assertEqual(runner.last_cleanup_status, 'CONFIRMED')
        self.assertFalse(self.marker.exists())
        self.assertEqual(len(seen), 1)
        frames = seen[0]
        self.assertNotIn(b'\nS\n', frames)
        self.assertIn(b'}N\n', frames)
        self.assertTrue(frames.endswith(b'X 127\n'))
        # The launch step was reached and then closed with a confirmed end.
        self.assertTrue(self.launch_record.exists())
        terminated = json.loads(Path(str(self.launch_record) + '.terminated').read_text(encoding='utf-8'))
        self.assertIs(terminated['terminated'], True)
        calls = _read_log(self.log)
        self.assertEqual(len(calls), 2)
        _assert_launch_step(self, _split_sandbox_argv(calls[1]['argv'])[2], [os.path.realpath(cli), '-p'],
                            config_dir=os.path.realpath(self.config_dir))

    def test_spawn_frame_only_after_reported_exec_success(self):
        seen = []
        runner = self._runner(transport=self._capturing_transport(seen))
        code, out, _err = runner(['/local/claude'], '/local/d6', {}, 20)
        self.assertEqual((code, out), (0, b'ok\n'))
        self.assertEqual(runner.last_launch_state, rrp.LAUNCH_STATE_LAUNCHED)
        self.assertIn(b'}S\n', seen[0])
        self.assertTrue(self.marker.exists())

    def test_launch_step_stopping_without_exec_outcome_is_never_launched_or_not_launched(self):
        # Ready byte without an exec report, or an unknown or invalid report:
        # the host proves neither a launch nor a non-launch.
        for name, status in (('ready_only', b'R'), ('unknown_report', b'RU'),
                             ('invalid_report', b'RX'), ('no_ready_byte', b'X')):
            with self.subTest(case=name):
                tool_dir = self.tmp / f'status-{name}'
                tool_dir.mkdir()
                tool = _make_sandbox_tool(tool_dir, status_bytes=status)
                seen = []
                runner = self._runner(sandbox_executable=str(tool), transport=self._capturing_transport(seen))
                with self.assertRaises(RouteError) as ctx:
                    runner(['/local/claude'], '/local/d6', {}, 20)
                self.assertEqual(ctx.exception.code, rrp.REMOTE_CONNECTION_LOST)
                self.assertEqual(runner.last_launch_state, rrp.LAUNCH_STATE_UNCERTAIN)
                self.assertNotIn(b'\nS\n', seen[0])
                self.assertNotIn(b'\nN\n', seen[0])
                self.assertFalse(self.marker.exists())
                self.launch_record.unlink(missing_ok=True)
                Path(str(self.launch_record) + '.terminated').unlink(missing_ok=True)

    def test_reported_exec_failure_is_not_launched(self):
        tool_dir = self.tmp / 'status-exec-failed'
        tool_dir.mkdir()
        tool = _make_sandbox_tool(tool_dir, status_bytes=b'RE')
        runner = self._runner(sandbox_executable=str(tool))
        code, _out, err = runner(['/local/claude'], '/local/d6', {}, 20)
        self.assertEqual(code, 127)
        self.assertEqual(err, b'the sandboxed CLI could not be started\n')
        self.assertEqual(runner.last_launch_state, rrp.LAUNCH_STATE_NOT_LAUNCHED)
        self.assertFalse(self.marker.exists())

    def test_login_home_at_filesystem_top_keeps_every_bind_check(self):
        transport = self._home_transport(pw_dir='/')
        self._assert_launches(self._runner(transport=transport))
        _options, binds, _command = _split_sandbox_argv(_read_log(self.log)[-1]['argv'])
        self.assertEqual(
            [src for opt, src, _ in binds if opt in ('--bind', '--bind-try')],
            [os.path.realpath(self.remote_dir), os.path.realpath(self.config_dir)],
        )
        cases = {
            'run_dir_is_filesystem_top': {'remote_dir': '/', 'config_dir': None},
            'config_dir_in_ssh': {'config_dir': '/.ssh/llmtool-absent'},
            'config_dir_under_system_path': {'config_dir': '/usr/llmtool-absent-config'},
        }
        for name, overrides in cases.items():
            with self.subTest(case=name):
                self.log.unlink(missing_ok=True)
                runner = self._runner(transport=transport, **overrides)
                self._assert_refused_before_launch(runner, rrp.REMOTE_SANDBOX_REFUSED)
                self.assertEqual(_read_log(self.log), [])


class RunRemoteDeveloperSandboxTests(_HoldCleanupMixin, unittest.TestCase):
    """Through the full run: own unavailable code before any provider call, no fallback."""

    def _setup(self, host):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        root = Path(tmp.name)
        d6 = root / 'd6'
        d6.mkdir()
        base = root / 'host_base'
        base.mkdir()
        config = root / 'accounts' / 'acct-alpha'
        config.mkdir(parents=True)
        marker = root / 'cli_ran.json'
        cli = _make_cli(root / 'install', 'claude', marker)
        entry = _host_entry(self._fresh_host(host), executable=str(cli), config_dirs={'acct-alpha': str(config)})
        return root, d6, base, cli, marker, entry

    def _run(self, entry, d6, base, cli, tool, seen_codes):
        def run_fn(runner, _mapper):
            try:
                return runner([str(cli), '-p', 'hi'], str(d6), {}, 20)
            except RouteError as exc:
                seen_codes.append(exc.code)
                raise

        with mock.patch.object(rrp, 'SANDBOX_EXECUTABLE', str(tool)):
            return rdr.run_remote_developer(
                host_entry=entry,
                d6_root=d6,
                head_sha=SHA,
                ref=REF,
                write_paths=(),
                account_name='acct-alpha',
                base=str(base),
                run_fn=run_fn,
                dir_transport=_DirTransport(),
                process_transport=_run_host_script_locally,
            )

    def test_failing_sandbox_ends_run_with_own_code_and_no_fallback(self):
        root, d6, base, cli, marker, entry = self._setup('sandbox-fails.example')
        log = root / 'sandbox_calls.jsonl'
        (root / 'failing').mkdir()
        failing = _make_sandbox_tool(root / 'failing', log_path=log, exit_code=1)
        seen_codes = []
        res = self._run(entry, d6, base, cli, failing, seen_codes)
        self.assertFalse(res['ok'])
        self.assertEqual(res['code'], rrp.REMOTE_SANDBOX_UNAVAILABLE)
        self.assertEqual(res['launch_state'], rdr.LAUNCH_STATE_NOT_LAUNCHED)
        self.assertTrue(res['process_cleanup_confirmed'])
        self.assertEqual(seen_codes, [rrp.REMOTE_SANDBOX_UNAVAILABLE])
        self.assertFalse(marker.exists())
        self.assertEqual(len(_read_log(log)), 1)
        self.assertEqual(list(base.glob('llmtool-run-launch.*')), [])
        self.assertFalse(rdr._host_hold_path(entry['host'].casefold()).exists())

    def test_sandbox_failing_after_probe_ends_run_with_own_code(self):
        root, d6, base, cli, marker, entry = self._setup('sandbox-fails-on-run.example')
        log = root / 'sandbox_calls.jsonl'
        (root / 'failing').mkdir()
        failing = _make_sandbox_tool(root / 'failing', log_path=log, fail_run=True)
        seen_codes = []
        res = self._run(entry, d6, base, cli, failing, seen_codes)
        self.assertFalse(res['ok'])
        self.assertEqual(res['code'], rrp.REMOTE_SANDBOX_UNAVAILABLE)
        self.assertEqual(res['launch_state'], rdr.LAUNCH_STATE_NOT_LAUNCHED)
        self.assertTrue(res['process_cleanup_confirmed'])
        self.assertEqual(seen_codes, [rrp.REMOTE_SANDBOX_UNAVAILABLE])
        self.assertFalse(marker.exists())
        self.assertEqual(len(_read_log(log)), 2)
        self.assertEqual(len(list(base.glob('llmtool-run-launch.*.terminated'))), 1)
        self.assertFalse(rdr._host_hold_path(entry['host'].casefold()).exists())

    def test_missing_sandbox_ends_run_with_own_code(self):
        root, d6, base, cli, marker, entry = self._setup('sandbox-missing.example')
        seen_codes = []
        res = self._run(entry, d6, base, cli, root / 'absent-bwrap', seen_codes)
        self.assertEqual(res['code'], rrp.REMOTE_SANDBOX_UNAVAILABLE)
        self.assertEqual(res['launch_state'], rdr.LAUNCH_STATE_NOT_LAUNCHED)
        self.assertFalse(marker.exists())
        self.assertEqual(list(base.glob('llmtool-run-launch.*')), [])

    def test_working_sandbox_runs_cli_confined_and_reports_launched(self):
        root, d6, base, cli, marker, entry = self._setup('sandbox-works.example')
        log = root / 'sandbox_calls.jsonl'
        (root / 'tools').mkdir()
        tool = _make_sandbox_tool(root / 'tools', log_path=log)
        seen_codes = []
        res = self._run(entry, d6, base, cli, tool, seen_codes)
        self.assertTrue(res['ok'], res)
        self.assertEqual(res['launch_state'], rdr.LAUNCH_STATE_LAUNCHED)
        self.assertTrue(marker.exists())
        run_argv = _read_log(log)[-1]['argv']
        _options, binds, command = _split_sandbox_argv(run_argv)
        _assert_launch_step(self, command, [os.path.realpath(cli), '-p', 'hi'],
                            config_dir=os.path.realpath(entry['config_dirs']['acct-alpha']))
        writable = [src for opt, src, _ in binds if opt in ('--bind', '--bind-try')]
        self.assertEqual(len(writable), 2)
        self.assertTrue(writable[0].startswith(os.path.realpath(base) + '/llmtool-run-dir.'))
        self.assertEqual(writable[1], os.path.realpath(entry['config_dirs']['acct-alpha']))


def _real_sandbox_usable() -> bool:
    if not sys.platform.startswith('linux') or not os.path.isfile('/usr/bin/bwrap'):
        return False
    return os.path.realpath(sys.executable).startswith('/usr/')


@unittest.skipUnless(_real_sandbox_usable(), 'needs Linux, /usr/bin/bwrap and a system Python')
class RealSandboxTests(unittest.TestCase):
    """With the real tool, the CLI sees and writes only what the plan allows."""

    def test_real_sandbox_hides_siblings_and_keeps_writes_in_run_dir(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            remote_dir = root / 'run' / 'files'
            remote_dir.mkdir(parents=True)
            sibling = root / 'other-run'
            sibling.mkdir()
            (sibling / 'note.txt').write_text('sibling', encoding='utf-8')
            outside = root / 'outside.txt'
            home = _login_home() or '/nonexistent-home'
            install = root / 'install'
            install.mkdir()
            cli = install / 'probe_cli'
            cli.write_text(
                f'#!{os.path.realpath(sys.executable)} -IS\n'
                'import json, os, sys\n'
                'report = {}\n'
                f'report["sibling_visible"] = os.path.exists({str(sibling / "note.txt")!r})\n'
                f'report["ssh_visible"] = os.path.exists({home + "/.ssh"!r})\n'
                'open("written.txt", "w").write("in run dir")\n'
                'try:\n'
                f'    open({str(outside)!r}, "w").write("outside")\n'
                'except OSError:\n'
                '    pass\n'
                'sys.stdout.write(json.dumps(report))\n',
                encoding='utf-8',
            )
            cli.chmod(0o755)
            runner = rrp.build_remote_runner(
                host='host.example',
                user='runner',
                remote_executable=str(cli),
                remote_dir=str(remote_dir),
                expected_executable='/local/claude',
                sandbox_executable='/usr/bin/bwrap',
                transport=_run_host_script_locally,
            )
            try:
                code, out, _err = runner(['/local/claude'], '/local/d6', {}, 30)
            except RouteError as exc:
                if exc.code == rrp.REMOTE_SANDBOX_UNAVAILABLE:
                    self.skipTest('host sandbox tool present but user namespaces unavailable')
                raise
            self.assertEqual(code, 0)
            report = json.loads(out.decode('utf-8'))
            self.assertFalse(report['sibling_visible'])
            self.assertFalse(report['ssh_visible'])
            self.assertEqual((remote_dir / 'written.txt').read_text(encoding='utf-8'), 'in run dir')
            self.assertFalse(outside.exists())
            self.assertEqual(runner.last_launch_state, rrp.LAUNCH_STATE_LAUNCHED)


if __name__ == '__main__':
    unittest.main()
