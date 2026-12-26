"""#4410: a failed OpenCode run on a host keeps the facts a Mac run keeps.

The real remote run is driven through the scripted transports of
test_opencode_remote_run_3987 (no SSH, network, host access or provider
process), and its error is recorded by the real OpenCode delegate with the
fake store of test_opencode_remote_route_3987. Every value is a fixed,
non-secret word (Owner #763 A); the stderr screen is the real one, and where
the module pins which function makes the excerpt it injects that function.
"""

from __future__ import annotations

import hashlib
import json
import subprocess
import unittest
from unittest import mock

from llmtool import developer_stderr
from llmtool import remote_developer_run as rdr

import test_opencode_remote_route_3987 as oc_route
import test_opencode_remote_run_3987 as oc_run

HOST = oc_run._host_entry()['host']
HOST_LINE = 'llmtool run host: ' + HOST
STDERR = b'provider stopped: the model is not available now\n'


def _lines(*events):
    return b''.join(json.dumps(event).encode('utf-8') + b'\n' for event in events)


SESSION_OUT = _lines({'type': 'step_start', 'sessionID': oc_run.SESSION},
                     {'type': 'error', 'sessionID': oc_run.SESSION,
                      'error': {'type': 'provider.free-limit'}})


class _FailingTransport(oc_run._ProcessTransport):
    """A launched CLI that ends with ``exit_code``, ``out`` and ``err``."""

    def __init__(self, exit_code, out=SESSION_OUT, err=STDERR):
        super().__init__()
        self.exit_code, self.out, self.err = exit_code, out, err

    def __call__(self, argv, script, timeout):
        if list(argv)[-1] != '-':
            return super().__call__(argv, script, timeout)
        self.runs.append(oc_run._payload(script))
        frames = (oc_run.STARTED + b'B boot-1\nS\n' +
                  b'O %d\n' % len(self.out) + self.out +
                  b'E %d\n' % len(self.err) + self.err +
                  b'X %d\n' % self.exit_code)
        return subprocess.CompletedProcess(argv, 0, frames, b'')


class _RemovalFails(oc_run._DirTransport):
    """The host cannot remove the run directory after the provider failed."""

    def __call__(self, argv, script, timeout):
        words = list(argv)[list(argv).index('python3') + 5:]
        if words[0] != 'remove':
            return super().__call__(argv, script, timeout)
        self.ops.append('remove')
        return subprocess.CompletedProcess(
            argv, 0, json.dumps({'ok': False, 'code': 'HOST_FAILED'}).encode('utf-8'), b'')


class RemoteFailureReasonTests(oc_run._RemoteCase):
    def _error(self, **kwargs):
        with self.assertRaises(oc_run.DirectOpenCodeError) as caught:
            self._run(**kwargs)
        return caught.exception

    def _record(self, error, name='a'):
        # Two named hosts open the place line (#4028), as on main.
        entries = [self.entry, dict(self.entry, host='second-host.example')]
        run = oc_route._Dispatch(
            self.tmp, name=name, outcome=error, setting=oc_route._setting(
                {'route': 'remote', 'host_entries': entries}))
        self.assertEqual(run.dispatch(), 1)
        return run.store.task['developer']

    def test_a_nonzero_exit_records_code_excerpt_hash_and_session(self):
        error = self._error(process_transport=_FailingTransport(3))
        self.assertEqual(error.direct_opencode_code, 'OPENCODE_FREE_LIMIT')
        self.assertEqual(error.launch_state, 'LAUNCHED')
        developer = self._record(error)
        self.assertEqual(developer['state'], 'DEVELOPER_OUTCOME_UNKNOWN')
        self.assertEqual(developer['error_code'], 'OPENCODE_FREE_LIMIT')
        execution = developer['execution']
        self.assertEqual(execution['process_exit_code'], 3)
        self.assertEqual(execution['stdout_sha256'],
                         hashlib.sha256(SESSION_OUT).hexdigest())
        self.assertEqual(execution['native_session_id'], oc_run.SESSION)
        self.assertEqual(execution['provider_evidence'], {'condition': 'QUOTA_EXHAUSTED'})
        self.assertEqual(developer['stderr_excerpt'],
                         HOST_LINE + '\n' + STDERR.decode('ascii').strip())

    def test_an_unreadable_output_keeps_the_same_facts(self):
        out = b'not an event\n'
        error = self._error(process_transport=_FailingTransport(0, out=out))
        self.assertEqual(error.direct_opencode_code, 'OPENCODE_OUTPUT_INVALID')
        execution = self._record(error)['execution']
        self.assertEqual(execution['process_exit_code'], 0)
        self.assertEqual(execution['stdout_sha256'], hashlib.sha256(out).hexdigest())
        self.assertIsNone(execution['native_session_id'])
        self.assertEqual(error.stderr_excerpt, STDERR.decode('ascii').strip())

    def test_an_exit_code_the_store_refuses_is_not_kept_but_the_rest_is(self):
        error = self._error(process_transport=_FailingTransport(300))
        developer = self._record(error)
        self.assertIsNone(developer['execution']['process_exit_code'])
        self.assertEqual(developer['execution']['native_session_id'], oc_run.SESSION)
        self.assertEqual(developer['stderr_excerpt'],
                         HOST_LINE + '\n' + STDERR.decode('ascii').strip())

    def test_a_remote_failure_with_another_code_keeps_nothing(self):
        error = self._error(process_transport=_FailingTransport(3),
                            dir_transport=_RemovalFails())
        self.assertNotEqual(error.direct_opencode_code, 'OPENCODE_FREE_LIMIT')
        self.assertTrue(error.attempted)
        developer = self._record(error)
        self.assertIsNone(developer['execution']['process_exit_code'])
        self.assertIsNone(developer['execution']['native_session_id'])
        self.assertIsNone(developer['execution']['stdout_sha256'])
        self.assertEqual(developer['stderr_excerpt'], HOST_LINE)

    def test_a_run_whose_provider_step_never_ran_keeps_nothing(self):
        error = self._error(process_transport=oc_run._ProcessTransport('uncertain'))
        self.assertEqual(error.direct_opencode_code, rdr.REMOTE_PROCESS_CLEANUP_UNCONFIRMED)
        developer = self._record(error)
        self.assertIsNone(developer['execution']['process_exit_code'])
        self.assertIsNone(developer['execution']['native_session_id'])
        self.assertEqual(developer['stderr_excerpt'], HOST_LINE)

    def test_an_unconfirmed_end_keeps_the_first_fixed_code_as_error_cause(self):
        error = self._error(process_transport=oc_run._ProcessTransport('uncertain'))
        self.assertEqual(error.direct_opencode_code, rdr.REMOTE_PROCESS_CLEANUP_UNCONFIRMED)
        self.assertEqual(error.underlying_code, 'REMOTE_RUN_TIMEOUT')
        developer = self._record(error, name='unconfirmed')
        self.assertEqual(developer['state'], 'DEVELOPER_OUTCOME_UNKNOWN')
        self.assertEqual(developer['error_code'], rdr.REMOTE_PROCESS_CLEANUP_UNCONFIRMED)
        self.assertEqual(developer['error_cause'], error.underlying_code)

    def test_the_excerpt_is_made_by_the_local_screen_function(self):
        screen = mock.Mock(return_value='screened words')
        with mock.patch.object(developer_stderr, 'safe_excerpt', screen):
            error = self._error(process_transport=_FailingTransport(3))
        screen.assert_called_once_with(STDERR)
        self.assertEqual(error.stderr_excerpt, 'screened words')


if __name__ == '__main__':
    unittest.main()
