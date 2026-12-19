"""#4202: the doctor line for the remote OpenCode CLI.

Every host call goes through an injected stand-in: no SSH, network or real
host access. Files are written only inside a temporary directory. Fixed,
non-secret values only (Owner #763 A).
"""

import base64
import io
import json
import os
import re
import stat
import subprocess
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from llmtool import developer_place_selection as selection
from llmtool import doctor
from llmtool import remote_developer_run
import test_place_catalogue as catalogue

HOST1 = 'first-opencode.example'
HOST2 = 'second-opencode.example'
USER = 'builder'
EXECUTABLE = '/opt/opencode/bin/opencode'
OPENCODE_DATA_DIR = '/srv/opencode/data'
CONFIG_DIRS = {'acct-alpha': '/srv/claude/acct-alpha'}
HOST_TEXT = 'HOST_TEXT_MARKER_4202'
PROOF_WORDS = 'commands=decided_per_run_from_host_proof'


def _host_entry(host=HOST1, **overrides):
    entry = {
        'host': host,
        'user': USER,
        'repo_path': '/srv/repo',
        'executable': EXECUTABLE,
        'config_dirs': dict(CONFIG_DIRS),
        'opencode_data_dir': OPENCODE_DATA_DIR,
    }
    entry.update(overrides)
    return entry


def _reply(**fields):
    data = {'v': 1, 'present': True, 'version': '1.2.3'}
    data.update(fields)
    return json.dumps(data, separators=(',', ':'), sort_keys=True).encode('ascii')


def _payload(script):
    match = re.search(r"b64decode\('([A-Za-z0-9+/=]+)'\)", script)
    assert match is not None
    return json.loads(base64.b64decode(match.group(1)).decode('ascii'))


def _snapshot(path):
    result = {}
    for item in [path, *path.rglob('*')]:
        info = item.lstat()
        raw = item.read_bytes() if stat.S_ISREG(info.st_mode) else None
        result[str(item.relative_to(path))] = (info.st_mode, info.st_mtime_ns, raw)
    return result


class FakeTransport:
    """Records each (argv, script, timeout) call and answers with a fixed result."""

    def __init__(self, stdout=b'', returncode=0, stderr=b'', raises=None):
        self.calls = []
        self.stdout = stdout
        self.returncode = returncode
        self.stderr = stderr
        self.raises = raises

    def __call__(self, argv, script, timeout):
        self.calls.append((tuple(argv), script, timeout))
        if self.raises is not None:
            raise self.raises
        return SimpleNamespace(stdout=self.stdout, stderr=self.stderr,
                               returncode=self.returncode)


def _never_transport(*_args, **_kwargs):
    raise AssertionError('no host call is allowed here')


def _write_json(path, value):
    path.write_text(json.dumps(value), encoding='utf-8')
    path.chmod(0o600)


def _place(name, host, *, confinement='place', route='opencode'):
    if route == 'opencode':
        routes = {'opencode': catalogue._route(signin=OPENCODE_DATA_DIR,
                                               executable=EXECUTABLE)}
    else:
        routes = {'claude': catalogue._route(signin=CONFIG_DIRS)}
    if confinement is None:
        del routes[route]['confinement']
    return catalogue._ssh_place(id=name, host=host, capacity=1, routes=routes)


def _deployment(*, order=('run-1',), commands=(), role='opencode-developer'):
    return {'roles': {role: {
        'places': list(order),
        'commands': {name: 'on' for name in commands}}}}


class DoctorRemoteOpenCodeFixture(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name).resolve()
        self.user = self.base / 'user'
        self.project = self.base / 'project'
        self.project.mkdir()
        self.state = self.base / 'state'
        self.config_dir = self.user / '.config/llmtool'
        self.config_dir.mkdir(parents=True)
        self.setting = self.config_dir / 'deployment.json'

    def write_setting(self, data):
        from test_settings_migration import write_routes
        write_routes(self.config_dir, opencode=data)

    def write_pair(self, places, deployment):
        _write_json(self.config_dir / 'places.json', {'places': places})
        _write_json(self.config_dir / 'deployment.json', deployment)

    def run_doctor_output(self, **kwargs):
        with patch('llmtool.config.Path.home', return_value=self.user), \
                patch('llmtool.config.Path.cwd', return_value=self.project), \
                patch.dict(os.environ, {'LLMTOOL_HOME': str(self.state)}, clear=True):
            return doctor.doctor_output(**kwargs)


class NoRemoteSelectionTests(DoctorRemoteOpenCodeFixture):
    def test_no_setting_and_mac_setting_give_no_line_and_no_host_call(self):
        self.assertIsNone(doctor.remote_opencode_line(
            self.setting, transport=_never_transport))
        without = self.run_doctor_output(remote=False)
        with_default = self.run_doctor_output(remote_transport=_never_transport)
        self.assertEqual(with_default, without)
        self.assertNotIn('remote_opencode_cli', with_default[0])

        self.write_setting({'route': 'mac'})
        self.assertIsNone(doctor.remote_opencode_line(
            self.setting, transport=_never_transport))
        with_mac = self.run_doctor_output(remote_transport=_never_transport)
        self.assertEqual(with_mac, without)

    def test_paired_mac_setting_gives_no_line(self):
        local = {'id': 'local', 'kind': 'local', 'capacity': 1,
                 'routes': {'opencode': {'executable': '/dev/null', 'signin': '/dev/null'}}}
        self.write_pair([local], _deployment(order=('local',)))
        self.assertIsNone(doctor.remote_opencode_line(
            self.setting, transport=_never_transport))

    def test_json_report_never_calls_the_host(self):
        self.write_setting({'route': 'remote', 'host_entry': _host_entry()})
        with patch('llmtool.config.Path.home', return_value=self.user), \
                patch('llmtool.config.Path.cwd', return_value=self.project), \
                patch.dict(os.environ, {'LLMTOOL_HOME': str(self.state)}, clear=True), \
                patch.object(doctor, 'collect_doctor_components', return_value=[]), \
                patch.object(doctor, 'remote_opencode_line', side_effect=_never_transport):
            text = doctor.doctor_json_output()[0]
        self.assertNotIn('remote_opencode_cli', text)


class OldSettingsTests(DoctorRemoteOpenCodeFixture):
    def test_single_host_present_with_version_and_sign_in_not_checked(self):
        self.write_setting({'route': 'remote', 'host_entry': _host_entry()})
        transport = FakeTransport(stdout=_reply())
        line = doctor.remote_opencode_line(self.setting, transport=transport)
        self.assertEqual(
            line,
            'remote_opencode_cli=present version=1.2.3 signed_in=not_checked '
            'code=REMOTE_CLI_PRESENT')
        self.assertEqual(len(transport.calls), 1)
        self.assertLessEqual(transport.calls[0][2], 30)

    def test_several_hosts_in_order_each_get_one_line(self):
        self.write_setting({'route': 'remote',
                            'host_entries': [_host_entry(HOST1), _host_entry(HOST2)]})
        transport = FakeTransport(stdout=_reply(version='2.0.1-rc.1'))
        line = doctor.remote_opencode_line(self.setting, transport=transport)
        self.assertEqual(line.split('\n'), [
            'remote_opencode_cli=present version=2.0.1-rc.1 signed_in=not_checked '
            'code=REMOTE_CLI_PRESENT host=' + HOST1,
            'remote_opencode_cli=present version=2.0.1-rc.1 signed_in=not_checked '
            'code=REMOTE_CLI_PRESENT host=' + HOST2,
        ])
        self.assertEqual(len(transport.calls), 2)
        for (argv, _script, _timeout), host in zip(transport.calls, (HOST1, HOST2)):
            self.assertIn(USER + '@' + host, argv)

    def test_absent_and_unreadable_version(self):
        self.write_setting({'route': 'remote', 'host_entry': _host_entry()})
        absent = doctor.remote_opencode_line(
            self.setting, transport=FakeTransport(stdout=_reply(present=False, version=None)))
        self.assertEqual(
            absent,
            'remote_opencode_cli=absent version=unknown signed_in=not_checked '
            'code=REMOTE_CLI_ABSENT')
        unknown_ver = doctor.remote_opencode_line(
            self.setting, transport=FakeTransport(stdout=_reply(present=True, version=None)))
        self.assertEqual(
            unknown_ver,
            'remote_opencode_cli=present version=unknown signed_in=not_checked '
            'code=REMOTE_CLI_PRESENT')

    def test_line_follows_claude_line_and_never_reuses_claude_setting_path(self):
        from test_settings_migration import write_routes
        claude_setting = self.config_dir / 'deployment.json'
        write_routes(self.config_dir,
                     claude={'route': 'remote', 'host_entry': _host_entry(HOST1)},
                     opencode={'route': 'remote', 'host_entry': _host_entry(HOST2)})
        transport = FakeTransport(stdout=json.dumps({
            'v': 1, 'present': True, 'version': '2.1.3',
            'status_exit': 0, 'logged_in': True}).encode('ascii'))
        # Call with a Claude-only transport shape first, then OpenCode via doctor_output
        # with distinct routes: Claude line must not be reused for OpenCode.
        opencode_transport = FakeTransport(stdout=_reply())
        with patch.object(doctor, 'remote_claude_line',
                          return_value='remote_claude_cli=present version=2.1.3 '
                                       'signed_in=yes code=REMOTE_CLI_PRESENT'):
            output, degraded, overall = self.run_doctor_output(
                route_setting_path=claude_setting,
                remote_transport=opencode_transport)
        self.assertTrue(output.endswith(
            'remote_claude_cli=present version=2.1.3 signed_in=yes code=REMOTE_CLI_PRESENT\n'
            'remote_opencode_cli=present version=1.2.3 signed_in=not_checked '
            'code=REMOTE_CLI_PRESENT\n'))
        self.assertEqual(len(opencode_transport.calls), 1)
        self.assertIn(USER + '@' + HOST2, opencode_transport.calls[0][0])
        without = self.run_doctor_output(remote=False)
        self.assertEqual((degraded, overall), without[1:])


class PairedSettingsTests(DoctorRemoteOpenCodeFixture):
    def test_paired_commands_on_probes_each_host_with_proof_words(self):
        self.write_pair(
            [_place('run-1', HOST1), _place('run-2', HOST2)],
            _deployment(order=('run-1', 'run-2'), commands=('run-1', 'run-2')))
        transport = FakeTransport(stdout=_reply())
        forbidden = AssertionError('doctor must not decide or probe for a run')
        with patch.object(selection.Selection, 'required_points', side_effect=forbidden), \
                patch.object(selection, 'record', side_effect=forbidden), \
                patch.object(selection.Selection, 'decide_from_host', side_effect=forbidden):
            line = doctor.remote_opencode_line(self.setting, transport=transport)
        self.assertEqual(len(transport.calls), 2)
        self.assertEqual(line.split('\n'), [
            'remote_opencode_cli=present version=1.2.3 signed_in=not_checked '
            'code=REMOTE_CLI_PRESENT ' + PROOF_WORDS + ' host=' + HOST1,
            'remote_opencode_cli=present version=1.2.3 signed_in=not_checked '
            'code=REMOTE_CLI_PRESENT ' + PROOF_WORDS + ' host=' + HOST2,
        ])
        for (argv, script, timeout), host in zip(transport.calls, (HOST1, HOST2)):
            self.assertIn('runner@' + host, argv)
            self.assertEqual(argv[-5:], ('python3', '-I', '-X', 'utf8', '-'))
            self.assertEqual(timeout, doctor._REMOTE_DOCTOR_TIMEOUT_SECONDS)
            self.assertNotIn('required_points', script)
            self.assertNotIn('sandbox', script)

    def test_paired_commands_off_omits_proof_words(self):
        self.write_pair(
            [_place('run-1', HOST1)],
            _deployment(order=('run-1',), commands=()))
        transport = FakeTransport(stdout=_reply())
        line = doctor.remote_opencode_line(self.setting, transport=transport)
        self.assertEqual(
            line,
            'remote_opencode_cli=present version=1.2.3 signed_in=not_checked '
            'code=REMOTE_CLI_PRESENT')
        self.assertNotIn(PROOF_WORDS, line)

    def test_refused_selection_shows_code_with_no_host_call(self):
        cases = (
            ('incomplete pair', None, _deployment(), 'SETTINGS_PAIR_INCOMPLETE'),
            ('place without route', [_place('run-1', HOST1, route='claude')],
             _deployment(), 'DEPLOYMENT_ROUTE_UNAVAILABLE'),
            ('rule refusal no proof can change', [_place('run-1', HOST1, confinement=None)],
             _deployment(commands=('run-1',)), 'PLACE_CANNOT_CONFINE_COMMANDS'),
            ('old files conflict', [_place('run-1', HOST1)],
             _deployment(), 'SETTINGS_LEGACY_CONFLICT'),
        )
        for name, places, deployment, expected in cases:
            with self.subTest(case=name), tempfile.TemporaryDirectory() as temp:
                root = Path(temp).resolve()
                path = root / 'opencode-route.json'
                if places is not None:
                    _write_json(root / 'places.json', {'places': places})
                    _write_json(root / 'deployment.json', deployment)
                else:
                    _write_json(root / 'places.json', {'places': [_place('run-1', HOST1)]})
                if name == 'old files conflict':
                    _write_json(path, {'route': 'mac'})
                line = doctor.remote_opencode_line(path, transport=_never_transport)
                self.assertEqual(
                    line,
                    'remote_opencode_cli=unknown version=unknown signed_in=not_checked '
                    'code=' + expected)
                self.assertNotIn(PROOF_WORDS, line)


class PrivacyAndScriptTests(DoctorRemoteOpenCodeFixture):
    def test_line_and_script_hold_no_setting_value_folder_or_account(self):
        hostile_account = 'acct_secret_marker'
        self.write_setting({
            'route': 'remote',
            'host_entry': _host_entry(
                config_dirs={hostile_account: '/srv/claude/' + hostile_account},
                opencode_data_dir=OPENCODE_DATA_DIR,
            ),
        })
        transport = FakeTransport(stdout=_reply())
        line = doctor.remote_opencode_line(self.setting, transport=transport)
        self.assertIn('code=REMOTE_CLI_PRESENT', line)
        argv, script, _ = transport.calls[0]
        for secret_like in (hostile_account, EXECUTABLE, OPENCODE_DATA_DIR,
                            '/srv/claude/' + hostile_account, '/srv/repo'):
            self.assertFalse(any(secret_like in item for item in argv), secret_like)
            self.assertNotIn(secret_like, script)
            self.assertNotIn(secret_like, line)
        payload = _payload(script)
        self.assertEqual(payload, {
            'executable': EXECUTABLE,
            'env_names': list(doctor._REMOTE_HOST_ENV_NAMES),
        })
        self.assertNotIn('CLAUDE_CONFIG_DIR', script)
        self.assertNotIn('XDG_DATA_HOME', script)
        self.assertNotIn('opencode_data_dir', script)

    def test_host_script_runs_version_only_and_writes_nothing(self):
        cli_path = self.base / 'bin' / 'opencode'
        cli_path.parent.mkdir()
        cli_path.write_text('not executed\n', encoding='utf-8')
        cli_path.chmod(0o700)
        script = doctor._remote_opencode_doctor_script(str(cli_path), ('PATH',))
        namespace = {'__name__': 'remote_opencode_doctor_probe'}
        exec(compile(script, 'remote_opencode_doctor_probe', 'exec'), namespace)

        calls = []

        class _FakeProc:
            def __init__(self, stdout, returncode=0):
                self.stdout = io.BytesIO(stdout)
                self._final = returncode
                self.returncode = None

            def poll(self):
                return self.returncode

            def wait(self, timeout=None):
                if self.returncode is None:
                    self.returncode = self._final
                return self.returncode

            def kill(self):
                self.returncode = -9

        def fake_popen(argv, **kwargs):
            calls.append((list(argv), kwargs))
            return _FakeProc(b'opencode v1.2.3\n', returncode=0)

        before = _snapshot(self.base)
        with patch('subprocess.Popen', fake_popen), \
                patch('subprocess.run', side_effect=AssertionError('no unbounded capture')), \
                patch('os.geteuid', return_value=1000), \
                patch.dict(os.environ, {'PATH': '/usr/bin', 'OTHER': 'x'}, clear=True):
            reply = namespace['main']()
        self.assertEqual(_snapshot(self.base), before)
        self.assertEqual([c[0] for c in calls], [[str(cli_path), '--version']])
        self.assertEqual(calls[0][1]['env'], {'PATH': '/usr/bin'})
        self.assertEqual(reply, {'v': 1, 'present': True, 'version': '1.2.3'})
        self.assertIsNone(re.search(r'(?<![A-Za-z_.])open\(', script))
        for writer in ('mkstemp', 'unlink', 'rename', 'replace(', 'mkdir', 'chmod'):
            self.assertNotIn(writer, script)

    def test_host_script_absent_and_root_refused(self):
        missing = str(self.base / 'missing' / 'opencode')
        script = doctor._remote_opencode_doctor_script(missing, ('PATH',))
        namespace = {'__name__': 'remote_opencode_doctor_probe'}
        exec(compile(script, 'remote_opencode_doctor_probe', 'exec'), namespace)

        with patch('subprocess.Popen', _never_transport), patch('os.geteuid', return_value=1000):
            self.assertEqual(namespace['main'](),
                             {'v': 1, 'present': False, 'version': None})
        with patch('subprocess.Popen', _never_transport), patch('os.geteuid', return_value=0):
            self.assertEqual(namespace['main'](), {'v': 1, 'error': 'ROOT_REFUSED'})

    def test_host_failure_and_invalid_answers_map_to_fixed_codes(self):
        self.write_setting({'route': 'remote', 'host_entry': _host_entry()})
        cases = (
            (FakeTransport(stdout=HOST_TEXT.encode(), returncode=255), 'REMOTE_HOST_UNAVAILABLE'),
            (FakeTransport(raises=subprocess.TimeoutExpired(['ssh'], 30)), 'REMOTE_DOCTOR_TIMEOUT'),
            (FakeTransport(stdout=HOST_TEXT.encode(), returncode=127), 'REMOTE_DOCTOR_HOST_FAILED'),
            (FakeTransport(stdout=b'{"v":1,"present":true,"version":"bad"}'),
             'REMOTE_DOCTOR_ANSWER_INVALID'),
            (FakeTransport(stdout=b'{"v":1,"error":"ROOT_REFUSED"}'),
             'REMOTE_DOCTOR_ROOT_REFUSED'),
        )
        for transport, expected in cases:
            with self.subTest(expected=expected):
                line = doctor.remote_opencode_line(self.setting, transport=transport)
                self.assertEqual(
                    line,
                    'remote_opencode_cli=unknown version=unknown signed_in=not_checked '
                    'code=' + expected)
                self.assertNotIn(HOST_TEXT, line)


if __name__ == '__main__':
    unittest.main()
