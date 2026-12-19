"""#4202: the remote Claude doctor line under paired settings that need a run's proof.

Every host call goes through an injected stand-in: no SSH, network or real
host access. Files are written only inside a temporary directory. Fixed,
non-secret values only (Owner #763 A).
"""

import json
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from llmtool import developer_place_selection as selection
from llmtool import doctor
import test_place_catalogue as catalogue

HOST1 = 'first-host.example'
HOST2 = 'second-host.example'
ACCOUNT = 'acct-alpha'
PROOF_WORDS = 'commands=decided_per_run_from_host_proof'
MAIN_LINE = ('remote_claude_cli=present version=2.1.3 signed_in=yes '
             'code=REMOTE_CLI_PRESENT')


def _reply():
    return json.dumps({'v': 1, 'present': True, 'version': '2.1.3',
                       'status_exit': 0, 'logged_in': True},
                      separators=(',', ':'), sort_keys=True).encode('ascii')


class _Transport:
    """Records each host call and answers with a fixed present reply."""

    def __init__(self):
        self.calls = []

    def __call__(self, argv, script, timeout):
        self.calls.append((tuple(argv), script, timeout))
        return SimpleNamespace(returncode=0, stdout=_reply(), stderr=b'')


def _write_json(path, value):
    path.write_text(json.dumps(value), encoding='utf-8')
    path.chmod(0o600)


def _place(name, host, *, confinement='place', route_present=True):
    if route_present:
        spec = catalogue._route(signin={ACCOUNT: '/srv/claude/' + ACCOUNT})
        if confinement is None:
            del spec['confinement']
        routes = {'claude': spec}
    else:
        routes = {'opencode': catalogue._route(
            signin={ACCOUNT: '/srv/opencode/' + ACCOUNT})}
    return catalogue._ssh_place(id=name, host=host, capacity=1, routes=routes)


def _deployment(*, order=('run-1',), commands=('run-1',)):
    return {'roles': {'claude-developer': {
        'places': list(order),
        'commands': {name: 'on' for name in commands}}}}


def _write_pair(root, places, deployment):
    _write_json(root / 'places.json', {'places': places})
    _write_json(root / 'deployment.json', deployment)
    return root / 'claude-route.json'


class DoctorRemoteClaudeProofTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve()
        self.setting = self.root / 'claude-route.json'

    def _line(self, path, transport):
        return doctor.remote_claude_line(
            path, transport=transport, account_resolver=lambda: ACCOUNT)

    def test_paired_commands_on_probes_each_named_host_with_proof_words(self):
        _write_pair(
            self.root,
            [_place('run-1', HOST1), _place('run-2', HOST2)],
            _deployment(order=('run-1', 'run-2'), commands=('run-1', 'run-2')))
        transport = _Transport()
        forbidden = AssertionError('doctor must not decide or probe for a run')
        with patch.object(selection.Selection, 'required_points', side_effect=forbidden), \
                patch.object(selection, 'record', side_effect=forbidden), \
                patch.object(selection.Selection, 'decide_from_host', side_effect=forbidden):
            line = self._line(self.setting, transport)
        self.assertEqual(len(transport.calls), 2)
        self.assertEqual(line.split('\n'), [
            MAIN_LINE + ' ' + PROOF_WORDS + ' host=' + HOST1,
            MAIN_LINE + ' ' + PROOF_WORDS + ' host=' + HOST2])
        self.assertNotIn('PLACE_CANNOT_CONFINE_COMMANDS', line)
        hosts = (HOST1, HOST2)
        for (argv, script, timeout), host in zip(transport.calls, hosts):
            self.assertIn('runner@' + host, argv)
            self.assertEqual(argv[-5:], ('python3', '-I', '-X', 'utf8', '-'))
            self.assertEqual(timeout, doctor._REMOTE_DOCTOR_TIMEOUT_SECONDS)
            self.assertNotIn('required_points', script)
            self.assertNotIn('sandbox', script)

    def test_other_selection_refusals_are_shown_with_no_host_call(self):
        cases = (
            ('incomplete pair', None,
             _deployment(), 'SETTINGS_PAIR_INCOMPLETE'),
            ('place without the route', [_place('run-1', HOST1, route_present=False)],
             _deployment(), 'DEPLOYMENT_ROUTE_UNAVAILABLE'),
            ('rule refusal no proof can change', [_place('run-1', HOST1, confinement=None)],
             _deployment(), 'PLACE_CANNOT_CONFINE_COMMANDS'),
            ('old files conflict', [_place('run-1', HOST1)],
             _deployment(), 'SETTINGS_LEGACY_CONFLICT'),
        )
        for name, places, deployment, expected in cases:
            with self.subTest(case=name), tempfile.TemporaryDirectory() as temp:
                root = Path(temp).resolve()
                if places is not None:
                    path = _write_pair(root, places, deployment)
                else:
                    path = root / 'claude-route.json'
                    _write_json(root / 'places.json', {'places': [_place('run-1', HOST1)]})
                if name == 'old files conflict':
                    _write_json(path, {'route': 'mac'})
                transport = _Transport()
                line = self._line(path, transport)
                self.assertEqual(transport.calls, [])
                self.assertEqual(line, 'remote_claude_cli=unknown version=unknown '
                                       'signed_in=unknown code=' + expected)
                self.assertNotIn(PROOF_WORDS, line)

    def test_converted_settings_and_paired_without_commands_are_as_main(self):
        from test_settings_migration import write_routes
        old = self.root / 'deployment.json'
        write_routes(self.root, claude={
            'route': 'remote',
            'host_entry': {'host': HOST1, 'user': 'runner', 'repo_path': '/srv/repo',
                           'executable': '/usr/local/bin/claude',
                           'config_dirs': {ACCOUNT: '/srv/claude/' + ACCOUNT}}})
        transport = _Transport()
        old_line = self._line(old, transport)
        self.assertEqual(len(transport.calls), 1)
        self.assertEqual(old_line, MAIN_LINE)

        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            path = _write_pair(root, [_place('run-1', HOST1)], _deployment(commands=()))
            transport = _Transport()
            paired_line = self._line(path, transport)
        self.assertEqual(len(transport.calls), 1)
        self.assertEqual(paired_line, MAIN_LINE)
        self.assertNotIn(PROOF_WORDS, paired_line)


if __name__ == '__main__':
    unittest.main()
