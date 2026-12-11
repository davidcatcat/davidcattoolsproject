"""#3718: a Developer run's host calls bound connect time and detect a dead peer.

Each host call is one SSH process. It carries SSH's own connection limit and
alive check on the command line, so a peer that stops answering without
closing ends the call well before the run's limit, and a host entry that uses
the user's SSH configuration gets the same protection. A live but quiet run
still answers the probes.

No SSH, network, host access or file write happens: every call goes through
an injected transport.
"""

from __future__ import annotations

import json
import subprocess
import unittest

from llmtool import remote_developer_run as rdr
from llmtool import remote_run_dir as rrd
from llmtool import remote_run_process as rrp

HOST = 'dead-peer.example'
USER = 'runner'
EXECUTABLE = '/usr/local/bin/claude'
BASE = '/tmp'
SHA = 'a' * 40
REF = 'main'
RECORD = '/tmp/llmtool-run-launch.' + '1' * 32
RUN_DIR = '/tmp/llmtool-run-dir.' + '2' * 32 + '/files'
STARTED = b'LLMTOOL_RUN_V1:STARTED\n'
FRAMES = STARTED + b'B boot-1\nS\nO 2\nokE 0\nX 0\n'

# The values the remote test route uses (its default connect timeout) or, for
# the alive check, the same probe count with a 15 s interval: three unanswered
# probes end the call after about 45 s, well under a run's default limit.
LIVENESS = (
    '-o', 'ConnectTimeout=10',
    '-o', 'ServerAliveInterval=15',
    '-o', 'ServerAliveCountMax=3',
)


def _assert_liveness(testcase, argv):
    """The liveness block is on the command line as one adjacent group."""
    argv = list(argv)
    start = argv.index('ConnectTimeout=10')
    testcase.assertEqual(tuple(argv[start - 1:start + 5]), LIVENESS)


def _dir_words(argv):
    index = list(argv).index('python3')
    return list(argv)[index + 5:]


class HostCheckTests(unittest.TestCase):
    def test_hold_check_and_cancel_claim_carry_the_bounds(self):
        for use_user_ssh_config in (False, True):
            with self.subTest(use_user_ssh_config=use_user_ssh_config):
                calls = []

                def transport(argv, script, _timeout):
                    calls.append(tuple(argv))
                    if script == rdr._HOST_HOLD_CHECK_SCRIPT:
                        payload = {'ok': True, 'state': 'REBOOTED'}
                    elif script == rdr._HOST_CANCEL_CLAIM_SCRIPT:
                        payload = {'ok': True, 'state': 'CANCELLED'}
                    else:
                        raise AssertionError('unexpected host script')
                    return subprocess.CompletedProcess(
                        argv, 0, json.dumps(payload).encode('utf-8'), b'')

                self.assertTrue(rdr._check_host_hold_clearance(
                    host=HOST,
                    user=USER,
                    port=None,
                    launch_record_path=RECORD,
                    timeout=30,
                    process_transport=transport,
                    use_user_ssh_config=use_user_ssh_config,
                ))
                self.assertEqual(rdr._attempt_cancel_claim(
                    host=HOST,
                    user=USER,
                    port=None,
                    launch_record_path=RECORD,
                    timeout=30,
                    process_transport=transport,
                    use_user_ssh_config=use_user_ssh_config,
                ), ('CANCELLED', None))

                self.assertEqual(len(calls), 2)
                for argv in calls:
                    _assert_liveness(self, argv)
                    if use_user_ssh_config:
                        self.assertNotIn('-F', argv)
                        self.assertNotIn('/dev/null', argv)
                    else:
                        self.assertIn('-F', argv)
                        self.assertIn('/dev/null', argv)


class RunBuilderTests(unittest.TestCase):
    def test_run_argv_carries_the_bounds_with_and_without_user_ssh_config(self):
        for use_user_ssh_config in (False, True):
            with self.subTest(use_user_ssh_config=use_user_ssh_config):
                calls = []

                def transport(argv, _script, _timeout):
                    calls.append(tuple(argv))
                    return subprocess.CompletedProcess(argv, 0, FRAMES, b'')

                runner = rrp.build_remote_runner(
                    host=HOST,
                    user=USER,
                    remote_executable=EXECUTABLE,
                    remote_dir=RUN_DIR,
                    expected_executable=EXECUTABLE,
                    config_dir='/srv/claude-accounts/main',
                    transport=transport,
                    use_user_ssh_config=use_user_ssh_config,
                )
                code, out, err = runner(
                    [EXECUTABLE, '-p', 'hi'], '/local/d6', {}, 30)

                # A Claude run passes the host output through the same line
                # filter the Mac run uses, which ends a non-JSON line with a
                # newline; pin the bytes that filter yields.
                self.assertEqual((code, out, err), (0, b'ok\n', b''))
                self.assertEqual(len(calls), 1)
                _assert_liveness(self, calls[0])
                if use_user_ssh_config:
                    self.assertNotIn('-F', calls[0])
                    self.assertNotIn('/dev/null', calls[0])
                else:
                    self.assertIn('-F', calls[0])
                    self.assertIn('/dev/null', calls[0])


class DirectoryBuilderTests(unittest.TestCase):
    def test_prepare_collect_and_remove_carry_the_bounds(self):
        calls = []

        def transport(argv, _script, _timeout):
            calls.append(tuple(argv))
            words = _dir_words(argv)
            op = words[0]
            if op == 'prepare':
                payload = {'ok': True, 'directory': words[3], 'commit': words[5]}
            elif op == 'collect':
                payload = {'ok': True, 'entries': []}
            elif op == 'remove':
                payload = {'ok': True, 'state': 'REMOVED'}
            else:
                raise AssertionError('unexpected directory call')
            return subprocess.CompletedProcess(
                argv, 0, json.dumps(payload).encode('utf-8'), b'')

        prepared = rrd.prepare(
            user=USER,
            host=HOST,
            repo_path='/srv/repo',
            sha=SHA,
            ref=REF,
            timeout=30,
            base=BASE,
            transport=transport,
        )
        self.assertTrue(prepared['ok'], prepared)
        directory = prepared['directory']
        self.assertEqual(rrd.collect(
            user=USER,
            host=HOST,
            repo_path='/srv/repo',
            directory=directory,
            sha=SHA,
            max_file_bytes=4096,
            max_total_bytes=65536,
            max_entries=100,
            timeout=30,
            base=BASE,
            transport=transport,
        ), {'ok': True, 'entries': []})
        self.assertEqual(rrd.remove(
            user=USER,
            host=HOST,
            directory=directory,
            timeout=30,
            base=BASE,
            transport=transport,
        ), {'ok': True, 'state': 'REMOVED'})

        self.assertEqual([_dir_words(argv)[0] for argv in calls],
                         ['prepare', 'collect', 'remove'])
        for argv in calls:
            _assert_liveness(self, argv)
            self.assertNotIn('-F', argv)
            self.assertNotIn('/dev/null', argv)


class BoundTests(unittest.TestCase):
    def test_the_liveness_window_is_well_under_a_run_limit(self):
        # No real-time margin: pin the values and the derived window.
        self.assertEqual(LIVENESS, (
            '-o', 'ConnectTimeout=10',
            '-o', 'ServerAliveInterval=15',
            '-o', 'ServerAliveCountMax=3',
        ))
        self.assertLessEqual(15 * 3, 45)
        self.assertLess(15 * 3, rdr._DEFAULT_TIMEOUT_SECONDS)


if __name__ == '__main__':
    unittest.main()
