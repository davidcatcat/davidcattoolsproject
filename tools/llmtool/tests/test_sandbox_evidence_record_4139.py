"""#4139: the Developer record keeps the host sandbox evidence the supervisor received.

A Claude or OpenCode host run whose supervisor received the probe's evidence
ends with ``developer.sandbox_evidence``: the four points and the digest,
exactly as remote_sandbox_evidence parses them. A Mac run, a run not launched
and a host run without evidence have no such field. The store accepts the
field only in that shape and only on a Claude or OpenCode record.

Every host call goes through injected transports; no SSH, network or host
access happens. The evidence is built by remote_sandbox_evidence.build_evidence
from fixed, non-secret sandbox arguments (Owner #763 A).
"""

from __future__ import annotations

import dataclasses
import json
from pathlib import Path
import subprocess
import tempfile
import unittest
from unittest import mock

from llmtool import remote_developer_run as rdr
from llmtool import remote_sandbox_evidence as rse
from llmtool import task_store
from llmtool.errors import LLMToolError
from llmtool.opencode_direct_developer import DirectOpenCodeError

import test_opencode_remote_fallback_3987 as opencode_host
import test_opencode_remote_route_3987 as opencode_route
import test_remote_claude_route_wiring_3718 as claude_wiring
from test_remote_claude_route_wiring_3718 import setUpModule, tearDownModule

__all__ = ('setUpModule', 'tearDownModule')

FIELD = task_store.SANDBOX_EVIDENCE_FIELD
_SANDBOX_ARGS = ('--die-with-parent', '--unshare-net', '--bind', '/srv/run', '/srv/run')


def _evidence(*, writes=True, reads=True, git=True, network=True):
    return rse.build_evidence(_SANDBOX_ARGS, writes=writes, reads=reads, git=git,
                              network=network)


def _frame(evidence):
    raw = json.dumps(evidence, ensure_ascii=True, separators=(',', ':'),
                     sort_keys=True).encode('ascii')
    return b'P %d\n' % len(raw) + raw


def _with_frames(stdout, frames):
    """The host output with the next evidence frame after the boot frame, as
    the host script sends it before the launch."""
    frame = frames.pop(0) if frames else None
    if frame is None:
        return stdout
    return stdout.replace(b'B boot-1\n', b'B boot-1\n' + _frame(frame), 1)


class _ClaudeEvidenceTransport(claude_wiring._ProcessTransport):
    """The Claude test host, sending one evidence frame per run call (None: none)."""

    def __init__(self, frames, **kwargs):
        super().__init__(**kwargs)
        self.frames = list(frames)

    def __call__(self, argv, script, timeout):
        result = super().__call__(argv, script, timeout)
        if list(argv)[-1] != '-':
            return result
        return subprocess.CompletedProcess(
            result.args, result.returncode, _with_frames(result.stdout, self.frames),
            result.stderr)


class _OpenCodeEvidenceTransport(opencode_host._Process):
    """The OpenCode test host, sending one evidence frame per run call."""

    def __init__(self, frames, mode='ok'):
        super().__init__(mode)
        self.frames = list(frames)

    def __call__(self, argv, script, timeout):
        result = super().__call__(argv, script, timeout)
        if list(argv)[-1] != '-':
            return result
        return subprocess.CompletedProcess(
            result.args, result.returncode, _with_frames(result.stdout, self.frames),
            result.stderr)


class ClaudeRecordTests(claude_wiring._TmpCase):
    """Acceptance 1 and 2 on the Claude route, through the real delegate and
    the real remote run with test transports."""

    def _remote(self, process_transport, dir_transport=None):
        return claude_wiring._Run(
            self.tmp, setting=claude_wiring._remote_setting(),
            dir_transport=dir_transport or claude_wiring._DirTransport(),
            process_transport=process_transport)

    def test_a_host_run_with_evidence_records_the_received_value(self):
        evidence = _evidence(reads=False)
        for name, mode, code, state in (
                ('ok', 'ok', 0, 'DEVELOPER_RESPONDED'),
                ('failed', 'failed', 1, 'BLOCKED')):
            with self.subTest(mode=mode):
                run = claude_wiring._Run(
                    self.tmp, name=name, setting=claude_wiring._remote_setting(),
                    dir_transport=claude_wiring._DirTransport(),
                    process_transport=_ClaudeEvidenceTransport([evidence], mode=mode))
                self.assertEqual(run.run(), code)
                self.assertEqual(run.developer['state'], state)
                self.assertEqual(run.developer[FIELD], evidence)
                # The record's own store check accepts it.
                task_store._check_developer_sandbox_evidence(run.developer)

    def test_a_host_run_without_evidence_has_no_field(self):
        run = self._remote(claude_wiring._ProcessTransport())
        self.assertEqual(run.run(), 0)
        self.assertEqual(run.developer['state'], 'DEVELOPER_RESPONDED')
        self.assertNotIn(FIELD, run.developer)

    def test_a_run_not_launched_has_no_field(self):
        dir_t = claude_wiring._DirTransport(prepare=255, remove='ALREADY_GONE')
        proc_t = _ClaudeEvidenceTransport([_evidence()])
        run = self._remote(proc_t, dir_transport=dir_t)
        self.assertEqual(run.run(), 1)
        self.assertEqual(proc_t.runs, [])
        self.assertEqual(run.developer['state'], 'DEVELOPER_UNAVAILABLE')
        self.assertNotIn(FIELD, run.developer)

    def test_a_mac_run_has_no_field(self):
        requests = []
        run = claude_wiring._Run(
            self.tmp, route_runner=claude_wiring._local_runner(requests),
            dir_transport=claude_wiring._never, process_transport=claude_wiring._never)
        self.assertEqual(run.run(), 0)
        self.assertEqual(run.developer['state'], 'DEVELOPER_RESPONDED')
        self.assertNotIn(FIELD, run.developer)


class LastLaunchTests(claude_wiring._TmpCase):
    """Acceptance 5: several launches in one remote run keep the last one's evidence."""

    def _remote_result(self, name, frames):
        d6 = self.tmp / ('d6-' + name)
        d6.mkdir()
        (d6 / 'src.py').write_bytes(claude_wiring.ORIGINAL)
        (self.tmp / 'tmp').mkdir(exist_ok=True)
        transport = _ClaudeEvidenceTransport(frames)

        def run_fn(runner, _mapper):
            for _ in range(2):
                runner([claude_wiring.REMOTE_EXECUTABLE, '-p'], str(d6), None, 30)

        with mock.patch.object(tempfile, 'tempdir', str(self.tmp / 'tmp')):
            result = rdr.run_remote_developer(
                host_entry=claude_wiring._host_entry(), d6_root=d6,
                head_sha=claude_wiring.HEAD, ref=claude_wiring.BRANCH,
                write_paths=('src.py',), account_name='acct-alpha', run_fn=run_fn,
                dir_transport=claude_wiring._DirTransport(), process_transport=transport)
        self.assertEqual(len(transport.runs), 2)
        self.assertEqual(result['launch_state'], rdr.LAUNCH_STATE_LAUNCHED)
        return result

    def test_a_retry_on_the_same_host_keeps_the_last_launchs_evidence(self):
        first, last = _evidence(network=False), _evidence(git=False)
        self.assertEqual(self._remote_result('both', [first, last])['sandbox_evidence'], last)
        # A last launch whose evidence did not arrive leaves none.
        self.assertNotIn('sandbox_evidence', self._remote_result('first', [first, None]))


class OpenCodeAdapterTests(opencode_host._Case):
    """Acceptance 1 and 2 on the OpenCode adapter: the remote result's evidence
    reaches the result or error the delegate records."""

    def test_a_host_run_with_evidence_carries_the_received_value(self):
        evidence = _evidence(writes=False)
        result = self._run(dir_transport=opencode_host._Dirs(),
                           process_transport=_OpenCodeEvidenceTransport([evidence]))
        self.assertEqual(result.executed_on, 'HOST')
        self.assertEqual(result.sandbox_evidence, evidence)
        with self.assertRaises(DirectOpenCodeError) as caught:
            self._run(dir_transport=opencode_host._Dirs(),
                      process_transport=_OpenCodeEvidenceTransport([evidence], 'failed'))
        self.assertEqual(caught.exception.launch_state, rdr.LAUNCH_STATE_LAUNCHED)
        self.assertEqual(caught.exception.sandbox_evidence, evidence)

    def test_a_host_run_without_evidence_carries_none(self):
        result = self._run(dir_transport=opencode_host._Dirs(),
                           process_transport=opencode_host._Process())
        self.assertEqual(result.executed_on, 'HOST')
        self.assertIsNone(result.sandbox_evidence)

    def test_a_run_not_launched_on_the_host_then_on_the_mac_carries_none(self):
        proc_t = _OpenCodeEvidenceTransport([_evidence()])
        result = self._run(dir_transport=opencode_host._Unreachable('error'),
                           process_transport=proc_t)
        self.assertEqual(proc_t.runs, [])
        self.assertEqual(result.executed_on, 'MAC')
        self.assertIsNone(result.sandbox_evidence)


class OpenCodeRecordTests(unittest.TestCase):
    """Acceptance 1 and 2 on the OpenCode delegate's record writers."""

    def setUp(self):
        handle = tempfile.TemporaryDirectory()
        self.addCleanup(handle.cleanup)
        self.tmp = Path(handle.name).resolve()

    def _developer(self, name, outcome, *, remote=True):
        setting = (opencode_route._setting({'route': 'remote',
                                            'host_entry': opencode_route._host_entry()})
                   if remote else None)
        run = opencode_route._Dispatch(self.tmp, name=name, setting=setting, outcome=outcome)
        run.dispatch()
        return run.store.task['developer']

    def test_a_host_run_with_evidence_records_the_received_value(self):
        evidence = _evidence(git=False)
        responded = self._developer('ok', dataclasses.replace(
            opencode_route._result(), launch_state=rdr.LAUNCH_STATE_LAUNCHED,
            executed_on='HOST', executed_host='opencode-host.example',
            sandbox_evidence=evidence))
        failed = self._developer('failed', DirectOpenCodeError(
            'OPENCODE_PROVIDER_FAILED', attempted=True, cleanup_status='CONFIRMED',
            launch_state=rdr.LAUNCH_STATE_LAUNCHED, sandbox_evidence=evidence))
        self.assertEqual(responded['state'], 'DEVELOPER_RESPONDED')
        self.assertEqual(failed['state'], 'DEVELOPER_OUTCOME_UNKNOWN')
        for developer in (responded, failed):
            self.assertEqual(developer[FIELD], evidence)
            task_store._check_developer_sandbox_evidence(developer)

    def test_a_mac_run_a_run_not_launched_and_a_run_without_evidence_have_no_field(self):
        cases = (
            ('mac', opencode_route._result(), False),
            ('not-launched', DirectOpenCodeError(
                'REMOTE_SANDBOX_UNAVAILABLE', attempted=False, cleanup_status='CONFIRMED',
                launch_state=rdr.LAUNCH_STATE_NOT_LAUNCHED), True),
            ('no-evidence', dataclasses.replace(
                opencode_route._result(), launch_state=rdr.LAUNCH_STATE_LAUNCHED,
                executed_on='HOST', executed_host='opencode-host.example'), True),
        )
        for name, outcome, remote in cases:
            with self.subTest(case=name):
                self.assertNotIn(FIELD, self._developer(name, outcome, remote=remote))


class StoreFieldTests(unittest.TestCase):
    """Acceptance 3 and 4: the store's one shape and its one fixed code."""

    def _developer(self, profile='claude', **fields):
        return {'provider_profile': profile, **fields}

    def test_the_store_accepts_the_shape_on_both_routes_and_a_record_without_it(self):
        self.assertIn(FIELD, task_store._DEVELOPER_OPTIONAL_FIELDS)
        task_store._check_developer_sandbox_evidence(self._developer())
        for profile in ('claude', 'opencode'):
            with self.subTest(profile=profile):
                task_store._check_developer_sandbox_evidence(
                    self._developer(profile, sandbox_evidence=_evidence()))

    def test_the_store_refuses_any_other_shape_and_another_route(self):
        evidence = _evidence()
        missing = {key: value for key, value in evidence.items() if key != 'network'}
        cases = {
            'missing point': self._developer(sandbox_evidence=missing),
            'point not true or false': self._developer(
                sandbox_evidence=dict(evidence, reads=1)),
            'digest of the wrong form': self._developer(
                sandbox_evidence=dict(evidence, digest=evidence['digest'].upper())),
            'extra key': self._developer(sandbox_evidence=dict(evidence, host='h')),
            'another route': self._developer('agy', sandbox_evidence=evidence),
        }
        for name, developer in cases.items():
            with self.subTest(case=name):
                with self.assertRaises(LLMToolError) as caught:
                    task_store._check_developer_sandbox_evidence(developer)
                self.assertEqual(caught.exception.task_store_error_code,
                                 task_store.SANDBOX_EVIDENCE_INVALID)


if __name__ == '__main__':
    unittest.main()
