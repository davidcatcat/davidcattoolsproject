"""#3987: a host entry may state that its host needs the user's SSH configuration.

Every host call goes through an injected transport: no SSH, network or host
access happens. Files are written only inside temporary directories.
"""

from __future__ import annotations

import json
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from llmtool import remote_developer_run as rdr
from llmtool import remote_run_process as rrp

SHA = 'a' * 40
REF = 'refs/heads/task-3987'
EXECUTABLE = '/usr/local/bin/claude'
STARTED = b'LLMTOOL_RUN_V1:STARTED\n'


def _host_entry(**overrides):
    entry = {
        'host': 'build-host.example',
        'user': 'runner',
        'repo_path': '/srv/repo',
        'executable': EXECUTABLE,
        'config_dirs': {'acct-alpha': '/srv/claude/alpha'},
    }
    entry.update(overrides)
    return entry


def _words(argv):
    return list(argv)[list(argv).index('python3') + 5:]


class _DirTransport:
    """The real directory steps' argv, with a fixed successful answer."""

    def __init__(self):
        self.calls = []
        self.timeouts = []
        self.directory = None

    def __call__(self, argv, script, timeout):
        del script
        words = _words(argv)
        op = words[0]
        self.calls.append((op, tuple(argv)))
        self.timeouts.append((op, timeout))
        if op == 'prepare':
            self.directory = words[3]
            payload = {'ok': True, 'directory': self.directory, 'commit': SHA}
        elif op == 'collect':
            payload = {'ok': True, 'entries': []}
        elif op == 'remove':
            payload = {'ok': True, 'state': 'REMOVED'}
        else:
            raise AssertionError(op)
        return subprocess.CompletedProcess(
            argv, 0, json.dumps(payload).encode('utf-8'), b'')


def _frames():
    return STARTED + b'B boot-3987\nS\nO 2\nokE 0\nX 0\n'


class _ProcessTransport:
    def __init__(self):
        self.calls = []

    def __call__(self, argv, script, timeout):
        self.calls.append((tuple(argv), script, timeout))
        if script == rdr._HOST_HOLD_CHECK_SCRIPT:
            payload = b'{"ok":true,"state":"REBOOTED"}\n'
            return subprocess.CompletedProcess(argv, 0, payload, b'')
        return subprocess.CompletedProcess(argv, 0, _frames(), b'')


def _persist_hold(host):
    host_key = host.casefold()
    hold_path = rdr._host_hold_path(host_key)
    hold_path.unlink(missing_ok=True)
    rdr._persist_host_hold(host_key, {
        'host': host_key,
        'user': 'runner',
        'remote_dir': '/tmp/llmtool-run-dir.' + '0' * 32 + '/files',
        'base': '/tmp',
        'launch_record_path': '/tmp/llmtool-run-launch.' + '1' * 32,
    })
    return hold_path


def _run_with_hold(host, *, ssh_config, timeout, process_transport):
    entry = _host_entry(host=host)
    if ssh_config is not None:
        entry['ssh_config'] = ssh_config
    hold_path = _persist_hold(host)
    try:
        with tempfile.TemporaryDirectory() as tmp:
            d6 = Path(tmp) / 'd6'
            d6.mkdir()
            result = rdr.run_remote_developer(
                host_entry=entry,
                d6_root=d6,
                head_sha=SHA,
                ref=REF,
                write_paths=(),
                account_name='acct-alpha',
                run_fn=lambda runner, _m: runner([EXECUTABLE, '-p', 'hi'], str(d6), {}, 30),
                timeout=timeout,
                dir_transport=_DirTransport(),
                process_transport=process_transport,
            )
    finally:
        hold_path.unlink(missing_ok=True)
    return result


class StatedSshConfigFirstConnectionWaitTest(unittest.TestCase):
    def test_hold_check_first_connection_gets_the_run_wait(self):
        host = 'ssh-config-hold-wait.example'
        proc_t = _ProcessTransport()
        result = _run_with_hold(
            host, ssh_config=True, timeout=90, process_transport=proc_t)
        self.assertTrue(result['ok'], result)
        hold_timeouts = [timeout for _argv, script, timeout in proc_t.calls
                         if script == rdr._HOST_HOLD_CHECK_SCRIPT]
        self.assertEqual(hold_timeouts, [90])

    def test_prepare_first_connection_gets_the_run_wait_without_a_hold(self):
        host = 'ssh-config-prepare-wait.example'
        with tempfile.TemporaryDirectory() as tmp:
            d6 = Path(tmp) / 'd6'
            d6.mkdir()
            dir_t = _DirTransport()
            result = rdr.run_remote_developer(
                host_entry=_host_entry(host=host, ssh_config=True),
                d6_root=d6,
                head_sha=SHA,
                ref=REF,
                write_paths=(),
                account_name='acct-alpha',
                run_fn=lambda runner, _m: runner([EXECUTABLE, '-p', 'hi'], str(d6), {}, 30),
                timeout=90,
                dir_transport=dir_t,
                process_transport=_ProcessTransport(),
            )
        self.assertTrue(result['ok'], result)
        self.assertEqual(dir_t.timeouts[0], ('prepare', 90))

    def test_default_hold_check_keeps_the_short_check_limit(self):
        for ssh_config in (None, False):
            with self.subTest(ssh_config=ssh_config):
                host = f'default-hold-wait-{ssh_config}.example'
                proc_t = _ProcessTransport()
                result = _run_with_hold(
                    host, ssh_config=ssh_config, timeout=90, process_transport=proc_t)
                self.assertTrue(result['ok'], result)
                hold_calls = [(argv, timeout) for argv, script, timeout in proc_t.calls
                              if script == rdr._HOST_HOLD_CHECK_SCRIPT]
                self.assertEqual([timeout for _argv, timeout in hold_calls], [30])
                self.assertIn('-F', hold_calls[0][0])
                self.assertIn('/dev/null', hold_calls[0][0])


class StatedSshConfigCancelClaimTest(unittest.TestCase):
    def _run_with_failing_launch(self, host, *, ssh_config):
        calls = []
        entry = _host_entry(host=host)
        if ssh_config is not None:
            entry['ssh_config'] = ssh_config

        def transport(argv, script, timeout):
            calls.append((tuple(argv), script, timeout))
            if script == rdr._HOST_CANCEL_CLAIM_SCRIPT:
                payload = b'{"ok":true,"state":"CANCELLED"}\n'
                return subprocess.CompletedProcess(argv, 0, payload, b'')
            raise ConnectionError('synthetic launch transport failure')

        hold_path = rdr._host_hold_path(host.casefold())
        hold_path.unlink(missing_ok=True)
        try:
            with tempfile.TemporaryDirectory() as tmp:
                d6 = Path(tmp) / 'd6'
                d6.mkdir()
                result = rdr.run_remote_developer(
                    host_entry=entry,
                    d6_root=d6,
                    head_sha=SHA,
                    ref=REF,
                    write_paths=(),
                    account_name='acct-alpha',
                    run_fn=lambda runner, _m: runner([EXECUTABLE, '-p', 'hi'], str(d6), {}, 30),
                    dir_transport=_DirTransport(),
                    process_transport=transport,
                )
        finally:
            hold_path.unlink(missing_ok=True)
        return result, calls

    def test_stated_host_cancel_claim_uses_the_user_ssh_config(self):
        host = 'ssh-config-cancel-claim.example'
        result, calls = self._run_with_failing_launch(host, ssh_config=True)
        self.assertFalse(result['ok'])
        self.assertEqual(result['code'], rrp.REMOTE_CONNECTION_FAILED)
        claims = [argv for argv, script, _timeout in calls
                  if script == rdr._HOST_CANCEL_CLAIM_SCRIPT]
        self.assertEqual(len(claims), 1)
        self.assertIn(f'runner@{host}', claims[0])
        self.assertNotIn('-F', claims[0])
        self.assertNotIn('/dev/null', claims[0])

    def test_default_cancel_claim_keeps_the_isolated_configuration(self):
        for ssh_config in (None, False):
            with self.subTest(ssh_config=ssh_config):
                host = f'default-cancel-claim-{ssh_config}.example'
                result, calls = self._run_with_failing_launch(host, ssh_config=ssh_config)
                self.assertFalse(result['ok'])
                self.assertEqual(result['code'], rrp.REMOTE_CONNECTION_FAILED)
                claims = [argv for argv, script, _timeout in calls
                          if script == rdr._HOST_CANCEL_CLAIM_SCRIPT]
                self.assertEqual(len(claims), 1)
                self.assertIn(f'runner@{host}', claims[0])
                self.assertIn('-F', claims[0])
                self.assertIn('/dev/null', claims[0])


class StatedSshConfigStepsTest(unittest.TestCase):
    def test_every_step_of_one_run_uses_the_user_ssh_config(self):
        host = 'ssh-config-every-step.example'
        host_key = host.casefold()
        hold_path = rdr._host_hold_path(host_key)
        hold_path.unlink(missing_ok=True)
        self.addCleanup(lambda: hold_path.unlink(missing_ok=True))
        rdr._persist_host_hold(host_key, {
            'host': host_key,
            'user': 'runner',
            'remote_dir': '/tmp/llmtool-run-dir.' + '0' * 32 + '/files',
            'base': '/tmp',
            'launch_record_path': '/tmp/llmtool-run-launch.' + '1' * 32,
        })

        with tempfile.TemporaryDirectory() as tmp:
            d6 = Path(tmp) / 'd6'
            d6.mkdir()
            dir_t = _DirTransport()
            proc_t = _ProcessTransport()

            def run_fn(runner, _mapper):
                return runner([EXECUTABLE, '-p', 'hi'], str(d6), {}, 30)

            result = rdr.run_remote_developer(
                host_entry=_host_entry(host=host, ssh_config=True),
                d6_root=d6,
                head_sha=SHA,
                ref=REF,
                write_paths=(),
                account_name='acct-alpha',
                run_fn=run_fn,
                dir_transport=dir_t,
                process_transport=proc_t,
            )

        self.assertTrue(result['ok'], result)
        self.assertEqual([op for op, _argv in dir_t.calls],
                         ['prepare', 'collect', 'remove'])
        hold_calls = [call for call in proc_t.calls
                      if call[1] == rdr._HOST_HOLD_CHECK_SCRIPT]
        run_calls = [call for call in proc_t.calls
                     if call[1] != rdr._HOST_HOLD_CHECK_SCRIPT]
        self.assertEqual(len(hold_calls), 1)
        self.assertEqual(len(run_calls), 1)
        for _op, argv in dir_t.calls:
            self.assertIn(f'runner@{host}', argv)
        for argv, _script, _timeout in proc_t.calls:
            self.assertIn(f'runner@{host}', argv)
        for argv in [argv for _op, argv in dir_t.calls] + [c[0] for c in proc_t.calls]:
            self.assertNotIn('-F', argv)
            self.assertNotIn('/dev/null', argv)


class OtherEntriesUnchangedTest(unittest.TestCase):
    def test_default_entry_keeps_the_process_isolation_and_directory_usage(self):
        for ssh_config in (None, False):
            with self.subTest(ssh_config=ssh_config):
                host = f'default-{ssh_config}.example'
                with tempfile.TemporaryDirectory() as tmp:
                    d6 = Path(tmp) / 'd6'
                    d6.mkdir()
                    dir_t = _DirTransport()
                    proc_t = _ProcessTransport()
                    entry = _host_entry(host=host)
                    if ssh_config is not None:
                        entry['ssh_config'] = ssh_config

                    result = rdr.run_remote_developer(
                        host_entry=entry,
                        d6_root=d6,
                        head_sha=SHA,
                        ref=REF,
                        write_paths=(),
                        account_name='acct-alpha',
                        run_fn=lambda runner, _m: runner(
                            [EXECUTABLE, '-p', 'hi'], str(d6), {}, 30),
                        dir_transport=dir_t,
                        process_transport=proc_t,
                    )

                self.assertTrue(result['ok'], result)
                self.assertEqual(len(proc_t.calls), 1)
                for argv, _script, _timeout in proc_t.calls:
                    self.assertIn('-F', argv)
                    self.assertIn('/dev/null', argv)
                # The directory steps already used the user's configuration.
                for _op, argv in dir_t.calls:
                    self.assertNotIn('-F', argv)
                    self.assertNotIn('/dev/null', argv)

    def test_default_entry_keeps_the_original_start_bound(self):
        observed = {}

        def transport(argv, _script, timeout):
            observed['wait'] = timeout
            return subprocess.CompletedProcess(argv, 0, _frames(), b'')

        runner = rrp.build_remote_runner(
            host='default-wait.example',
            user='runner',
            remote_executable='/usr/bin/claude',
            remote_dir='/tmp/run',
            expected_executable='/local/claude',
            transport=transport,
        )
        with mock.patch.object(rrp.time, 'monotonic', return_value=100.0):
            code, _out, _err = runner(['/local/claude'], '/local/d6', {}, 90)

        self.assertEqual(code, 0)
        wait = observed['wait']
        self.assertIsInstance(wait, rrp.HostReportWait)
        self.assertEqual(wait.start_deadline, 100.0 + rrp.REMOTE_HOST_START_BOUND)
        self.assertEqual(
            wait.report_after_start,
            90.0 + rrp.REMOTE_HOST_REPORT_ALLOWANCE - rrp.REMOTE_HOST_START_BOUND)
        self.assertEqual(
            runner.last_max_wait, 90.0 + rrp.REMOTE_HOST_REPORT_ALLOWANCE)


class StatedSshConfigWaitTest(unittest.TestCase):
    def test_first_connection_waits_the_call_limit_before_the_run(self):
        observed = {}

        def transport(argv, _script, timeout):
            observed['wait'] = timeout
            return subprocess.CompletedProcess(argv, 0, _frames(), b'')

        runner = rrp.build_remote_runner(
            host='ssh-config-wait.example',
            user='runner',
            remote_executable='/usr/bin/claude',
            remote_dir='/tmp/run',
            expected_executable='/local/claude',
            transport=transport,
            use_user_ssh_config=True,
        )
        with mock.patch.object(rrp.time, 'monotonic', return_value=100.0):
            code, _out, _err = runner(['/local/claude'], '/local/d6', {}, 90)

        self.assertEqual(code, 0)
        wait = observed['wait']
        self.assertIsInstance(wait, rrp.HostReportWait)
        self.assertEqual(wait.start_deadline, 100.0 + 90)
        self.assertEqual(
            wait.report_after_start,
            90.0 + rrp.REMOTE_HOST_REPORT_ALLOWANCE)
        self.assertEqual(
            wait.final_deadline,
            100.0 + 2 * 90 + rrp.REMOTE_HOST_REPORT_ALLOWANCE)
        self.assertEqual(
            runner.last_max_wait,
            2 * 90 + rrp.REMOTE_HOST_REPORT_ALLOWANCE)


class WrongValueTest(unittest.TestCase):
    def test_wrong_ssh_config_value_is_refused_before_any_connection(self):
        with tempfile.TemporaryDirectory() as tmp:
            d6 = Path(tmp) / 'd6'
            d6.mkdir()
            for bad in ('yes', 1, 0, None, [], {}):
                with self.subTest(ssh_config=bad):
                    dir_t = _DirTransport()
                    proc_t = _ProcessTransport()
                    result = rdr.run_remote_developer(
                        host_entry=_host_entry(ssh_config=bad),
                        d6_root=d6,
                        head_sha=SHA,
                        ref=REF,
                        write_paths=(),
                        account_name='acct-alpha',
                        run_fn=lambda _r, _m: AssertionError('must not run'),
                        dir_transport=dir_t,
                        process_transport=proc_t,
                    )
                    self.assertFalse(result['ok'])
                    self.assertEqual(result['code'], rdr.REMOTE_HOST_ENTRY_INVALID)
                    self.assertEqual(dir_t.calls, [])
                    self.assertEqual(proc_t.calls, [])


if __name__ == '__main__':
    unittest.main()
