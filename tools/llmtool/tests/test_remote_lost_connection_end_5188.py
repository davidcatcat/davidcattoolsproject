"""#5188: bounded wait for cleanup confirmation after a lost remote connection."""

from __future__ import annotations

import base64
import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from llmtool import remote_developer_run as rdr
from llmtool import remote_run_process as rrp

SHA = 'a' * 40
REF = 'refs/heads/task-5188'
EXECUTABLE = '/usr/local/bin/claude'
STARTED = b'LLMTOOL_RUN_V1:STARTED\n'


class _FakeClock:
    """Deterministic clock stand-in; never sleeps in real time."""

    def __init__(self, start: float = 100.0) -> None:
        self.now = start
        self.sleeps: list[float] = []

    def monotonic(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds


def _host_entry(host: str, **overrides) -> dict:
    entry = {
        'host': host,
        'user': 'runner',
        'repo_path': '/srv/repo',
        'executable': EXECUTABLE,
        'config_dirs': {'acct-alpha': '/srv/claude/alpha'},
    }
    entry.update(overrides)
    return entry


class _ScriptedDirTransport:
    def __init__(self, *, entries=None) -> None:
        self.entries = entries if entries is not None else []
        self.ops: list[str] = []
        self.directory: str | None = None

    def __call__(self, argv, _script, _timeout):
        words = list(argv)[list(argv).index('python3') + 5:]
        op = words[0]
        self.ops.append(op)
        if op == 'prepare':
            self.directory = words[3]
            payload = {'ok': True, 'directory': self.directory, 'commit': SHA}
        elif op == 'collect':
            payload = {'ok': True, 'entries': self.entries}
        elif op == 'remove':
            payload = {'ok': True, 'state': 'REMOVED'}
        else:
            raise AssertionError(f'unexpected dir op: {op}')
        return subprocess.CompletedProcess(
            list(argv), 0, json.dumps(payload).encode('utf-8'), b'')


def _json_process(argv, payload: dict) -> subprocess.CompletedProcess:
    return subprocess.CompletedProcess(
        list(argv), 0, json.dumps(payload, separators=(',', ':')).encode('utf-8'), b'')


class LostConnectionEndTests(unittest.TestCase):
    def _fresh_host(self, name: str, places: int | None = None) -> str:
        host_key = name.casefold()
        paths = [rdr._host_hold_path(host_key)]
        if places is not None:
            paths.extend(rdr._host_hold_path(host_key, i) for i in range(places))
        for path in paths:
            path.unlink(missing_ok=True)
            self.addCleanup(lambda p=path: p.unlink(missing_ok=True))
        return name

    def _run(self, *, host: str, process_transport, dir_transport=None,
             write_paths=('work.txt',), places: int | None = None,
             ssh_config: bool | None = None, run_fn=None):
        with tempfile.TemporaryDirectory() as tmp:
            d6 = (Path(tmp).resolve()) / 'd6'
            d6.mkdir()
            (d6 / 'work.txt').write_bytes(b'original\n')
            if dir_transport is None:
                dir_transport = _ScriptedDirTransport(entries=[{
                    'path': 'work.txt',
                    'status': 'changed',
                    'kind': 'file',
                    'size': 8,
                    'executable': False,
                    'content_b64': base64.b64encode(b'changed\n').decode('ascii'),
                }])
            if run_fn is None:
                def run_fn(runner, _mapper):
                    return runner([EXECUTABLE, '-p', 'hi'], str(d6), {}, 30)
            entry_overrides: dict = {}
            if places is not None:
                entry_overrides['places'] = places
            if ssh_config is not None:
                entry_overrides['ssh_config'] = ssh_config
            entry = _host_entry(host, **entry_overrides)
            res = rdr.run_remote_developer(
                host_entry=entry,
                d6_root=d6,
                head_sha=SHA,
                ref=REF,
                write_paths=write_paths,
                account_name='acct-alpha',
                run_fn=run_fn,
                dir_transport=dir_transport,
                process_transport=process_transport,
            )
            return res, (d6 / 'work.txt').read_bytes(), dir_transport

    def test_bounds_are_fixed_and_short_against_run_timeout(self):
        self.assertGreater(rdr._CLEANUP_CONFIRMATION_POLL_SECONDS, 0)
        self.assertLessEqual(
            rdr._CLEANUP_CONFIRMATION_POLL_SECONDS,
            rdr._CLEANUP_CONFIRMATION_WAIT_SECONDS,
        )
        self.assertLess(
            rdr._CLEANUP_CONFIRMATION_WAIT_SECONDS,
            rdr._DEFAULT_TIMEOUT_SECONDS,
        )

    def test_terminated_or_rebooted_within_wait_releases_hold_and_keeps_reason(self):
        for final_state in ('TERMINATED', 'REBOOTED'):
            with self.subTest(final_state=final_state):
                host = self._fresh_host(f'lost-recover-{final_state.lower()}.example')
                clock = _FakeClock()
                hold_checks: list[str] = []
                responses = [
                    {'ok': True, 'state': 'SAME_BOOT'},
                    {'ok': True, 'state': 'SAME_BOOT'},
                    {'ok': True, 'state': final_state},
                ]

                def proc_t(argv, script, _timeout):
                    if script == rdr._HOST_CANCEL_CLAIM_SCRIPT:
                        return _json_process(argv, {'ok': True, 'state': 'LAUNCHED', 'boot_id': 'boot-1'})
                    if script == rdr._HOST_HOLD_CHECK_SCRIPT:
                        reply = responses[len(hold_checks)]
                        hold_checks.append(reply['state'])
                        return _json_process(argv, reply)
                    raise subprocess.TimeoutExpired(
                        cmd=list(argv), timeout=10, output=STARTED + b'B boot-1\nS\n')

                with mock.patch.object(rdr, 'time', clock):
                    res, work_bytes, dir_t = self._run(host=host, process_transport=proc_t)

                self.assertFalse(res['ok'])
                self.assertEqual(res['code'], rrp.REMOTE_CONNECTION_LOST)
                self.assertTrue(res['process_cleanup_confirmed'])
                self.assertTrue(res['removal_confirmed'])
                self.assertEqual(res['launch_state'], rdr.LAUNCH_STATE_LAUNCHED)
                self.assertEqual(hold_checks, ['SAME_BOOT', 'SAME_BOOT', final_state])
                self.assertEqual(len(clock.sleeps), 2)
                self.assertFalse(rdr._host_hold_path(host.casefold()).exists())
                self.assertEqual(work_bytes, b'original\n')
                self.assertEqual(dir_t.ops, ['prepare', 'remove'])

                # Next run on the same host is admitted immediately.
                admitted_dir = _ScriptedDirTransport()
                admitted = rdr.run_remote_developer(
                    host_entry=_host_entry(host),
                    d6_root=Path(tempfile.gettempdir()).resolve(),
                    head_sha=SHA,
                    ref=REF,
                    write_paths=(),
                    account_name='acct-alpha',
                    run_fn=lambda _r, _m: 'admitted',
                    dir_transport=admitted_dir,
                    process_transport=lambda argv, _s, _t: subprocess.CompletedProcess(
                        list(argv), 0, STARTED + b'B boot-1\nS\nX 0\n', b''),
                )
                self.assertTrue(admitted['ok'], admitted)

    def test_place_hold_is_released_without_touching_other_places(self):
        host = self._fresh_host('lost-place-recover.example', places=2)
        other_hold = rdr._host_hold_path(host.casefold(), 1)
        rdr._persist_host_hold(host.casefold(), {'host': host.casefold()}, place=1)
        clock = _FakeClock()
        checks = 0

        def proc_t(argv, script, _timeout):
            nonlocal checks
            if script == rdr._HOST_CANCEL_CLAIM_SCRIPT:
                return _json_process(argv, {'ok': True, 'state': 'LAUNCHED', 'boot_id': 'boot-1'})
            if script == rdr._HOST_HOLD_CHECK_SCRIPT:
                checks += 1
                state = 'SAME_BOOT' if checks == 1 else 'TERMINATED'
                return _json_process(argv, {'ok': True, 'state': state})
            raise subprocess.TimeoutExpired(
                cmd=list(argv), timeout=10, output=STARTED + b'B boot-1\nS\n')

        with mock.patch.object(rdr, 'time', clock):
            res, _, _ = self._run(host=host, process_transport=proc_t, places=2)

        self.assertEqual(res['code'], rrp.REMOTE_CONNECTION_LOST)
        self.assertTrue(res['process_cleanup_confirmed'])
        self.assertFalse(rdr._host_hold_path(host.casefold(), 0).exists())
        self.assertTrue(other_hold.exists())

    def test_caught_runner_error_keeps_real_failure_reason(self):
        host = self._fresh_host('lost-caught-error.example')
        clock = _FakeClock()

        def proc_t(argv, script, _timeout):
            if script == rdr._HOST_CANCEL_CLAIM_SCRIPT:
                return _json_process(argv, {'ok': True, 'state': 'LAUNCHED', 'boot_id': 'boot-1'})
            if script == rdr._HOST_HOLD_CHECK_SCRIPT:
                return _json_process(argv, {'ok': True, 'state': 'TERMINATED'})
            raise subprocess.TimeoutExpired(
                cmd=list(argv), timeout=10, output=STARTED + b'B boot-1\nS\n')

        def catching_run_fn(runner, _mapper):
            try:
                runner([EXECUTABLE, '-p', 'hi'], '.', {}, 30)
            except Exception:
                return 'swallowed'

        with mock.patch.object(rdr, 'time', clock):
            res, work_bytes, dir_t = self._run(
                host=host, process_transport=proc_t, run_fn=catching_run_fn)

        self.assertFalse(res['ok'])
        self.assertEqual(res['code'], rrp.REMOTE_CONNECTION_LOST)
        self.assertTrue(res['process_cleanup_confirmed'])
        self.assertEqual(res['launch_state'], rdr.LAUNCH_STATE_LAUNCHED)
        self.assertEqual(work_bytes, b'original\n')
        self.assertEqual(dir_t.ops, ['prepare', 'remove'])
        self.assertFalse(rdr._host_hold_path(host.casefold()).exists())

    def test_same_boot_until_wait_expires_keeps_unconfirmed_and_hold(self):
        host = self._fresh_host('lost-timeout-same-boot.example')
        clock = _FakeClock()
        checks = 0

        def proc_t(argv, script, _timeout):
            nonlocal checks
            if script == rdr._HOST_CANCEL_CLAIM_SCRIPT:
                return _json_process(argv, {'ok': True, 'state': 'LAUNCHED', 'boot_id': 'boot-1'})
            if script == rdr._HOST_HOLD_CHECK_SCRIPT:
                checks += 1
                return _json_process(argv, {'ok': True, 'state': 'SAME_BOOT'})
            raise subprocess.TimeoutExpired(
                cmd=list(argv), timeout=10, output=STARTED + b'B boot-1\nS\n')

        with mock.patch.object(rdr, 'time', clock):
            res, work_bytes, dir_t = self._run(host=host, process_transport=proc_t)

        self.assertFalse(res['ok'])
        self.assertEqual(res['code'], rdr.REMOTE_PROCESS_CLEANUP_UNCONFIRMED)
        self.assertFalse(res['process_cleanup_confirmed'])
        self.assertEqual(res['underlying_code'], rrp.REMOTE_CONNECTION_LOST)
        self.assertEqual(res['launch_state'], rdr.LAUNCH_STATE_LAUNCHED)
        self.assertTrue(rdr._host_hold_path(host.casefold()).exists())
        self.assertEqual(work_bytes, b'original\n')
        self.assertEqual(dir_t.ops, ['prepare', 'remove'])
        self.assertGreater(checks, 1)
        self.assertAlmostEqual(sum(clock.sleeps), rdr._CLEANUP_CONFIRMATION_WAIT_SECONDS)

    def test_unreachable_or_unexpected_or_non_proof_answers_keep_hold_without_waiting(self):
        non_proof_cases = (
            ('unreachable_timeout', subprocess.TimeoutExpired(cmd=['ssh'], timeout=10)),
            ('unreachable_error', ConnectionError('refused')),
            ('nonzero_exit', subprocess.CompletedProcess(['ssh'], 1, b'', b'err')),
            ('silence', subprocess.CompletedProcess(['ssh'], 0, b'', b'')),
            ('malformed_json', subprocess.CompletedProcess(['ssh'], 0, b'not-json', b'')),
            ('error_payload', _json_process(['ssh'], {'ok': False, 'code': 'BOOT_ID_UNAVAILABLE'})),
            ('missing_record', _json_process(['ssh'], {'ok': True, 'state': 'RECORD_ABSENT'})),
            ('empty_process_list', _json_process(['ssh'], {'ok': True, 'state': 'NO_PROCESSES'})),
            ('cancelled_after_launch', _json_process(['ssh'], {'ok': True, 'state': 'CANCELLED'})),
        )
        for label, outcome in non_proof_cases:
            with self.subTest(case=label):
                host = self._fresh_host(
                    f'lost-nonproof-{label.replace("_", "-")}.example')
                clock = _FakeClock()

                def proc_t(argv, script, _timeout, out=outcome):
                    if script == rdr._HOST_CANCEL_CLAIM_SCRIPT:
                        return _json_process(argv, {'ok': True, 'state': 'LAUNCHED', 'boot_id': 'boot-1'})
                    if script == rdr._HOST_HOLD_CHECK_SCRIPT:
                        if isinstance(out, BaseException):
                            raise out
                        return out
                    raise subprocess.TimeoutExpired(
                        cmd=list(argv), timeout=10, output=STARTED + b'B boot-1\nS\n')

                with mock.patch.object(rdr, 'time', clock):
                    res, work_bytes, _ = self._run(host=host, process_transport=proc_t)

                self.assertEqual(res['code'], rdr.REMOTE_PROCESS_CLEANUP_UNCONFIRMED)
                self.assertFalse(res['process_cleanup_confirmed'])
                self.assertEqual(res['launch_state'], rdr.LAUNCH_STATE_LAUNCHED)
                self.assertTrue(rdr._host_hold_path(host.casefold()).exists())
                self.assertEqual(clock.sleeps, [])
                self.assertEqual(work_bytes, b'original\n')

    def test_ssh_config_hold_checks_are_bounded_by_remaining_wait(self):
        host = self._fresh_host('lost-ssh-config-bounded-wait.example')
        clock = _FakeClock()
        wait_start: float | None = None
        recorded_calls: list[tuple[float, float]] = []

        def proc_t(argv, script, call_timeout):
            nonlocal wait_start
            if script == rdr._HOST_CANCEL_CLAIM_SCRIPT:
                return _json_process(argv, {'ok': True, 'state': 'LAUNCHED', 'boot_id': 'boot-1'})
            if script == rdr._HOST_HOLD_CHECK_SCRIPT:
                if wait_start is None:
                    wait_start = clock.now
                time_left = (wait_start + rdr._CLEANUP_CONFIRMATION_WAIT_SECONDS) - clock.now
                recorded_calls.append((call_timeout, time_left))
                if len(recorded_calls) == 1:
                    clock.now += 4.0
                    return _json_process(argv, {'ok': True, 'state': 'SAME_BOOT'})
                clock.now += call_timeout
                raise subprocess.TimeoutExpired(cmd=list(argv), timeout=call_timeout)
            raise subprocess.TimeoutExpired(
                cmd=list(argv), timeout=10, output=STARTED + b'B boot-1\nS\n')

        with mock.patch.object(rdr, 'time', clock):
            res, work_bytes, dir_t = self._run(
                host=host,
                process_transport=proc_t,
                ssh_config=True,
            )

        self.assertEqual(len(recorded_calls), 2)
        for call_timeout, time_left in recorded_calls:
            self.assertLessEqual(call_timeout, time_left)
        self.assertIsNotNone(wait_start)
        assert wait_start is not None
        self.assertLessEqual(clock.now - wait_start, rdr._CLEANUP_CONFIRMATION_WAIT_SECONDS)
        self.assertFalse(res['ok'])
        self.assertEqual(res['code'], rdr.REMOTE_PROCESS_CLEANUP_UNCONFIRMED)
        self.assertFalse(res['process_cleanup_confirmed'])
        self.assertEqual(res['underlying_code'], rrp.REMOTE_CONNECTION_LOST)
        self.assertTrue(rdr._host_hold_path(host.casefold()).exists())
        self.assertEqual(work_bytes, b'original\n')
        self.assertEqual(dir_t.ops, ['prepare', 'remove'])

    def test_normal_and_never_started_runs_do_not_check_hold_or_wait(self):
        cases = (
            ('normal_exit', STARTED + b'B boot-1\nS\nO 2\nokE 0\nX 0\n', True, rdr.REMOTE_RUN_ACCEPTED),
            ('prelaunch_refusal', STARTED + b'B boot-1\nR SANDBOX_UNAVAILABLE\n', False, rrp.REMOTE_SANDBOX_UNAVAILABLE),
        )
        for label, frames, expected_ok, expected_code in cases:
            with self.subTest(case=label):
                host = self._fresh_host(
                    f'no-wait-{label.replace("_", "-")}.example')
                clock = _FakeClock()
                seen_scripts: list[str] = []

                def proc_t(argv, script, _timeout, payload=frames):
                    seen_scripts.append(script)
                    return subprocess.CompletedProcess(list(argv), 0, payload, b'')

                with mock.patch.object(rdr, 'time', clock):
                    res, _, _ = self._run(
                        host=host,
                        process_transport=proc_t,
                        dir_transport=_ScriptedDirTransport(entries=[]),
                        write_paths=(),
                    )

                self.assertEqual(res['ok'], expected_ok)
                self.assertEqual(res['code'], expected_code)
                self.assertEqual(len(seen_scripts), 1)
                self.assertNotIn(rdr._HOST_HOLD_CHECK_SCRIPT, seen_scripts)
                self.assertNotIn(rdr._HOST_CANCEL_CLAIM_SCRIPT, seen_scripts)
                self.assertEqual(clock.sleeps, [])

        # Lost connection before launch where cancel claim wins -> no hold-check wait.
        host = self._fresh_host('no-wait-cancelled-claim.example')
        clock = _FakeClock()
        seen_scripts = []

        def cancelled_proc_t(argv, script, _timeout):
            seen_scripts.append(script)
            if script == rdr._HOST_CANCEL_CLAIM_SCRIPT:
                return _json_process(argv, {'ok': True, 'state': 'CANCELLED'})
            raise ConnectionError('dropped before launch')

        with mock.patch.object(rdr, 'time', clock):
            res, _, _ = self._run(host=host, process_transport=cancelled_proc_t)

        self.assertFalse(res['ok'])
        self.assertEqual(res['code'], rrp.REMOTE_CONNECTION_FAILED)
        self.assertTrue(res['process_cleanup_confirmed'])
        self.assertEqual(len(seen_scripts), 2)
        self.assertNotIn(rdr._HOST_HOLD_CHECK_SCRIPT, seen_scripts)
        self.assertEqual(clock.sleeps, [])


if __name__ == '__main__':
    unittest.main()
