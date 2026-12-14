"""A host runner whose caller is gone, or that is told to stop, records a confirmed cleanup (#3718).

A remote Developer run whose caller stops waiting leaves a host hold. The next
run's clearance check releases it only when the host runner left a
termination record for that launch on the same boot. The host runner already
wrote that record on the paths where it ends the run itself (its own limit, an
output limit, a normal exit). These tests pin that it also writes it when it
notices that its output pipe is closed (the caller is gone) and when it is told
to stop by SIGTERM or SIGHUP, provided the cleanup of the whole process tree is
confirmed, including a stop that lands between the spawn and the streaming
loop; that an unconfirmed cleanup still leaves no record; that the
caller's own result for the interrupted run is unchanged (cleanup unknown);
and that the unchanged clearance check answers TERMINATED for the record the
runner wrote.

The host script runs locally with a stand-in sandbox tool (as in
test_remote_run_process_3718.py) and a fixed stand-in boot id. No network is
used.
"""

from __future__ import annotations

import json
import os
import shutil
import signal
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
BOOT_ID = 'boot-local-test-1'
# Far above the time each test needs, so the host's own limit never ends the
# run: only the lost caller or the stop signal does.
RUN_LIMIT = 30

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


def _host_env(site_dir: Path, *, process_table_fails: bool = False,
              self_stop: tuple[str, int, Path] | None = None) -> dict[str, str]:
    """Environment for running a host-side script locally.

    A sitecustomize stand-in gives a fixed boot id; off Linux it also reports
    Linux and a successful prctl call. With ``process_table_fails`` the
    process table cannot be read (no /proc listing, no ps), so the host can
    never confirm its cleanup. With ``self_stop=(point, signal, pid_path)``
    the host writes the pid of its spawned sandbox child to ``pid_path`` and
    sends itself the stop signal at a fixed point between the spawn and the
    streaming loop: ``after_spawn`` right after the spawn returns,
    ``selector_setup`` while the streaming selector is set up.
    """
    lines = [
        'import builtins, io',
        '_orig_open = builtins.open',
        'def _patched_open(file, *args, **kwargs):',
        '    if file == "/proc/sys/kernel/random/boot_id":',
        f'        return io.StringIO({BOOT_ID + chr(10)!r})',
        '    return _orig_open(file, *args, **kwargs)',
        'builtins.open = _patched_open',
    ]
    if not sys.platform.startswith('linux'):
        lines += [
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
    if process_table_fails:
        lines += [
            'import os, subprocess',
            '_orig_listdir = os.listdir',
            'def _failing_listdir(path="."):',
            '    if path == "/proc":',
            '        raise PermissionError("proc unavailable")',
            '    return _orig_listdir(path)',
            'os.listdir = _failing_listdir',
            '_orig_popen = subprocess.Popen',
            'class _FailingPsProc:',
            '    pid = -1',
            '    returncode = 1',
            '    def communicate(self, *args, **kwargs):',
            '        return ("", "")',
            '    def poll(self):',
            '        return 1',
            'def _failing_popen(cmd, *args, **kwargs):',
            '    if cmd and os.path.basename(cmd[0]) == "ps":',
            '        return _FailingPsProc()',
            '    return _orig_popen(cmd, *args, **kwargs)',
            'subprocess.Popen = _failing_popen',
        ]
    if self_stop is not None:
        point, stop_signal, pid_path = self_stop
        lines += [
            'import os, selectors, subprocess',
            f'_STOP_POINT = {point!r}',
            f'_STOP_SIGNAL = {int(stop_signal)!r}',
            f'_SPAWN_PID_PATH = {str(pid_path)!r}',
            '_orig_spawn_popen = subprocess.Popen',
            'class _SpawnWatch(_orig_spawn_popen):',
            '    def __init__(self, *args, **kwargs):',
            '        super().__init__(*args, **kwargs)',
            '        if kwargs.get("start_new_session"):',
            '            with open(_SPAWN_PID_PATH, "w") as fh:',
            '                fh.write(str(self.pid))',
            '            if _STOP_POINT == "after_spawn":',
            '                os.kill(os.getpid(), _STOP_SIGNAL)',
            'subprocess.Popen = _SpawnWatch',
            '_orig_default_selector = selectors.DefaultSelector',
            'def _stopping_selector(*args, **kwargs):',
            '    if _STOP_POINT == "selector_setup":',
            '        os.kill(os.getpid(), _STOP_SIGNAL)',
            '    return _orig_default_selector(*args, **kwargs)',
            'selectors.DefaultSelector = _stopping_selector',
        ]
    (site_dir / 'sitecustomize.py').write_text('\n'.join(lines) + '\n', encoding='utf-8')
    env = dict(os.environ)
    existing = env.get('PYTHONPATH', '')
    env['PYTHONPATH'] = f'{site_dir}{os.pathsep}{existing}' if existing else str(site_dir)
    return env


def _read_until_spawn(stream) -> bytes:
    head = bytearray()
    while True:
        line = stream.readline()
        if not line:
            return bytes(head)
        head.extend(line)
        if line.startswith((b'P ', b'O ', b'E ', b'G ')):
            try:
                chunk_len = int(line[2:].decode('ascii'))
            except (UnicodeError, ValueError):
                return bytes(head)
            if chunk_len > 0:
                head.extend(stream.read(chunk_len))
            continue
        if line == b'S\n':
            return bytes(head)


def _wait_for_file(path: Path, limit: float = 10.0) -> None:
    deadline = time.monotonic() + limit
    while (not path.exists() or path.stat().st_size == 0) and time.monotonic() < deadline:
        time.sleep(0.02)


def _alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True
    return True


def _wait_gone(pids, limit: float = 5.0) -> list[int]:
    deadline = time.monotonic() + limit
    left = list(pids)
    while left and time.monotonic() < deadline:
        left = [pid for pid in left if _alive(pid)]
        if left:
            time.sleep(0.02)
    return [pid for pid in left if _alive(pid)]


class _HostRun:
    """One local host-script run whose caller is cut off on purpose."""

    def __init__(self, test: unittest.TestCase, *, mode: str, ending: str,
                 stop_signal: int | None = None, process_table_fails: bool = False,
                 stop_point: str | None = None):
        self.test = test
        self.mode = mode
        self.ending = ending
        self.stop_signal = stop_signal
        self.process_table_fails = process_table_fails
        self.stop_point = stop_point
        self.tmp = Path(tempfile.mkdtemp(prefix='disconnect-record-'))
        test.addCleanup(shutil.rmtree, str(self.tmp), True)
        self.remote_dir = self.tmp / 'remote_work'
        self.remote_dir.mkdir()
        self.launch_record = self.tmp / 'launch.json'
        self.term_record = Path(str(self.launch_record) + '.terminated')
        self.pid_file = self.tmp / 'pids.json'
        self.spawn_pid_file = self.tmp / 'spawn.pid'
        self.site_dir = self.tmp / 'site'
        self.site_dir.mkdir()
        self.hosts: list[subprocess.Popen] = []
        self.head = b''
        self.tail = b''
        test.addCleanup(self._kill_leftovers)

    def _cli_body(self) -> str:
        body = (
            'import json, os, subprocess, sys, time\n'
            'child = subprocess.Popen(\n'
            '    [sys.executable, "-c", "import time; time.sleep(60)"],\n'
            '    stdin=subprocess.DEVNULL,\n'
            '    stdout=subprocess.DEVNULL,\n'
            '    stderr=subprocess.DEVNULL,\n'
            ')\n'
            f'open({str(self.pid_file)!r}, "w").write(json.dumps([os.getpid(), child.pid]))\n'
        )
        if self.mode == 'silent':
            return body + 'time.sleep(60)\n'
        return body + (
            'while True:\n'
            '    sys.stdout.buffer.write(b"tick\\n")\n'
            '    sys.stdout.buffer.flush()\n'
            '    time.sleep(0.05)\n'
        )

    def _transport(self, argv, script, wait):
        self_stop = None
        if self.ending == 'self_stop':
            self_stop = (self.stop_point, self.stop_signal, self.spawn_pid_file)
        env = _host_env(self.site_dir, process_table_fails=self.process_table_fails,
                        self_stop=self_stop)
        proc = subprocess.Popen(
            [sys.executable, '-'],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=env,
            shell=False,
        )
        self.hosts.append(proc)
        assert proc.stdin is not None and proc.stdout is not None and proc.stderr is not None
        proc.stdin.write(script.encode('utf-8'))
        proc.stdin.close()
        if self.ending == 'self_stop':
            # The host stops itself at the chosen point (see _host_env); the
            # caller only collects what it sent.
            out, err = proc.communicate(timeout=15.0)
            self.head = out
            return subprocess.CompletedProcess(list(argv), proc.returncode, out, err)
        self.head = _read_until_spawn(proc.stdout)
        _wait_for_file(self.pid_file)
        if self.ending == 'caller_gone':
            # The caller stops waiting: its end of the output pipe closes
            # while the child is still running.
            proc.stdout.close()
            proc.stderr.close()
            raise subprocess.TimeoutExpired(cmd=list(argv), timeout=float(wait), output=self.head)
        # The runner is told to stop while the child is still running.
        proc.send_signal(self.stop_signal)
        out, err = proc.communicate(timeout=15.0)
        self.tail = out
        return subprocess.CompletedProcess(list(argv), proc.returncode, self.head + out, err)

    def run(self):
        cli = self.tmp / 'cli.py'
        cli.write_text(f'#!{sys.executable}\n{self._cli_body()}', encoding='utf-8')
        cli.chmod(0o755)
        runner = rrp.build_remote_runner(
            host='host.example',
            user='runner',
            remote_executable=str(cli),
            remote_dir=str(self.remote_dir),
            expected_executable='/local/claude',
            launch_record_path=str(self.launch_record),
            transport=self._transport,
        )
        with self.test.assertRaises(RouteError) as ctx:
            runner(['/local/claude'], '/local/d6', {}, RUN_LIMIT)
        return runner, ctx.exception

    def host(self) -> subprocess.Popen:
        self.test.assertEqual(len(self.hosts), 1)
        return self.hosts[0]

    def pids(self) -> list[int]:
        return json.loads(self.pid_file.read_text(encoding='utf-8'))

    def _kill_leftovers(self):
        for proc in self.hosts:
            if proc.poll() is None:
                proc.kill()
                proc.wait(timeout=5.0)
        if self.pid_file.exists():
            try:
                pids = json.loads(self.pid_file.read_text(encoding='utf-8'))
            except ValueError:
                pids = []
        else:
            pids = []
        if self.spawn_pid_file.exists():
            try:
                pids.append(int(self.spawn_pid_file.read_text(encoding='utf-8')))
            except ValueError:
                pass
        if pids:
            for pid in pids:
                try:
                    os.kill(pid, signal.SIGKILL)
                except OSError:
                    pass


def _local_check_transport(site_dir: Path):
    """Run the unchanged host check script locally on the record path it is given."""
    def transport(argv, script, timeout):
        env = _host_env(site_dir)
        return subprocess.run(
            [sys.executable, '-', argv[-1]],
            input=script.encode('utf-8'),
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            env=env,
            timeout=timeout,
            shell=False,
            check=False,
        )

    return transport


def _clearance(site_dir: Path, launch_record: Path) -> tuple[dict | None, bool]:
    transport = _local_check_transport(site_dir)
    answer = rdr._run_host_check_script(
        host='host.example',
        user='runner',
        port=None,
        launch_record_path=str(launch_record),
        script=rdr._HOST_HOLD_CHECK_SCRIPT,
        timeout=20,
        process_transport=transport,
    )
    cleared = rdr._check_host_hold_clearance(
        host='host.example',
        user='runner',
        port=None,
        launch_record_path=str(launch_record),
        timeout=20,
        process_transport=transport,
    )
    return answer, cleared


_STOP_SIGNALS = tuple(
    (name, getattr(signal, name)) for name in ('SIGTERM', 'SIGHUP') if hasattr(signal, name)
)


class ConfirmedCleanupRecordTests(unittest.TestCase):
    def _assert_caller_result_unchanged(self, runner, error):
        # The caller's own result for the interrupted run: no host report, so
        # the cleanup stays unknown (and the remote Developer run writes the
        # hold).
        self.assertEqual(error.code, rrp.REMOTE_CONNECTION_LOST)
        self.assertEqual(error.facts.get('result_known'), False)
        self.assertEqual(runner.last_cleanup_status, 'UNKNOWN')
        self.assertEqual(runner.last_launch_state, rrp.LAUNCH_STATE_LAUNCHED)
        self.assertEqual(runner.last_boot_id, BOOT_ID)

    def _assert_record_and_clearance(self, run: _HostRun):
        self.assertEqual(
            json.loads(run.launch_record.read_text(encoding='utf-8')),
            {'decision': 'launch', 'boot_id': BOOT_ID},
        )
        self.assertTrue(run.term_record.exists())
        self.assertEqual(
            json.loads(run.term_record.read_text(encoding='utf-8')),
            {'terminated': True, 'boot_id': BOOT_ID},
        )
        answer, cleared = _clearance(run.site_dir, run.launch_record)
        self.assertEqual(answer, {'ok': True, 'state': 'TERMINATED'})
        self.assertTrue(cleared)

    def test_closed_output_pipe_with_running_child_records_confirmed_cleanup(self):
        for mode in ('silent', 'streaming'):
            with self.subTest(mode=mode):
                run = _HostRun(self, mode=mode, ending='caller_gone')
                runner, error = run.run()
                self.assertTrue(run.head.startswith(STARTED))
                self.assertIn(f'B {BOOT_ID}\n'.encode('ascii'), run.head)
                self.assertTrue(run.head.endswith(b'S\n'))
                self._assert_caller_result_unchanged(runner, error)

                # The host noticed its lost caller long before its own limit
                # (its exit status is not pinned: a final flush to the closed
                # pipe may change it).
                run.host().wait(timeout=15.0)
                self.assertEqual(_wait_gone(run.pids()), [])
                self._assert_record_and_clearance(run)

    def test_stop_signal_with_running_child_records_confirmed_cleanup(self):
        self.assertTrue(_STOP_SIGNALS)
        for name, sig in _STOP_SIGNALS:
            with self.subTest(signal=name):
                run = _HostRun(self, mode='silent', ending='stopped', stop_signal=sig)
                runner, error = run.run()
                self._assert_caller_result_unchanged(runner, error)

                # The host ended on the stop signal itself and sent no report.
                self.assertEqual(run.host().returncode, 128 + sig)
                self.assertEqual(run.tail, b'')
                self.assertEqual(_wait_gone(run.pids()), [])
                self._assert_record_and_clearance(run)

    def test_stop_signal_between_spawn_and_streaming_loop_records_confirmed_cleanup(self):
        # Review F1 (#3718): a stop that lands after the child is spawned but
        # before the streaming loop's cleanup block (right after the spawn
        # returns, or during the selector setup) still ends with the child
        # tree gone and the termination record written.
        self.assertTrue(_STOP_SIGNALS)
        for point in ('after_spawn', 'selector_setup'):
            for name, sig in _STOP_SIGNALS:
                with self.subTest(point=point, signal=name):
                    run = _HostRun(self, mode='silent', ending='self_stop',
                                   stop_signal=sig, stop_point=point)
                    runner, error = run.run()
                    self.assertEqual(error.code, rrp.REMOTE_CONNECTION_LOST)
                    self.assertEqual(error.facts.get('result_known'), False)
                    self.assertEqual(runner.last_cleanup_status, 'UNKNOWN')
                    self.assertEqual(runner.last_boot_id, BOOT_ID)
                    self.assertTrue(run.head.startswith(STARTED))
                    if point == 'selector_setup':
                        # The spawn frame was sent; nothing followed it.
                        self.assertTrue(run.head.endswith(b'S\n'))
                        self.assertEqual(runner.last_launch_state, rrp.LAUNCH_STATE_LAUNCHED)
                    else:
                        self.assertNotIn(b'\nS\n', run.head)

                    # The host ended on the stop signal itself.
                    self.assertEqual(run.host().returncode, 128 + sig)
                    self.assertTrue(run.spawn_pid_file.exists())
                    pids = [int(run.spawn_pid_file.read_text(encoding='utf-8'))]
                    if run.pid_file.exists() and run.pid_file.stat().st_size:
                        pids += run.pids()
                    self.assertEqual(_wait_gone(pids), [])
                    self._assert_record_and_clearance(run)

    def test_unconfirmed_cleanup_on_those_paths_writes_no_record(self):
        endings = [('caller_gone', None)] + [('stopped', sig) for _name, sig in _STOP_SIGNALS]
        for ending, sig in endings:
            with self.subTest(ending=ending, signal=sig):
                run = _HostRun(self, mode='silent', ending=ending, stop_signal=sig,
                               process_table_fails=True)
                runner, error = run.run()
                self._assert_caller_result_unchanged(runner, error)

                run.host().wait(timeout=15.0)
                # The launch decision stays; no termination record is written.
                self.assertEqual(
                    json.loads(run.launch_record.read_text(encoding='utf-8')),
                    {'decision': 'launch', 'boot_id': BOOT_ID},
                )
                self.assertFalse(run.term_record.exists())
                # The unchanged clearance check keeps the hold on the same boot.
                answer, cleared = _clearance(run.site_dir, run.launch_record)
                self.assertEqual(answer, {'ok': True, 'state': 'SAME_BOOT'})
                self.assertFalse(cleared)


if __name__ == '__main__':
    unittest.main()
