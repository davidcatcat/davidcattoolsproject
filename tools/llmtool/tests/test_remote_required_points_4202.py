"""Tests for #4202: the host refuses a run whose probe did not prove a required point.

The host script runs locally through the existing host-script harness
(test_remote_launch_state_3897) with the confining stand-in sandbox tool of
test_remote_sandbox_evidence_4139, whose probe reports writes, reads and Git
as proved and the network as not proved unless the network is unshared.
"""

from __future__ import annotations

import base64
import json
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import test_remote_launch_state_3897 as sbx
import test_remote_sandbox_evidence_4139 as evidence_tests
from llmtool import remote_developer_run as rdr
from llmtool import remote_run_process as rrp
from llmtool import remote_sandbox_evidence as rse
from llmtool.developer_routes import claude as claude_route
from llmtool.developer_routes.base import RouteError


def _payload(script):
    marker = "base64.b64decode('"
    start = script.index(marker) + len(marker)
    end = script.index("'", start)
    return json.loads(base64.b64decode(script[start:end]).decode('utf-8'))


class _Recorder:
    def __init__(self):
        self.calls = []

    def __call__(self, *args):
        self.calls.append(args)
        raise AssertionError('no host call is allowed here')


class _HostRun(sbx._HoldCleanupMixin, unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.d6 = self.root / 'd6'
        self.d6.mkdir()
        self.base = self.root / 'host_base'
        self.base.mkdir()
        self.home = self.root / 'login-home'
        self.home.mkdir()
        config = self.root / 'accounts' / 'acct-alpha'
        config.mkdir(parents=True)
        self.marker = self.root / 'cli_ran.json'
        self.cli = sbx._make_cli(self.root / 'install', 'claude', self.marker)
        self.log = self.root / 'sandbox_calls.jsonl'
        (self.root / 'tools').mkdir()
        self.entry = sbx._host_entry(
            self._fresh_host(f'points-{self.id().rsplit(".", 1)[-1]}.example'.replace('_', '-')),
            executable=str(self.cli), config_dirs={'acct-alpha': str(config)})
        self.dirs = sbx._DirTransport()
        self.scripts = []

    def _transport(self, argv, script, timeout):
        if list(argv)[-1] == '-':
            self.scripts.append(script)
        return sbx._run_host_script_locally(
            argv, script, timeout, pw_dir=str(self.home), env_home=str(self.home))

    def _run(self, tool, **kwargs):
        self.seen_codes = []

        def run_fn(runner, _mapper):
            try:
                return runner([str(self.cli), '-p', 'hi'], str(self.d6), {}, 20)
            except RouteError as exc:
                self.seen_codes.append(exc.code)
                raise

        with mock.patch.object(rrp, 'SANDBOX_EXECUTABLE', str(tool)):
            return rdr.run_remote_developer(
                host_entry=self.entry, d6_root=self.d6, head_sha=sbx.SHA, ref=sbx.REF,
                write_paths=(), account_name='acct-alpha', base=str(self.base),
                run_fn=run_fn, dir_transport=self.dirs,
                process_transport=self._transport, **kwargs)

    def _probe_evidence(self):
        probe_argv = sbx._read_log(self.log)[0]['argv']
        return probe_argv[1:probe_argv.index('--')]


class HostRefusalTests(_HostRun):
    """Acceptance 1: refused before launch with the probe's evidence; else as main."""

    def test_unproved_required_point_launches_nothing_and_returns_evidence(self):
        tool = evidence_tests._make_confining_tool(self.root / 'tools', self.log)
        res = self._run(tool, required_points=frozenset({'writes', 'network'}))
        self.assertFalse(res['ok'])
        self.assertEqual(res['code'], rdr.REMOTE_BOUNDARY_UNPROVED)
        self.assertEqual(res['code'], 'REMOTE_BOUNDARY_UNPROVED')
        self.assertEqual(res['launch_state'], rdr.LAUNCH_STATE_NOT_LAUNCHED)
        self.assertTrue(res['removal_confirmed'])
        self.assertTrue(res['process_cleanup_confirmed'])
        self.assertEqual(self.seen_codes, [rdr.REMOTE_BOUNDARY_UNPROVED])
        expected = rse.build_evidence(self._probe_evidence(), writes=True, reads=True,
                                      git=True, network=False)
        self.assertEqual(res[rdr.SANDBOX_EVIDENCE_KEY], expected)
        # Only the probe ran: no Developer process, no launch record.
        self.assertEqual(len(sbx._read_log(self.log)), 1)
        self.assertFalse(self.marker.exists())
        self.assertEqual(list(self.base.glob('llmtool-run-launch.*')), [])
        self.assertEqual(self.dirs.ops, ['prepare', 'remove'])
        self.assertFalse(rdr._host_hold_path(self.entry['host'].casefold()).exists())
        payload = _payload(self.scripts[0])
        self.assertEqual(payload['required_points'], ['network', 'writes'])

    def test_every_required_point_proved_runs_as_main(self):
        tool = evidence_tests._make_confining_tool(
            self.root / 'tools', self.log, extra_probe_args=['--unshare-net'])
        res = self._run(tool, required_points=set(rrp.REQUIRED_POINT_NAMES))
        self.assertTrue(res['ok'], res)
        self.assertEqual(res['code'], rdr.REMOTE_RUN_ACCEPTED)
        self.assertEqual(res['launch_state'], rdr.LAUNCH_STATE_LAUNCHED)
        self.assertTrue(self.marker.exists())
        self.assertEqual(len(sbx._read_log(self.log)), 2)
        self.assertEqual(self.dirs.ops, ['prepare', 'collect', 'remove'])
        self.assertEqual(res[rdr.SANDBOX_EVIDENCE_KEY], rse.build_evidence(
            self._probe_evidence(), writes=True, reads=True, git=True, network=True))


class NoRequirementTests(_HostRun):
    """Acceptance 2: with no requirement what is sent and answered is as on main."""

    def test_no_requirement_sends_main_script_and_runs(self):
        tool = evidence_tests._make_confining_tool(self.root / 'tools', self.log)
        res = self._run(tool)
        self.assertTrue(res['ok'], res)
        self.assertEqual(res['launch_state'], rdr.LAUNCH_STATE_LAUNCHED)
        self.assertFalse(res[rdr.SANDBOX_EVIDENCE_KEY]['network'])
        [script] = self.scripts
        payload = _payload(script)
        self.assertNotIn('required_points', payload)
        encoded = base64.b64encode(json.dumps(
            payload, ensure_ascii=True, separators=(',', ':')).encode('ascii')).decode('ascii')
        self.assertEqual(script, rrp._REMOTE_SCRIPT_TEMPLATE.replace('__PAYLOAD_B64__', encoded, 1))
        self.assertNotIn('required_points', rrp._REMOTE_SCRIPT_TEMPLATE)
        self.assertNotIn('BOUNDARY_UNPROVED', rrp._REMOTE_SCRIPT_TEMPLATE)

    def test_refusal_frame_without_requirement_is_an_unknown_frame(self):
        evidence = rse.build_evidence(['--unshare-user'], writes=True, reads=True,
                                      git=True, network=False)
        raw = json.dumps(evidence, separators=(',', ':'), sort_keys=True).encode('ascii')
        frames = (sbx.STARTED + b'B boot-1\n' + b'P %d\n' % len(raw) + raw +
                  b'R BOUNDARY_UNPROVED\n')
        runner = sbx._runner(sbx._crafted(frames))
        with self.assertRaises(RouteError) as caught:
            runner(['/local/claude'], '/local/d6', {}, 20)
        self.assertEqual(caught.exception.code, rrp.REMOTE_CONNECTION_LOST)
        self.assertEqual(runner.last_launch_state, rrp.LAUNCH_STATE_UNCERTAIN)

        required = sbx._runner(sbx._crafted(frames), required_points={'network'})
        with self.assertRaises(RouteError) as caught:
            required(['/local/claude'], '/local/d6', {}, 20)
        self.assertEqual(caught.exception.code, rrp.REMOTE_BOUNDARY_UNPROVED)
        self.assertEqual(required.last_launch_state, rrp.LAUNCH_STATE_NOT_LAUNCHED)
        self.assertEqual(required.last_sandbox_evidence, evidence)

        # The host refuses only after writing its probe; a refusal without
        # one is not the host's and proves nothing.
        bare = sbx._runner(sbx._crafted(sbx.STARTED + b'B boot-1\nR BOUNDARY_UNPROVED\n'),
                           required_points={'network'})
        with self.assertRaises(RouteError) as caught:
            bare(['/local/claude'], '/local/d6', {}, 20)
        self.assertEqual(caught.exception.code, rrp.REMOTE_CONNECTION_LOST)
        self.assertEqual(bare.last_launch_state, rrp.LAUNCH_STATE_UNCERTAIN)


class InvalidRequirementTests(unittest.TestCase):
    """Acceptance 2: an empty, unknown or wrongly shaped requirement is refused."""

    BAD = (set(), frozenset(), {'disk'}, {'writes', 'Writes'}, {'writes', 1},
           ['writes'], ('writes',), {'writes': True}, 'writes', True)

    def test_refused_before_any_connection(self):
        for value in self.BAD:
            with self.subTest(value=value):
                transport = _Recorder()
                with self.assertRaises(RouteError) as caught:
                    sbx._runner(transport, required_points=value)
                self.assertEqual(caught.exception.code, rrp.REMOTE_RUN_INVALID)

                dirs = _Recorder()
                process = _Recorder()
                with tempfile.TemporaryDirectory() as d6:
                    res = rdr.run_remote_developer(
                        host_entry=sbx._host_entry('points-invalid.example'),
                        d6_root=d6, head_sha=sbx.SHA, ref=sbx.REF, write_paths=(),
                        account_name='acct-alpha', run_fn=lambda *_a: None,
                        dir_transport=dirs, process_transport=process,
                        required_points=value)
                self.assertEqual(res['code'], rdr.REMOTE_ARGUMENT_INVALID)
                self.assertEqual(res['launch_state'], rdr.LAUNCH_STATE_NOT_LAUNCHED)
                self.assertNotIn(rdr.SANDBOX_EVIDENCE_KEY, res)
                self.assertEqual((transport.calls, dirs.calls, process.calls), ([], [], []))


class LiteralTrueTests(unittest.TestCase):
    """Acceptance 2: the host counts a point as proved only when it is literally True."""

    def _host_check(self, payload, evidence):
        frames = []
        source = ('def check(payload, evidence):\n' + rrp._REQUIRED_POINTS_CHECK +
                  '    return None\n')
        namespace = {'_write_frame': frames.append}
        exec(compile(source, '<host check>', 'exec'), namespace)
        return namespace['check'](payload, evidence), frames

    def test_only_literal_true_proves_a_point(self):
        proved = {'writes': True, 'reads': True, 'git': True, 'network': True}
        self.assertEqual(self._host_check({'required_points': ['git', 'writes']}, proved),
                         (None, []))
        for value in (False, 1, 'true', 'True', None, [True], {'value': True}):
            with self.subTest(value=value):
                self.assertEqual(
                    self._host_check({'required_points': ['writes']},
                                     {**proved, 'writes': value}),
                    (0, [b'R BOUNDARY_UNPROVED\n']))
        self.assertEqual(
            self._host_check({'required_points': ['writes']},
                             {k: v for k, v in proved.items() if k != 'writes'}),
            (0, [b'R BOUNDARY_UNPROVED\n']))
        # A requirement that reached the host malformed is refused too.
        for bad in ([], 'writes', ['disk'], [1], None):
            with self.subTest(bad=bad):
                self.assertEqual(self._host_check({'required_points': bad}, proved),
                                 (0, [b'R BOUNDARY_UNPROVED\n']))


class NoOtherPlaceTests(unittest.TestCase):
    """Acceptance 2: the new code does not send a run to another place."""

    def test_new_code_is_not_a_fallback_code(self):
        refused = {'ok': False, 'code': rdr.REMOTE_BOUNDARY_UNPROVED, 'removal': 'REMOVED',
                   'removal_confirmed': True, 'process_cleanup_confirmed': True,
                   'launch_state': rdr.LAUNCH_STATE_NOT_LAUNCHED}
        kind, code = claude_route.remote_outcome(refused)
        self.assertEqual(code, rdr.REMOTE_BOUNDARY_UNPROVED)
        self.assertFalse(claude_route.remote_no_free_place(
            {'kind': kind, 'code': code, 'launch_state': refused['launch_state']}))
        from llmtool import opencode_direct_developer as opencode
        self.assertNotIn(rdr.REMOTE_BOUNDARY_UNPROVED, opencode._REMOTE_UNREACHABLE_CODES)
        self.assertNotIn(rdr.REMOTE_BOUNDARY_UNPROVED, opencode._REMOTE_NO_FREE_PLACE_CODES)


if __name__ == '__main__':
    unittest.main()
