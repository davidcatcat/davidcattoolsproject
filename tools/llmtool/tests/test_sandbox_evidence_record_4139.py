"""#4139: the sandbox evidence of a host run reaches the Developer record.

No SSH, network, host access or provider process: every host call goes
through the injected transports of test_remote_claude_route_wiring_3718 and
test_opencode_remote_run_3987, whose scripted host answers carry the probe's
evidence frame (``P <length>``) as the real host script writes it. The
evidence is built by remote_sandbox_evidence.build_evidence from fixed,
non-secret sandbox words (Owner #763 A).
"""

from __future__ import annotations

import dataclasses
import json
import subprocess
import tempfile
import unittest
from unittest import mock
from pathlib import Path

from llmtool import remote_developer_run as rdr
from llmtool import remote_sandbox_evidence as rse
from llmtool import task_store
from llmtool.developer_routes import run_route
from llmtool.errors import LLMToolError

import test_opencode_remote_route_3987 as oc_route
import test_opencode_remote_run_3987 as oc_run
from test_remote_claude_route_wiring_3718 import (
    REMOTE_EXECUTABLE, STARTED, _DirTransport, _ProcessTransport, _Run, _TmpCase,
    _local_runner, _never, _payload, _remote_setting, _stream, setUpModule,
    tearDownModule)

__all__ = ('setUpModule', 'tearDownModule')

FIELD = task_store.SANDBOX_EVIDENCE_FIELD
CODE = task_store.SANDBOX_EVIDENCE_INVALID
FIRST = rse.build_evidence(['--unshare-net', '--bind', 'run'],
                           writes=True, reads=True, git=True, network=True)
SECOND = rse.build_evidence(['--unshare-net', '--bind', 'other'],
                            writes=True, reads=False, git=True, network=False)


def _frame(evidence):
    data = json.dumps(evidence, separators=(',', ':'), sort_keys=True).encode('ascii')
    return b'P %d\n' % len(data) + data


class _EvidenceTransport(_ProcessTransport):
    """The Claude harness's scripted run, with one evidence frame per call.

    ``evidence`` lists what each call's host answer carries (None: no frame).
    ``refuse`` ends each call with the host's own refusal after the frame,
    before any launch, as the host script does when its launch record exists.
    """

    def __init__(self, evidence, *, refuse=False):
        super().__init__()
        self.evidence = list(evidence)
        self.refuse = refuse

    def __call__(self, argv, script, timeout):
        argv = list(argv)
        if argv[-1] != '-':
            return super().__call__(argv, script, timeout)
        payload = _payload(script)
        self.runs.append(payload)
        item = self.evidence[len(self.runs) - 1]
        proof = _frame(item) if item is not None else b''
        if self.refuse:
            return subprocess.CompletedProcess(
                argv, 0, STARTED + b'B boot-1\n' + proof + b'R LAUNCH_DECISION_EXISTS\n', b'')
        out = _stream(payload['dir'])
        frames = (STARTED + b'B boot-1\n' + proof + b'S\n' + b'O %d\n' % len(out) + out +
                  b'E 0\nX 0\n')
        return subprocess.CompletedProcess(argv, 0, frames, b'')


def _retry_runner(route, request, *, runner, **kwargs):
    """A route run that calls the host once more before its real launch."""
    runner([REMOTE_EXECUTABLE, '-p', 'first attempt'], request['root'], None, request['timeout'])
    return run_route(route, request, runner=runner, **kwargs)


class ClaudeRecordTests(_TmpCase):
    def _host(self, transport, *, name='a', route_runner=None):
        run = _Run(self.tmp, name=name, setting=_remote_setting(),
                   dir_transport=_DirTransport(), process_transport=transport,
                   route_runner=route_runner)
        return run

    def test_a_host_run_with_evidence_records_exactly_what_was_received(self):
        run = self._host(_EvidenceTransport([FIRST]))
        self.assertEqual(run.run(), 0)
        self.assertEqual(run.developer['state'], 'DEVELOPER_RESPONDED')
        self.assertEqual(run.developer[FIELD], FIRST)
        task_store._check_developer_sandbox_evidence(run.developer)

    def test_a_retry_on_the_same_host_keeps_the_last_launch_evidence(self):
        for name, sent, expected in (('a', [FIRST, SECOND], SECOND), ('b', [FIRST, None], None)):
            with self.subTest(sent=sent):
                transport = _EvidenceTransport(sent)
                run = self._host(transport, name=name, route_runner=_retry_runner)
                self.assertEqual(run.run(), 0)
                self.assertEqual(len(transport.runs), 2)
                self.assertEqual(run.developer.get(FIELD), expected)
                self.assertEqual(FIELD in run.developer, expected is not None)

    def test_a_host_run_without_evidence_records_no_field(self):
        run = self._host(_ProcessTransport())
        self.assertEqual(run.run(), 0)
        self.assertNotIn(FIELD, run.developer)

    def test_a_run_not_launched_records_no_field_although_evidence_arrived(self):
        transport = _EvidenceTransport([FIRST], refuse=True)
        run = self._host(transport)
        self.assertEqual(run.run(), 1)
        self.assertEqual(run.developer['state'], 'DEVELOPER_UNAVAILABLE')
        self.assertNotIn(FIELD, run.developer)

    def test_a_mac_run_records_no_field(self):
        run = _Run(self.tmp, setting=json.dumps({'route': 'mac'}).encode('utf-8'),
                   route_runner=_local_runner([]), dir_transport=_never,
                   process_transport=_never)
        self.assertEqual(run.run(), 0)
        self.assertNotIn(FIELD, run.developer)


class _OpenCodeTransport(oc_run._ProcessTransport):
    """The OpenCode harness's scripted run, with an evidence frame or none."""

    def __init__(self, evidence, mode='ok'):
        super().__init__(mode)
        self.evidence = evidence

    def __call__(self, argv, script, timeout):
        answer = super().__call__(argv, script, timeout)
        if list(argv)[-1] != '-' or self.evidence is None:
            return answer
        head = STARTED + b'B boot-1\n'
        return subprocess.CompletedProcess(
            answer.args, 0, head + _frame(self.evidence) + answer.stdout[len(head):], b'')


class OpenCodeRecordTests(oc_run._RemoteCase):
    def _record(self, outcome, name):
        run = oc_route._Dispatch(
            self.tmp, name=name, outcome=outcome, setting=oc_route._setting(
                {'route': 'remote', 'host_entry': self.entry}))
        run.dispatch()
        return run.store.task['developer']

    def test_a_host_run_with_evidence_records_exactly_what_was_received(self):
        result, _, _ = self._run(process_transport=_OpenCodeTransport(FIRST))
        self.assertEqual(result.sandbox_evidence, FIRST)
        developer = self._record(result, 'ok')
        self.assertEqual(developer['state'], 'DEVELOPER_RESPONDED')
        self.assertEqual(developer[FIELD], FIRST)
        task_store._check_developer_sandbox_evidence(developer)

    def test_a_launched_failure_keeps_the_evidence_too(self):
        with self.assertRaises(oc_run.DirectOpenCodeError) as caught:
            self._run(process_transport=_OpenCodeTransport(SECOND, 'failed'))
        self.assertEqual(caught.exception.sandbox_evidence, SECOND)
        developer = self._record(caught.exception, 'failed')
        self.assertEqual(developer[FIELD], SECOND)

    def test_a_host_run_without_evidence_records_no_field(self):
        result, _, _ = self._run(process_transport=_OpenCodeTransport(None))
        self.assertIsNone(result.sandbox_evidence)
        self.assertNotIn(FIELD, self._record(result, 'none'))

    def test_a_run_not_launched_and_a_mac_run_record_no_field(self):
        with self.assertRaises(oc_run.DirectOpenCodeError) as caught:
            self._run(process_transport=_OpenCodeTransport(None, 'not_started'))
        self.assertIsNone(caught.exception.sandbox_evidence)
        self.assertNotIn(FIELD, self._record(caught.exception, 'refused'))
        mac = oc_route._Dispatch(self.tmp, name='mac')
        self.assertEqual(mac.dispatch(), 0)
        self.assertNotIn(FIELD, mac.store.task['developer'])


class SupervisorResultTests(unittest.TestCase):
    """The remote run's own result: evidence only past a launch, last call wins."""

    def _remote(self, evidence, *, refuse=False, calls=1):
        handle = tempfile.TemporaryDirectory()
        self.addCleanup(handle.cleanup)
        tmp = Path(handle.name).resolve()
        (tmp / 'tmp').mkdir()
        d6 = tmp / 'd6'
        d6.mkdir()
        (d6 / 'src.py').write_bytes(b'line\n')

        def run_fn(runner, _mapper):
            for _ in range(calls):
                runner([REMOTE_EXECUTABLE, '-p', 'task'], str(d6), None, 5)
            return 'done'

        with mock.patch.object(tempfile, 'tempdir', str(tmp / 'tmp')):
            return rdr.run_remote_developer(
                host_entry={'host': 'build-host.example', 'user': 'runner',
                            'repo_path': '/srv/repo', 'executable': REMOTE_EXECUTABLE,
                            'config_dirs': {'acct-alpha': '/srv/claude/alpha'}},
                d6_root=d6, head_sha='d' * 40, ref='task-branch', write_paths=['src.py'],
                account_name='acct-alpha', run_fn=run_fn, dir_transport=_DirTransport(),
                process_transport=_EvidenceTransport(evidence, refuse=refuse))

    def test_the_last_call_that_reached_the_host_decides(self):
        remote = self._remote([FIRST, SECOND], calls=2)
        self.assertEqual(remote['launch_state'], rdr.LAUNCH_STATE_LAUNCHED)
        self.assertEqual(remote[rdr.SANDBOX_EVIDENCE_KEY], SECOND)

    def test_a_not_launched_result_has_no_evidence(self):
        remote = self._remote([FIRST], refuse=True)
        self.assertEqual(remote['launch_state'], rdr.LAUNCH_STATE_NOT_LAUNCHED)
        self.assertNotIn(rdr.SANDBOX_EVIDENCE_KEY, remote)


class StoreFieldTests(unittest.TestCase):
    def _developer(self, profile='claude', **value):
        developer = {'provider_profile': profile}
        if value:
            developer[FIELD] = value['evidence']
        return developer

    def test_the_store_accepts_the_parsed_shape_on_claude_and_opencode(self):
        self.assertIn(FIELD, task_store._DEVELOPER_OPTIONAL_FIELDS)
        for profile in ('claude', 'opencode'):
            for evidence in (FIRST, SECOND):
                with self.subTest(profile=profile, evidence=evidence):
                    task_store._check_developer_sandbox_evidence(
                        self._developer(profile, evidence=evidence))
        # A record without the field passes as on main, on any route.
        for profile in ('claude', 'opencode', 'agy', 'gw-agent'):
            task_store._check_developer_sandbox_evidence(self._developer(profile))

    def test_the_store_refuses_any_other_shape_or_route_with_one_code(self):
        missing = {key: FIRST[key] for key in FIRST if key != 'network'}
        cases = {
            'missing point': self._developer(evidence=missing),
            'point not true or false': self._developer(evidence=dict(FIRST, reads=1)),
            'digest of the wrong form': self._developer(
                evidence=dict(FIRST, digest=FIRST['digest'].upper())),
            'extra key': self._developer(evidence=dict(FIRST, place='host')),
            'other route': self._developer('agy', evidence=FIRST),
        }
        for name, developer in cases.items():
            with self.subTest(name=name):
                with self.assertRaises(LLMToolError) as caught:
                    task_store._check_developer_sandbox_evidence(developer)
                self.assertEqual(caught.exception.task_store_error_code, CODE)


if __name__ == '__main__':
    unittest.main()
