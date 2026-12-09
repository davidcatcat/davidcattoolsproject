"""A remote run that reaches its limit ends with the host's own report (#3938, #3718).

In the #3915 EC2 sandbox trial (step A5) the caller gave the same limit both to
its own wait for the connection and to the host-side runner. The host-side
clock starts later, so the caller stopped waiting before the host could report
its timeout and its confirmed cleanup, and every run that reached its limit
left the host held. #3938 let the caller wait the limit plus a fixed report
allowance. The first run after a reboot (#3718) showed that a host start
longer than that allowance still lost the report, so the caller's wait now
follows the host's start report: the host must report its start within a
start bound, and from that report the caller waits the limit plus the rest of
the allowance. These tests pin that a host that started late still reports a
confirmed timeout (no hold), that a host with no start report within the
bound, a lost connection or a missing timeout report still ends with cleanup
unknown (and a hold), and that the caller's total wait for one call never
exceeds the fixed maximum the runner states.

The start-anchored tests run the default SSH transport itself
(``rrp._ssh_transport``) with a local program in place of ``ssh``: either a
simulated host that writes fixed frames on a fixed schedule, or the real host
script started late. No network is used.
"""

from __future__ import annotations

import base64
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

from llmtool import remote_developer_run as rdr
from llmtool import remote_run_process as rrp
from llmtool.developer_routes.base import RouteError

STARTED = b'LLMTOOL_RUN_V1:STARTED\n'
SHA = 'c' * 40
REF = 'refs/heads/task-branch'

# The host script runs the CLI only inside the host sandbox tool (#3897).
# These tests run the host script locally, so a stand-in sandbox tool skips
# the sandbox options and runs the command after "--" (as in
# test_remote_run_process_3718.py).
_STANDIN_SANDBOX_BODY = (
    'import os, sys\n'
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
_STANDIN_SANDBOX_DIR: str | None = None
_STANDIN_SANDBOX_PATCH = None


def setUpModule():
    global _STANDIN_SANDBOX_DIR, _STANDIN_SANDBOX_PATCH
    _STANDIN_SANDBOX_DIR = tempfile.mkdtemp(prefix='standin-sandbox-')
    tool = Path(_STANDIN_SANDBOX_DIR) / 'bwrap'
    tool.write_text(f'#!{sys.executable} -IS\n{_STANDIN_SANDBOX_BODY}', encoding='utf-8')
    tool.chmod(0o755)
    _STANDIN_SANDBOX_PATCH = mock.patch.object(rrp, 'SANDBOX_EXECUTABLE', str(tool))
    _STANDIN_SANDBOX_PATCH.start()


def tearDownModule():
    if _STANDIN_SANDBOX_PATCH is not None:
        _STANDIN_SANDBOX_PATCH.stop()
    if _STANDIN_SANDBOX_DIR is not None:
        shutil.rmtree(_STANDIN_SANDBOX_DIR, ignore_errors=True)


def _make_standin_executable(directory: Path, name: str, body: str) -> Path:
    path = directory / name
    path.write_text(f'#!{sys.executable}\n{body}\n', encoding='utf-8')
    path.chmod(0o755)
    return path


def _standin_host_env(site_dir: Path) -> dict[str, str]:
    """Environment for running the host script locally on any test machine.

    Off Linux the host script refuses to run and cannot enable a subreaper, so
    a sitecustomize stand-in reports Linux and a successful prctl call (the
    same stand-in test_remote_run_process_3718.py uses).
    """
    env = dict(os.environ)
    if sys.platform.startswith('linux'):
        return env
    lines = [
        'import sys',
        "sys.platform = 'linux'",
        'import ctypes',
        '_orig_cdll = ctypes.CDLL',
        'class _FakeLibc:',
        '    def __init__(self, real):',
        '        self._real = real',
        '    def __getattr__(self, name):',
        '        return getattr(self._real, name)',
        '    def prctl(self, *_args):',
        '        return 0',
        'def _patched_cdll(name, *args, **kwargs):',
        '    if name is None:',
        '        return _FakeLibc(_orig_cdll(name, *args, **kwargs))',
        '    return _orig_cdll(name, *args, **kwargs)',
        'ctypes.CDLL = _patched_cdll',
    ]
    (site_dir / 'sitecustomize.py').write_text('\n'.join(lines) + '\n', encoding='utf-8')
    existing = env.get('PYTHONPATH', '')
    env['PYTHONPATH'] = f'{site_dir}{os.pathsep}{existing}' if existing else str(site_dir)
    return env


def _late_host_clock_transport(*, latency: float, observed: list):
    """A local stand-in for SSH whose host-side clock starts ``latency`` late.

    Like the real SSH transport, the given timeout covers the whole call: the
    connection setup (``latency``) and the host script's run. On expiry the
    host script is stopped and the partial output is handed back.
    """
    def transport(argv, script, timeout):
        observed.append(timeout)
        started = time.monotonic()
        time.sleep(min(latency, timeout))
        remaining = timeout - (time.monotonic() - started)
        if remaining <= 0:
            raise subprocess.TimeoutExpired(cmd=list(argv), timeout=timeout, output=b'')
        with tempfile.TemporaryDirectory() as site_tmp:
            proc = subprocess.Popen(
                [sys.executable, '-'],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                env=_standin_host_env(Path(site_tmp)),
                shell=False,
            )
            try:
                out, err = proc.communicate(input=script.encode('utf-8'), timeout=remaining)
            except subprocess.TimeoutExpired as exc:
                proc.terminate()
                try:
                    out, err = proc.communicate(timeout=2.0)
                except subprocess.TimeoutExpired:
                    proc.kill()
                    out, err = proc.communicate()
                raise subprocess.TimeoutExpired(
                    cmd=list(argv), timeout=timeout, output=out or exc.output, stderr=err,
                ) from None
            return subprocess.CompletedProcess(list(argv), proc.returncode, out, err)

    return transport


def _decode_payload(script: str) -> dict:
    match = re.search(r"base64\.b64decode\('([^']+)'\)", script)
    assert match is not None
    return json.loads(base64.b64decode(match.group(1)).decode('utf-8'))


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


def _bounds(*, start_bound, allowance):
    """Patch the start bound and the report allowance for one test."""
    return mock.patch.multiple(
        rrp, REMOTE_HOST_START_BOUND=start_bound, REMOTE_HOST_REPORT_ALLOWANCE=allowance)


# Scheduling slack for wall-clock bounds; the transport's own deadlines are
# what the tests pin.
_SLACK = 0.75


def _frame_host_code(*, start_delay, report=b'', report_delay=0.0, linger=0.0,
                     exit_code=0, trickle=False, frames=b'B boot-3718\nS\n'):
    """A simulated host: fixed frames written on a fixed schedule.

    It reads the script sent on stdin, waits ``start_delay`` (the host start:
    connection and interpreter), writes its start report and ``frames``, then
    after ``report_delay`` writes ``report``, waits ``linger`` and ends with
    ``exit_code``. With ``trickle`` it keeps writing one output frame every
    50 ms instead of reporting.
    """
    lines = [
        'import sys, time',
        'sys.stdin.buffer.read()',
        f'time.sleep({float(start_delay)!r})',
        'out = sys.stdout.buffer',
        f'out.write({STARTED + frames!r})',
        'out.flush()',
    ]
    if trickle:
        lines += [
            'while True:',
            "    out.write(b'O 1\\nx')",
            '    out.flush()',
            '    time.sleep(0.05)',
        ]
    else:
        lines += [
            f'time.sleep({float(report_delay)!r})',
            f'out.write({report!r})',
            'out.flush()',
            f'time.sleep({float(linger)!r})',
            f'sys.exit({int(exit_code)!r})',
        ]
    return '\n'.join(lines) + '\n'


def _local_program_transport(code, *, observed=None, host_checks_unreachable=True):
    """The default SSH transport itself, with a local program in place of ssh.

    Host check scripts of the remote Developer run (hold check, cancel claim)
    find the host unreachable.
    """
    def transport(argv, script, wait):
        if host_checks_unreachable and script in (
                rdr._HOST_HOLD_CHECK_SCRIPT, rdr._HOST_CANCEL_CLAIM_SCRIPT):
            raise ConnectionError('host unreachable')
        if observed is not None:
            observed.append(wait)
        return rrp._ssh_transport([sys.executable, '-c', code], script, wait)

    return transport


def _late_real_host_code(latency):
    """Start the real host script (sent on stdin) ``latency`` seconds late."""
    return (
        'import os, sys, time\n'
        f'time.sleep({float(latency)!r})\n'
        'os.execv(sys.executable, [sys.executable, "-"])\n'
    )


class RealHostScriptLimitTests(unittest.TestCase):
    """The real host script, run locally with a host clock that starts late."""

    def test_limit_reached_with_reachable_host_is_confirmed_timeout(self):
        with tempfile.TemporaryDirectory() as tmp:
            tmp_path = Path(tmp)
            remote_dir = tmp_path / 'remote_work'
            remote_dir.mkdir()
            pid_file = tmp_path / 'pids.json'
            # The host-side process outlives the limit (it sleeps 30 s, like
            # the A5 long sleep) and leaves a child of its own.
            standin = _make_standin_executable(
                tmp_path,
                'long_sleep.py',
                'import json, os, subprocess, sys, time\n'
                'child = subprocess.Popen(\n'
                '    [sys.executable, "-c", "import time; time.sleep(30)"],\n'
                '    stdin=subprocess.DEVNULL,\n'
                '    stdout=subprocess.DEVNULL,\n'
                '    stderr=subprocess.DEVNULL,\n'
                '    start_new_session=True,\n'
                ')\n'
                f'open({str(pid_file)!r}, "w").write(json.dumps([os.getpid(), child.pid]))\n'
                'time.sleep(30)\n',
            )
            observed: list = []
            latency = 0.5
            runner = rrp.build_remote_runner(
                host='host.example',
                user='runner',
                remote_executable=str(standin),
                remote_dir=str(remote_dir),
                expected_executable='/local/claude',
                transport=_late_host_clock_transport(latency=latency, observed=observed),
            )
            # Enough budget for the host script, the sandbox probe and the
            # stand-in's own start on a slow CI host.
            limit = 3.0
            started = time.monotonic()
            with self.assertRaises(TimeoutError):
                runner(['/local/claude'], '/local/d6', {}, limit)
            elapsed = time.monotonic() - started

            # The host's own timeout report with confirmed cleanup arrived.
            self.assertEqual(runner.last_cleanup_status, 'CONFIRMED')
            self.assertEqual(runner.last_launch_state, rrp.LAUNCH_STATE_LAUNCHED)
            # The caller waited past its limit by at most the fixed allowance.
            self.assertEqual(len(observed), 1)
            self.assertGreater(observed[0], limit)
            self.assertLessEqual(observed[0], limit + rrp.REMOTE_HOST_REPORT_ALLOWANCE)
            self.assertLess(elapsed, limit + rrp.REMOTE_HOST_REPORT_ALLOWANCE)
            # The host still enforces the limit itself and cleaned up the tree.
            time.sleep(0.05)
            pids = json.loads(pid_file.read_text(encoding='utf-8'))
            for pid in pids:
                with self.assertRaises(ProcessLookupError):
                    os.kill(pid, 0)

    def test_host_gets_the_callers_limit(self):
        calls = []

        def capture(argv, script, timeout):
            calls.append((script, timeout))
            return subprocess.CompletedProcess(list(argv), 0, STARTED + b'S\nX 0\n', b'')

        runner = _runner(capture)
        runner(['/local/claude'], '/local/d6', {}, 20)
        self.assertEqual(_decode_payload(calls[0][0])['timeout'], 20)
        self.assertGreater(calls[0][1], 20)
        self.assertLessEqual(calls[0][1], 20 + rrp.REMOTE_HOST_REPORT_ALLOWANCE)


class BoundedWaitTests(unittest.TestCase):
    """The caller's total wait never exceeds the limit plus the allowance."""

    def test_allowance_is_small_fixed_and_positive(self):
        self.assertIs(type(rrp.REMOTE_HOST_REPORT_ALLOWANCE), float)
        self.assertIs(type(rrp.REMOTE_HOST_START_BOUND), float)
        self.assertGreater(rrp.REMOTE_HOST_START_BOUND, 0)
        # Some of the allowance is left for the host's cleanup and report
        # after its start report.
        self.assertGreater(rrp.REMOTE_HOST_REPORT_ALLOWANCE, rrp.REMOTE_HOST_START_BOUND)
        self.assertLessEqual(rrp.REMOTE_HOST_REPORT_ALLOWANCE, 120)

    def test_stated_maximum_is_limit_plus_allowance(self):
        for limit in (0.5, 3, 20, 600.0):
            with self.subTest(limit=limit):
                self.assertEqual(rrp.remote_call_max_wait(limit),
                                 float(limit) + rrp.REMOTE_HOST_REPORT_ALLOWANCE)
        for bad in (0, -1, float('nan'), float('inf'), '1', None):
            with self.subTest(bad=bad), self.assertRaises(RouteError) as ctx:
                rrp.remote_call_max_wait(bad)
            self.assertEqual(ctx.exception.code, rrp.REMOTE_RUN_INVALID)

    def test_transport_wait_carries_the_start_anchors(self):
        seen = []

        def capture(argv, _script, timeout):
            seen.append(timeout)
            return subprocess.CompletedProcess(list(argv), 0, STARTED + b'S\nX 0\n', b'')

        limit = 20
        runner = _runner(capture)
        before = time.monotonic()
        runner(['/local/claude'], '/local/d6', {}, limit)
        after = time.monotonic()
        wait = seen[0]
        self.assertIsInstance(wait, rrp.HostReportWait)
        self.assertEqual(runner.last_max_wait, limit + rrp.REMOTE_HOST_REPORT_ALLOWANCE)
        self.assertLessEqual(float(wait), runner.last_max_wait)
        self.assertGreaterEqual(wait.start_deadline, before + rrp.REMOTE_HOST_START_BOUND)
        self.assertLessEqual(wait.start_deadline, after + rrp.REMOTE_HOST_START_BOUND)
        self.assertEqual(wait.report_after_start,
                         limit + rrp.REMOTE_HOST_REPORT_ALLOWANCE - rrp.REMOTE_HOST_START_BOUND)
        self.assertLessEqual(wait.final_deadline, after + runner.last_max_wait)
        # A host that reports its start at the last moment still gets the
        # whole wait after it, and that wait ends at the fixed maximum.
        self.assertAlmostEqual(wait.start_deadline + wait.report_after_start,
                               wait.final_deadline, places=6)

    def test_transport_wait_is_limit_plus_allowance_at_most(self):
        for limit in (0.5, 3, 20, 600.0):
            with self.subTest(limit=limit):
                seen = []

                def capture(argv, _script, timeout):
                    seen.append(timeout)
                    return subprocess.CompletedProcess(list(argv), 0, STARTED + b'S\nX 0\n', b'')

                runner = _runner(capture)
                runner(['/local/claude'], '/local/d6', {}, limit)
                self.assertEqual(len(seen), 1)
                self.assertGreater(seen[0], limit)
                self.assertLessEqual(seen[0], limit + rrp.REMOTE_HOST_REPORT_ALLOWANCE)

    def test_host_that_never_answers_ends_within_limit_plus_allowance(self):
        seen = []

        def never_answers(argv, _script, timeout):
            # Like SSH: the call is cut only when the wait it was given runs out.
            seen.append(timeout)
            time.sleep(timeout)
            raise subprocess.TimeoutExpired(
                cmd=list(argv), timeout=timeout, output=STARTED + b'B boot-3938\nS\n')

        limit = 0.4
        allowance = 0.3
        with _bounds(start_bound=0.1, allowance=allowance):
            runner = _runner(never_answers)
            started = time.monotonic()
            with self.assertRaises(TimeoutError):
                runner(['/local/claude'], '/local/d6', {}, limit)
            elapsed = time.monotonic() - started
        self.assertLessEqual(seen[0], limit + allowance)
        self.assertGreaterEqual(elapsed, limit)
        # Scheduling slack only; the transport's own wait is the bound above.
        self.assertLess(elapsed, limit + allowance + 0.5)
        self.assertEqual(runner.last_cleanup_status, 'UNKNOWN')
        self.assertEqual(runner.last_launch_state, rrp.LAUNCH_STATE_LAUNCHED)
        self.assertEqual(runner.last_boot_id, 'boot-3938')

    def test_exit_report_after_the_callers_limit_is_a_confirmed_timeout(self):
        # The caller's own limit still decides the run; the allowance only
        # gives the host time to report. An exit report that arrives after
        # the caller's limit ends the call as a timeout, and since the host
        # writes it only after a confirmed cleanup, no hold is needed
        # (#3938 CI repair 2).
        seen = []

        def late_exit(argv, _script, timeout):
            seen.append(timeout)
            time.sleep(0.4)
            return subprocess.CompletedProcess(
                list(argv), 0, STARTED + b'B boot-3938\nS\nO 2\nokE 0\nX 0\n', b'')

        with _bounds(start_bound=1.0, allowance=2.0):
            runner = _runner(late_exit)
            started = time.monotonic()
            with self.assertRaises(TimeoutError):
                runner(['/local/claude'], '/local/d6', {}, 0.2)
            elapsed = time.monotonic() - started
        self.assertGreater(elapsed, 0.2)
        self.assertLessEqual(seen[0], 0.2 + 2.0)
        self.assertEqual(runner.last_cleanup_status, 'CONFIRMED')
        self.assertEqual(runner.last_boot_id, 'boot-3938')
        self.assertEqual(runner.last_launch_state, rrp.LAUNCH_STATE_LAUNCHED)

    def test_invalid_allowance_is_refused(self):
        def never_called(_argv, _script, _timeout):
            raise AssertionError('transport must not be called')

        for bad in (-1.0, float('nan'), float('inf'), '1', None):
            with self.subTest(bad=bad), mock.patch.object(rrp, 'REMOTE_HOST_REPORT_ALLOWANCE', bad):
                runner = _runner(never_called)
                with self.assertRaises(RouteError) as ctx:
                    runner(['/local/claude'], '/local/d6', {}, 10)
                self.assertEqual(ctx.exception.code, rrp.REMOTE_RUN_INVALID)

    def test_invalid_start_bound_is_refused(self):
        def never_called(_argv, _script, _timeout):
            raise AssertionError('transport must not be called')

        # The start bound must be positive and leave part of the allowance
        # for the wait after the host's start report.
        for start_bound, allowance in ((0.0, 5.0), (-1.0, 5.0), (float('nan'), 5.0),
                                       (float('inf'), 5.0), ('1', 5.0), (None, 5.0),
                                       (5.0, 5.0), (6.0, 5.0)):
            with self.subTest(start_bound=start_bound, allowance=allowance), \
                    _bounds(start_bound=start_bound, allowance=allowance):
                runner = _runner(never_called)
                with self.assertRaises(RouteError) as ctx:
                    runner(['/local/claude'], '/local/d6', {}, 10)
                self.assertEqual(ctx.exception.code, rrp.REMOTE_RUN_INVALID)
                self.assertEqual(runner.last_cleanup_status, 'UNKNOWN')
                self.assertEqual(runner.last_launch_state, rrp.LAUNCH_STATE_NOT_LAUNCHED)


class UnknownCleanupStillUnknownTests(unittest.TestCase):
    """A lost connection or a silent host still leaves the cleanup unknown."""

    def test_connection_lost_after_launch_is_unknown_cleanup(self):
        def lost(argv, _script, _timeout):
            return subprocess.CompletedProcess(
                list(argv), 255, STARTED + b'B boot-3938\nS\nO 2\nok', b'connection closed')

        runner = _runner(lost)
        with self.assertRaises(RouteError) as ctx:
            runner(['/local/claude'], '/local/d6', {}, 10)
        self.assertEqual(ctx.exception.code, rrp.REMOTE_CONNECTION_LOST)
        self.assertEqual(runner.last_cleanup_status, 'UNKNOWN')
        self.assertEqual(runner.last_launch_state, rrp.LAUNCH_STATE_LAUNCHED)

    def test_wait_cut_after_launch_without_host_report_is_unknown_cleanup(self):
        def cut(argv, _script, timeout):
            raise subprocess.TimeoutExpired(
                cmd=list(argv), timeout=timeout, output=STARTED + b'B boot-3938\nS\n')

        runner = _runner(cut)
        with self.assertRaises((RouteError, TimeoutError)):
            runner(['/local/claude'], '/local/d6', {}, 10)
        self.assertEqual(runner.last_cleanup_status, 'UNKNOWN')
        self.assertEqual(runner.last_launch_state, rrp.LAUNCH_STATE_LAUNCHED)


def _host_entry(host: str) -> dict:
    return {
        'host': host,
        'user': 'runner',
        'repo_path': '/srv/repo',
        'executable': '/usr/local/bin/claude',
        'config_dirs': {'acct-alpha': '/srv/claude/alpha'},
    }


class _DirTransport:
    """Scripted run-directory host program (prepare, collect, remove)."""

    def __init__(self):
        self.ops: list[str] = []

    def __call__(self, argv, _script, _timeout):
        words = list(argv)[list(argv).index('python3') + 5:]
        op = words[0]
        self.ops.append(op)
        if op == 'prepare':
            payload = {'ok': True, 'directory': words[3], 'commit': SHA}
        elif op == 'collect':
            payload = {'ok': True, 'entries': []}
        elif op == 'remove':
            payload = {'ok': True, 'state': 'REMOVED'}
        else:
            raise AssertionError(f'unexpected dir op {op}')
        return subprocess.CompletedProcess(list(argv), 0, json.dumps(payload).encode('utf-8'), b'')


class _HostModel:
    """A host whose clock starts ``latency`` after the call and that needs
    ``cleanup`` seconds after its limit to clean up and send its report.

    It reports its own timeout with confirmed cleanup when the caller's wait
    covers that; otherwise the call is cut before any report. Host check
    scripts (hold check, cancel claim) find the host unreachable.
    """

    def __init__(self, *, latency: float, cleanup: float, answers: bool = True):
        self.latency = latency
        self.cleanup = cleanup
        self.answers = answers
        self.run_waits: list = []
        self.host_limits: list = []

    def __call__(self, argv, script, timeout):
        if script in (rdr._HOST_HOLD_CHECK_SCRIPT, rdr._HOST_CANCEL_CLAIM_SCRIPT):
            raise ConnectionError('host unreachable')
        self.run_waits.append(timeout)
        host_limit = _decode_payload(script)['timeout']
        self.host_limits.append(host_limit)
        partial = STARTED + b'B boot-3938\nS\n'
        if self.answers and self.latency + host_limit + self.cleanup <= timeout:
            return subprocess.CompletedProcess(list(argv), 0, partial + b'T 1\n', b'')
        raise subprocess.TimeoutExpired(cmd=list(argv), timeout=timeout, output=partial)


class RemoteDeveloperRunHoldTests(unittest.TestCase):
    """Through the remote Developer run (read only here): hold or no hold."""

    def _fresh_host(self, host: str) -> Path:
        hold_path = rdr._host_hold_path(host.casefold())
        hold_path.unlink(missing_ok=True)
        self.addCleanup(lambda: hold_path.unlink(missing_ok=True))
        return hold_path

    def _run(self, host: str, transport, limit) -> dict:
        with tempfile.TemporaryDirectory() as tmp:
            d6 = Path(tmp) / 'd6'
            d6.mkdir()
            return rdr.run_remote_developer(
                host_entry=_host_entry(host),
                d6_root=d6,
                head_sha=SHA,
                ref=REF,
                write_paths=(),
                account_name='acct-alpha',
                run_fn=lambda runner, _m: runner(['/usr/local/bin/claude', '-p', 'hi'], str(d6), {}, limit),
                dir_transport=_DirTransport(),
                process_transport=transport,
            )

    def test_limit_reached_with_reachable_host_writes_no_hold(self):
        host = 'stop-timeout-reachable.example'
        hold_path = self._fresh_host(host)
        # The A5 shape: a 20 second limit, a host clock that starts after the
        # connection is up, and a host cleanup after the limit.
        model = _HostModel(latency=2.0, cleanup=1.0)
        res = self._run(host, model, 20)
        self.assertFalse(res['ok'])
        self.assertEqual(res['code'], rdr.REMOTE_RUN_TIMEOUT)
        self.assertTrue(res['process_cleanup_confirmed'])
        self.assertFalse(hold_path.exists())
        self.assertEqual(model.host_limits, [20])
        self.assertLessEqual(model.run_waits[0], 20 + rrp.REMOTE_HOST_REPORT_ALLOWANCE)

    def test_connection_lost_after_launch_still_writes_hold(self):
        host = 'stop-timeout-lost.example'
        hold_path = self._fresh_host(host)

        def lost(argv, script, _timeout):
            if script in (rdr._HOST_HOLD_CHECK_SCRIPT, rdr._HOST_CANCEL_CLAIM_SCRIPT):
                raise ConnectionError('host unreachable')
            return subprocess.CompletedProcess(
                list(argv), 255, STARTED + b'B boot-3938\nS\n', b'connection closed')

        res = self._run(host, lost, 20)
        self.assertFalse(res['ok'])
        self.assertEqual(res['code'], rdr.REMOTE_PROCESS_CLEANUP_UNCONFIRMED)
        self.assertFalse(res['process_cleanup_confirmed'])
        self.assertTrue(hold_path.exists())

    def test_host_that_never_answers_still_writes_hold(self):
        host = 'stop-timeout-silent.example'
        hold_path = self._fresh_host(host)
        model = _HostModel(latency=2.0, cleanup=1.0, answers=False)
        res = self._run(host, model, 20)
        self.assertFalse(res['ok'])
        self.assertEqual(res['code'], rdr.REMOTE_PROCESS_CLEANUP_UNCONFIRMED)
        self.assertFalse(res['process_cleanup_confirmed'])
        self.assertTrue(hold_path.exists())


class StartAnchoredRunnerTests(unittest.TestCase):
    """The default SSH transport follows the host's start report (#3718)."""

    def _call(self, transport, limit):
        runner = _runner(transport)
        started = time.monotonic()
        error = None
        try:
            runner(['/local/claude'], '/local/d6', {}, limit)
        except (RouteError, TimeoutError) as exc:
            error = exc
        return runner, error, time.monotonic() - started

    def test_late_start_within_bound_delivers_confirmed_timeout(self):
        # The host start (2.0 s) takes longer than the wait left after the
        # start bound (1.5 s): a wait counted from the call's own start, as
        # in #3938, ends before the host's report; one that follows the
        # host's start report receives it.
        start_bound, allowance, limit, start_delay = 3.0, 4.5, 1.0, 2.0
        self.assertGreater(start_delay, allowance - start_bound)
        code = _frame_host_code(start_delay=start_delay, report=b'T 1\n', report_delay=limit)
        with _bounds(start_bound=start_bound, allowance=allowance):
            runner, error, elapsed = self._call(_local_program_transport(code), limit)
        self.assertIsInstance(error, TimeoutError)
        self.assertEqual(runner.last_cleanup_status, 'CONFIRMED')
        self.assertEqual(runner.last_launch_state, rrp.LAUNCH_STATE_LAUNCHED)
        self.assertEqual(runner.last_boot_id, 'boot-3718')
        self.assertGreater(elapsed, limit + (allowance - start_bound))
        self.assertLessEqual(elapsed, runner.last_max_wait)

    def test_late_start_within_bound_with_a_normal_exit_is_returned(self):
        # A late host whose run ends well within its limit still returns its
        # result when the report arrives within the caller's own limit.
        code = _frame_host_code(start_delay=0.8, frames=b'B boot-3718\nS\nO 2\nok',
                                report=b'X 0\n')
        with _bounds(start_bound=2.0, allowance=2.5):
            runner = _runner(_local_program_transport(code))
            result = runner(['/local/claude'], '/local/d6', {}, 10)
        self.assertEqual(result, (0, b'ok', b''))
        self.assertEqual(runner.last_cleanup_status, 'CONFIRMED')

    def test_no_start_report_within_bound_is_unknown_cleanup(self):
        # The host reports its start only after the bound, then at once a
        # confirmed timeout. The caller stops at the bound and never takes
        # that late report as the host's confirmed cleanup.
        start_bound, allowance, limit = 0.5, 3.0, 1.0
        code = _frame_host_code(start_delay=1.5, report=b'T 1\n')
        with _bounds(start_bound=start_bound, allowance=allowance):
            runner, error, elapsed = self._call(_local_program_transport(code), limit)
        self.assertIsInstance(error, (RouteError, TimeoutError))
        self.assertEqual(runner.last_cleanup_status, 'UNKNOWN')
        self.assertEqual(runner.last_launch_state, rrp.LAUNCH_STATE_UNCERTAIN)
        self.assertGreaterEqual(elapsed, start_bound)
        self.assertLess(elapsed, start_bound + _SLACK)

    def test_host_that_never_starts_ends_at_the_start_bound(self):
        code = 'import sys, time\nsys.stdin.buffer.read()\ntime.sleep(30)\n'
        start_bound, allowance, limit = 0.5, 1.5, 0.5
        with _bounds(start_bound=start_bound, allowance=allowance):
            runner, error, elapsed = self._call(_local_program_transport(code), limit)
        self.assertIsInstance(error, (RouteError, TimeoutError))
        self.assertEqual(runner.last_cleanup_status, 'UNKNOWN')
        self.assertEqual(runner.last_launch_state, rrp.LAUNCH_STATE_UNCERTAIN)
        self.assertGreaterEqual(elapsed, start_bound)
        self.assertLess(elapsed, start_bound + _SLACK)

    def test_connection_lost_after_start_is_unknown_cleanup(self):
        code = _frame_host_code(start_delay=0.0, exit_code=255)
        with _bounds(start_bound=1.0, allowance=2.0):
            runner, error, _elapsed = self._call(_local_program_transport(code), 10)
        self.assertIsInstance(error, RouteError)
        self.assertEqual(error.code, rrp.REMOTE_CONNECTION_LOST)
        self.assertEqual(runner.last_cleanup_status, 'UNKNOWN')
        self.assertEqual(runner.last_launch_state, rrp.LAUNCH_STATE_LAUNCHED)
        self.assertEqual(runner.last_boot_id, 'boot-3718')

    def test_missing_timeout_report_is_unknown_cleanup(self):
        # The host starts at once, launches, then never reports: the caller
        # waits the limit plus the rest of the allowance after the start.
        start_bound, allowance, limit = 0.5, 1.0, 0.5
        code = _frame_host_code(start_delay=0.0, linger=30.0)
        with _bounds(start_bound=start_bound, allowance=allowance):
            runner, error, elapsed = self._call(_local_program_transport(code), limit)
        self.assertIsInstance(error, TimeoutError)
        self.assertEqual(runner.last_cleanup_status, 'UNKNOWN')
        self.assertEqual(runner.last_launch_state, rrp.LAUNCH_STATE_LAUNCHED)
        self.assertEqual(runner.last_boot_id, 'boot-3718')
        self.assertGreaterEqual(elapsed, limit + (allowance - start_bound))
        self.assertLessEqual(elapsed, runner.last_max_wait + _SLACK)

    def test_total_wait_never_exceeds_the_stated_maximum(self):
        start_bound, allowance, limit = 0.4, 1.0, 0.5
        hosts = {
            'never_starts': 'import sys, time\nsys.stdin.buffer.read()\ntime.sleep(30)\n',
            'starts_at_the_bound': _frame_host_code(start_delay=0.35, linger=30.0),
            'silent_after_start': _frame_host_code(start_delay=0.0, linger=30.0),
            'output_without_end': _frame_host_code(start_delay=0.0, trickle=True),
        }
        for name, code in hosts.items():
            with self.subTest(host=name), _bounds(start_bound=start_bound, allowance=allowance):
                observed = []
                stated = rrp.remote_call_max_wait(limit)
                runner, error, elapsed = self._call(
                    _local_program_transport(code, observed=observed), limit)
                self.assertIsInstance(error, (RouteError, TimeoutError))
                self.assertEqual(runner.last_max_wait, stated)
                self.assertEqual(stated, limit + allowance)
                self.assertLessEqual(float(observed[0]), stated)
                # Scheduling slack only: the transport stops at the stated
                # maximum (its last deadline) at the latest.
                self.assertLessEqual(elapsed, stated + 0.25)
                self.assertEqual(runner.last_cleanup_status, 'UNKNOWN')

    def test_real_host_script_started_late_reports_confirmed_timeout(self):
        # The real host script, started later than the wait left after the
        # start bound, still reaches its limit, cleans up its process tree
        # and reports a confirmed timeout.
        start_bound, allowance, limit, latency = 4.0, 6.0, 3.0, 2.5
        self.assertGreater(latency, allowance - start_bound)
        with tempfile.TemporaryDirectory() as tmp, tempfile.TemporaryDirectory() as site_tmp:
            tmp_path = Path(tmp)
            remote_dir = tmp_path / 'remote_work'
            remote_dir.mkdir()
            pid_file = tmp_path / 'pids.json'
            standin = _make_standin_executable(
                tmp_path,
                'long_sleep.py',
                'import json, os, subprocess, sys, time\n'
                'child = subprocess.Popen(\n'
                '    [sys.executable, "-c", "import time; time.sleep(30)"],\n'
                '    stdin=subprocess.DEVNULL,\n'
                '    stdout=subprocess.DEVNULL,\n'
                '    stderr=subprocess.DEVNULL,\n'
                '    start_new_session=True,\n'
                ')\n'
                f'open({str(pid_file)!r}, "w").write(json.dumps([os.getpid(), child.pid]))\n'
                'time.sleep(30)\n',
            )
            host_env = _standin_host_env(Path(site_tmp))
            env_patch = (
                {'PYTHONPATH': host_env['PYTHONPATH']} if 'PYTHONPATH' in host_env else {})
            runner = rrp.build_remote_runner(
                host='host.example',
                user='runner',
                remote_executable=str(standin),
                remote_dir=str(remote_dir),
                expected_executable='/local/claude',
                transport=_local_program_transport(_late_real_host_code(latency)),
            )
            started = time.monotonic()
            with _bounds(start_bound=start_bound, allowance=allowance), \
                    mock.patch.dict(os.environ, env_patch):
                with self.assertRaises(TimeoutError):
                    runner(['/local/claude'], '/local/d6', {}, limit)
            elapsed = time.monotonic() - started

            self.assertEqual(runner.last_cleanup_status, 'CONFIRMED')
            self.assertEqual(runner.last_launch_state, rrp.LAUNCH_STATE_LAUNCHED)
            self.assertLessEqual(elapsed, runner.last_max_wait)
            time.sleep(0.05)
            pids = json.loads(pid_file.read_text(encoding='utf-8'))
            for pid in pids:
                with self.assertRaises(ProcessLookupError):
                    os.kill(pid, 0)


class StartAnchoredHoldTests(unittest.TestCase):
    """Through the remote Developer run (read only here), start-anchored."""

    def _fresh_host(self, host: str) -> Path:
        hold_path = rdr._host_hold_path(host.casefold())
        hold_path.unlink(missing_ok=True)
        self.addCleanup(lambda: hold_path.unlink(missing_ok=True))
        return hold_path

    def _run(self, host: str, code: str, limit) -> dict:
        with tempfile.TemporaryDirectory() as tmp:
            d6 = Path(tmp) / 'd6'
            d6.mkdir()
            return rdr.run_remote_developer(
                host_entry=_host_entry(host),
                d6_root=d6,
                head_sha=SHA,
                ref=REF,
                write_paths=(),
                account_name='acct-alpha',
                run_fn=lambda runner, _m: runner(['/usr/local/bin/claude', '-p', 'hi'], str(d6), {}, limit),
                dir_transport=_DirTransport(),
                process_transport=_local_program_transport(code),
            )

    def test_late_start_within_bound_writes_no_hold(self):
        host = 'start-anchor-late.example'
        hold_path = self._fresh_host(host)
        start_bound, allowance, limit, start_delay = 3.0, 4.5, 1.0, 2.0
        self.assertGreater(start_delay, allowance - start_bound)
        code = _frame_host_code(start_delay=start_delay, report=b'T 1\n', report_delay=limit)
        with _bounds(start_bound=start_bound, allowance=allowance):
            res = self._run(host, code, limit)
        self.assertFalse(res['ok'])
        self.assertEqual(res['code'], rdr.REMOTE_RUN_TIMEOUT)
        self.assertTrue(res['process_cleanup_confirmed'])
        self.assertFalse(hold_path.exists())

    def test_no_start_report_within_bound_writes_hold(self):
        host = 'start-anchor-nostart.example'
        hold_path = self._fresh_host(host)
        code = _frame_host_code(start_delay=1.5, report=b'T 1\n')
        with _bounds(start_bound=0.5, allowance=3.0):
            res = self._run(host, code, 1.0)
        self.assertFalse(res['ok'])
        self.assertFalse(res['process_cleanup_confirmed'])
        self.assertTrue(hold_path.exists())

    def test_connection_lost_writes_hold(self):
        host = 'start-anchor-lost.example'
        hold_path = self._fresh_host(host)
        code = _frame_host_code(start_delay=0.0, exit_code=255)
        with _bounds(start_bound=1.0, allowance=2.0):
            res = self._run(host, code, 10)
        self.assertFalse(res['ok'])
        self.assertEqual(res['code'], rdr.REMOTE_PROCESS_CLEANUP_UNCONFIRMED)
        self.assertFalse(res['process_cleanup_confirmed'])
        self.assertTrue(hold_path.exists())

    def test_missing_timeout_report_writes_hold(self):
        host = 'start-anchor-silent.example'
        hold_path = self._fresh_host(host)
        code = _frame_host_code(start_delay=0.0, linger=30.0)
        with _bounds(start_bound=0.5, allowance=1.0):
            res = self._run(host, code, 0.5)
        self.assertFalse(res['ok'])
        self.assertEqual(res['code'], rdr.REMOTE_PROCESS_CLEANUP_UNCONFIRMED)
        self.assertFalse(res['process_cleanup_confirmed'])
        self.assertTrue(hold_path.exists())


if __name__ == '__main__':
    unittest.main()
