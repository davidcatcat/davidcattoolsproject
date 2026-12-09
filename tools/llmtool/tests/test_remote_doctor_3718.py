"""#3718 R-4: the doctor line for the remote Claude CLI.

Every host call goes through an injected (or patched) transport: no real SSH,
network or host access. Files are written only inside a temporary directory.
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
from contextlib import redirect_stderr, redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from llmtool import cli, doctor
from llmtool import remote_developer_run, remote_run_process
from llmtool.developer_routes import claude as claude_route

HOST = 'devbox.example'
USER = 'builder'
EXECUTABLE = '/opt/claude/bin/claude'
CONFIG_DIRS = {'main': '/srv/claude-config/main', 'alt': '/srv/claude-config/alt'}
# Host text that must never reach the doctor output.
HOST_TEXT = 'HOST_TEXT_MARKER_3718'
_SSH_HARDENING = ('BatchMode=yes', 'ForwardAgent=no', 'ForwardX11=no',
                  'ClearAllForwardings=yes', 'PermitLocalCommand=no')


def _host_entry(**overrides):
    entry = {'host': HOST, 'user': USER, 'repo_path': '/srv/repo',
             'executable': EXECUTABLE, 'config_dirs': dict(CONFIG_DIRS)}
    entry.update(overrides)
    return entry


def _reply(**fields):
    data = {'v': 1, 'present': True, 'version': '2.1.3', 'status_exit': 0,
            'logged_in': True}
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


class RemoteDoctorFixture(unittest.TestCase):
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
        self.setting = self.config_dir / 'claude-route.json'

    def write_setting(self, data):
        text = data if type(data) is str else json.dumps(data)
        self.setting.write_text(text, encoding='utf-8')

    def write_remote(self, **overrides):
        self.write_setting({'route': 'remote', 'host_entry': _host_entry(**overrides)})

    def environment(self):
        return (patch('llmtool.config.Path.home', return_value=self.user),
                patch('llmtool.config.Path.cwd', return_value=self.project),
                patch.dict(os.environ, {'LLMTOOL_HOME': str(self.state)}, clear=True))

    def run_doctor_output(self, **kwargs):
        home, cwd, env = self.environment()
        with home, cwd, env:
            return doctor.doctor_output(**kwargs)

    def invoke(self, argv=('doctor',)):
        out, err = io.StringIO(), io.StringIO()
        home, cwd, env = self.environment()
        with home, cwd, env, redirect_stdout(out), redirect_stderr(err):
            status = cli.main(list(argv))
        return status, out.getvalue(), err.getvalue()

    def remote_line(self, transport, account='main'):
        return doctor.remote_claude_line(self.setting, transport=transport,
                                         account_resolver=lambda: account)


class NoRemoteSelectionTests(RemoteDoctorFixture):
    def _assert_unchanged(self):
        with patch.object(remote_run_process, '_ssh_transport', _never_transport):
            for argv in (('doctor',), ('doctor', '--strict')):
                with patch.object(doctor, 'remote_claude_line', return_value=None):
                    baseline = self.invoke(argv)
                result = self.invoke(argv)
                self.assertEqual(result, baseline)
                self.assertNotIn('remote_claude_cli', result[1] + result[2])

    def test_no_setting_leaves_doctor_output_and_exit_status_unchanged(self):
        self.assertFalse(self.setting.exists())
        self._assert_unchanged()
        self.assertIsNone(doctor.remote_claude_line(self.setting, transport=_never_transport))

    def test_mac_setting_leaves_doctor_output_and_exit_status_unchanged(self):
        self.write_setting({'route': 'mac'})
        self._assert_unchanged()
        self.assertIsNone(doctor.remote_claude_line(self.setting, transport=_never_transport))

    def test_json_report_never_calls_the_host(self):
        self.write_remote()
        home, cwd, env = self.environment()
        # No component check runs here (gh would start a local process).
        with home, cwd, env, patch.object(remote_run_process, '_ssh_transport', _never_transport), \
                patch.object(doctor, 'collect_doctor_components', return_value=[]), \
                patch.object(doctor, 'remote_claude_line', side_effect=_never_transport):
            text = doctor.doctor_json_output()[0]
        self.assertNotIn('remote_claude_cli', text)


class RemoteLineTests(RemoteDoctorFixture):
    def test_present_and_signed_in(self):
        self.write_remote()
        transport = FakeTransport(stdout=_reply())
        output, _, _ = self.run_doctor_output(
            route_setting_path=self.setting, remote_transport=transport,
            remote_account_resolver=lambda: 'main')
        self.assertTrue(output.endswith(
            'remote_claude_cli=present version=2.1.3 signed_in=yes code=REMOTE_CLI_PRESENT\n'))
        self.assertEqual(len(transport.calls), 1)
        self.assertLessEqual(transport.calls[0][2], 30)

    def test_present_and_not_signed_in(self):
        self.write_remote()
        line = self.remote_line(FakeTransport(stdout=_reply(logged_in=False)))
        self.assertEqual(
            line, 'remote_claude_cli=present version=2.1.3 signed_in=no code=REMOTE_CLI_PRESENT')

    def test_cli_absent(self):
        self.write_remote()
        line = self.remote_line(FakeTransport(stdout=_reply(
            present=False, version=None, status_exit=None, logged_in=None)))
        self.assertEqual(
            line, 'remote_claude_cli=absent version=unknown signed_in=unknown code=REMOTE_CLI_ABSENT')

    def test_non_zero_exit_is_unknown_even_when_it_claims_a_sign_in(self):
        self.write_remote()
        for logged_in in (True, False, None):
            line = self.remote_line(FakeTransport(stdout=_reply(status_exit=1, logged_in=logged_in)))
            self.assertEqual(line, 'remote_claude_cli=present version=2.1.3 signed_in=unknown '
                                   'code=REMOTE_CLI_PRESENT')

    def test_successful_exit_without_a_claim_is_unknown(self):
        self.write_remote()
        line = self.remote_line(FakeTransport(stdout=_reply(logged_in=None, version=None)))
        self.assertEqual(line, 'remote_claude_cli=present version=unknown signed_in=unknown '
                               'code=REMOTE_CLI_PRESENT')

    def test_the_line_does_not_change_overall(self):
        self.write_remote()
        with_line = self.run_doctor_output(
            route_setting_path=self.setting, remote_transport=FakeTransport(stdout=_reply()),
            remote_account_resolver=lambda: 'main')
        without = self.run_doctor_output(remote=False)
        self.assertEqual(with_line[1:], without[1:])
        self.assertEqual(with_line[0], without[0] + 'remote_claude_cli=present version=2.1.3 '
                         'signed_in=yes code=REMOTE_CLI_PRESENT\n')


class FixedCodeTests(RemoteDoctorFixture):
    def _assert_code(self, transport, code):
        output, _, _ = self.run_doctor_output(
            route_setting_path=self.setting, remote_transport=transport,
            remote_account_resolver=lambda: 'main')
        self.assertTrue(output.endswith(
            'remote_claude_cli=unknown version=unknown signed_in=unknown code=' + code + '\n'),
            output)
        self.assertNotIn(HOST_TEXT, output)
        return output

    def test_malformed_setting(self):
        self.write_setting('{"route": "remote", ' + HOST_TEXT)
        self._assert_code(_never_transport, 'ROUTE_SETTING_JSON_INVALID')

    def test_setting_with_an_unknown_route(self):
        self.write_setting({'route': HOST_TEXT})
        self._assert_code(_never_transport, 'ROUTE_SETTING_SHAPE_INVALID')

    def test_unavailable_host(self):
        self.write_remote()
        self._assert_code(FakeTransport(stdout=HOST_TEXT.encode(), stderr=HOST_TEXT.encode(),
                                        returncode=255), 'REMOTE_HOST_UNAVAILABLE')
        self._assert_code(FakeTransport(raises=OSError(HOST_TEXT)), 'REMOTE_HOST_UNAVAILABLE')

    def test_timeout(self):
        self.write_remote()
        expired = subprocess.TimeoutExpired(['ssh'], 30, output=HOST_TEXT.encode())
        self._assert_code(FakeTransport(raises=expired), 'REMOTE_DOCTOR_TIMEOUT')
        self._assert_code(FakeTransport(raises=TimeoutError(HOST_TEXT)), 'REMOTE_DOCTOR_TIMEOUT')

    def test_oversized_answer(self):
        self.write_remote()
        big = json.dumps({'v': 1, 'pad': HOST_TEXT * 400}).encode('ascii')
        self.assertGreater(len(big), 4096)
        self._assert_code(FakeTransport(stdout=big), 'REMOTE_DOCTOR_ANSWER_TOO_LARGE')

    def test_unreadable_answers(self):
        self.write_remote()
        for stdout in (b'\xff\xfe' + HOST_TEXT.encode(), HOST_TEXT.encode(), b'[1]',
                       _reply(version=HOST_TEXT), _reply(present='yes'),
                       _reply(status_exit=True), _reply(logged_in='yes'),
                       _reply(v=True),
                       _reply(present=False, version=None, status_exit=0, logged_in=None),
                       json.dumps({'v': 1, 'present': True, 'version': '2.1.3',
                                   'status_exit': 0, 'logged_in': True,
                                   'account_detail': HOST_TEXT}).encode('ascii'),
                       json.dumps({'v': 1, 'error': HOST_TEXT}).encode('ascii')):
            with self.subTest(stdout=stdout[:40]):
                self._assert_code(FakeTransport(stdout=stdout), 'REMOTE_DOCTOR_ANSWER_INVALID')
        self._assert_code(FakeTransport(stdout=None), 'REMOTE_DOCTOR_ANSWER_INVALID')

    def test_host_refusals_and_failures(self):
        self.write_remote()
        self._assert_code(FakeTransport(stdout=b'{"error":"ROOT_REFUSED","v":1}'),
                          'REMOTE_DOCTOR_ROOT_REFUSED')
        self._assert_code(FakeTransport(stdout=b'{"error":"PROBE_FAILED","v":1}'),
                          'REMOTE_DOCTOR_PROBE_FAILED')
        self._assert_code(FakeTransport(stdout=HOST_TEXT.encode(), returncode=127),
                          'REMOTE_DOCTOR_HOST_FAILED')

    def test_account_missing_and_role_config_invalid_make_no_host_call(self):
        self.write_remote()
        for account in (None, 'other'):
            line = doctor.remote_claude_line(self.setting, transport=_never_transport,
                                             account_resolver=lambda: account)
            self.assertEqual(line, 'remote_claude_cli=unknown version=unknown signed_in=unknown '
                                   'code=REMOTE_ACCOUNT_MISSING')

        def broken():
            raise RuntimeError(HOST_TEXT)
        line = doctor.remote_claude_line(self.setting, transport=_never_transport,
                                         account_resolver=broken)
        self.assertEqual(line, 'remote_claude_cli=unknown version=unknown signed_in=unknown '
                               'code=ROLE_CONFIG_INVALID')


class HostCallShapeTests(RemoteDoctorFixture):
    def test_same_ssh_options_as_the_merged_remote_run(self):
        self.write_remote()
        transport = FakeTransport(stdout=_reply())
        self.remote_line(transport)
        argv = transport.calls[0][0]
        # The merged host check: same options and command, plus its record path.
        merged_check = remote_developer_run._build_host_check_ssh_argv(
            host=HOST, user=USER, port=None, launch_record_path='/tmp/record')
        self.assertEqual(argv, merged_check[:-1])
        # The merged CLI runner: same options before the destination.
        captured = []

        def capture(ssh_argv, script, timeout):
            captured.append(tuple(ssh_argv))
            return SimpleNamespace(stdout=b'', stderr=b'', returncode=255)
        runner = remote_run_process.build_remote_runner(
            host=HOST, user=USER, remote_executable=EXECUTABLE, remote_dir='/srv/run',
            expected_executable=EXECUTABLE, config_dir=CONFIG_DIRS['main'], transport=capture)
        with self.assertRaises(Exception):
            runner([EXECUTABLE, '--help'], None, None, 5)
        destination = USER + '@' + HOST
        self.assertEqual(argv[:argv.index(destination) + 1],
                         captured[0][:captured[0].index(destination) + 1])
        for option in _SSH_HARDENING:
            self.assertIn(option, argv)
        self.assertEqual(argv[-5:], ('python3', '-I', '-X', 'utf8', '-'))

    def test_hostile_values_never_reach_a_remote_shell_string(self):
        hostile_account = 'alt; touch /tmp/pwned $(id) `id` && echo'
        dirs = dict(CONFIG_DIRS)
        dirs[hostile_account] = '/srv/claude-config/hostile'
        self.write_remote(config_dirs=dirs)
        transport = FakeTransport(stdout=_reply())
        line = self.remote_line(transport, account=hostile_account)
        self.assertIn('code=REMOTE_CLI_PRESENT', line)
        argv, script, _ = transport.calls[0]
        self.assertEqual(argv[argv.index(USER + '@' + HOST) + 1:],
                         ('python3', '-I', '-X', 'utf8', '-'))
        for value in (hostile_account, EXECUTABLE, '/srv/claude-config/hostile', '/srv/repo'):
            self.assertFalse(any(value in item for item in argv), value)
            self.assertNotIn(value, script)
        self.assertEqual(_payload(script)['config_dir'], '/srv/claude-config/hostile')

    def test_hostile_host_value_is_refused_before_any_host_call(self):
        self.write_remote(host=HOST + ';id')
        line = doctor.remote_claude_line(self.setting, transport=_never_transport,
                                         account_resolver=lambda: 'main')
        self.assertEqual(line, 'remote_claude_cli=unknown version=unknown signed_in=unknown '
                               'code=ROUTE_SETTING_HOST_ENTRY_INVALID')

    def test_signed_in_state_uses_the_selected_account_config_dir(self):
        self.write_remote()
        transport = FakeTransport(stdout=_reply())
        self.remote_line(transport, account='alt')
        payload = _payload(transport.calls[0][1])
        self.assertEqual(payload, {'executable': EXECUTABLE,
                                   'config_dir': CONFIG_DIRS['alt'],
                                   'env_names': list(remote_run_process.FIXED_HOST_ENV_NAMES)})
        self.assertIn("env['CLAUDE_CONFIG_DIR'] = payload['config_dir']", transport.calls[0][1])

    def test_default_account_is_the_claude_developer_role_account(self):
        self.write_remote()
        transport = FakeTransport(stdout=_reply())
        with patch('llmtool.role_config.resolve_role', return_value={'account': 'alt'}) as role:
            doctor.remote_claude_line(self.setting, transport=transport)
        role.assert_called_once_with('claude-developer')
        self.assertEqual(_payload(transport.calls[0][1])['config_dir'], CONFIG_DIRS['alt'])

    def test_host_env_names_are_the_merged_run_list(self):
        self.assertEqual(doctor._REMOTE_HOST_ENV_NAMES, remote_run_process.FIXED_HOST_ENV_NAMES)

    def test_default_transport_makes_the_same_process_call_as_the_merged_run(self):
        calls = []

        def fake_run(*args, **kwargs):
            calls.append((args, kwargs))
            return SimpleNamespace(stdout=b'', stderr=b'', returncode=255)
        argv = ('ssh', '-T', USER + '@' + HOST, 'python3', '-I', '-X', 'utf8', '-')
        with patch('subprocess.run', fake_run):
            doctor._remote_doctor_ssh_transport(argv, 'script text', 30)
            remote_run_process._ssh_transport(argv, 'script text', 30)
        self.assertEqual(len(calls), 2)
        self.assertEqual(calls[0], calls[1])
        self.assertIs(calls[0][1]['shell'], False)

    def test_no_transport_uses_the_doctor_default_transport_once(self):
        self.write_remote()
        transport = FakeTransport(stdout=_reply())
        with patch.object(doctor, '_remote_doctor_ssh_transport', transport), \
                patch.object(remote_run_process, '_ssh_transport', _never_transport):
            line = doctor.remote_claude_line(self.setting, account_resolver=lambda: 'main')
        self.assertEqual(
            line, 'remote_claude_cli=present version=2.1.3 signed_in=yes code=REMOTE_CLI_PRESENT')
        self.assertEqual(len(transport.calls), 1)

    def test_host_entry_is_refused_exactly_as_the_merged_run_refuses_it(self):
        for overrides in ({'port': 2222}, {'user': 'root'}, {'executable': 'claude'},
                          {'config_dirs': {'main': 'relative/dir'}}):
            with self.subTest(overrides=overrides):
                self.write_remote(**overrides)
                line = doctor.remote_claude_line(self.setting, transport=_never_transport,
                                                 account_resolver=lambda: 'main')
                self.assertEqual(line, 'remote_claude_cli=unknown version=unknown '
                                       'signed_in=unknown code=ROUTE_SETTING_HOST_ENTRY_INVALID')

    def test_doctor_keeps_the_r3_module_boundary(self):
        text = Path(doctor.__file__).read_text(encoding='utf-8')
        for name in ('remote_run_process', 'remote_run_dir', 'remote_run_result'):
            self.assertNotIn(name, text)

    def test_no_provider_request_or_developer_run(self):
        self.write_remote()
        transport = FakeTransport(stdout=_reply())
        forbidden = AssertionError('no Developer run may start')
        with patch.object(remote_developer_run, 'run_remote_developer', side_effect=forbidden), \
                patch.object(claude_route, 'run_remote_claude', side_effect=forbidden), \
                patch.object(remote_run_process, 'build_remote_runner', side_effect=forbidden):
            output, _, _ = self.run_doctor_output(
                route_setting_path=self.setting, remote_transport=transport,
                remote_account_resolver=lambda: 'main')
        self.assertIn('code=REMOTE_CLI_PRESENT', output)
        self.assertEqual(len(transport.calls), 1)


class HostScriptTests(RemoteDoctorFixture):
    """Run the host script's own logic locally with a recorded subprocess.run."""

    def _script_namespace(self, executable, config_dir):
        script = doctor._remote_doctor_script(executable, config_dir, ('PATH',))
        namespace = {'__name__': 'remote_doctor_probe'}
        exec(compile(script, 'remote_doctor_probe', 'exec'), namespace)
        return script, namespace

    def _fake_cli(self):
        path = self.base / 'bin' / 'claude'
        path.parent.mkdir()
        path.write_text('not executed\n', encoding='utf-8')
        path.chmod(0o700)
        return str(path)

    def test_only_the_version_and_sign_in_status_reports_run_and_nothing_is_written(self):
        executable = self._fake_cli()
        config_dir = str(self.base / 'claude-config')
        script, namespace = self._script_namespace(executable, config_dir)
        calls = []
        answers = {
            '--version': b'2.1.3 (Claude Code)\n',
            'auth': b'{"loggedIn": true, "authMethod": "' + HOST_TEXT.encode() + b'"}\n',
        }

        def fake_run(argv, **kwargs):
            calls.append((list(argv), kwargs))
            return SimpleNamespace(returncode=0, stdout=answers[argv[1]])
        before = _snapshot(self.base)
        with patch('subprocess.run', fake_run), patch('os.geteuid', return_value=1000), \
                patch.dict(os.environ, {'PATH': '/usr/bin', 'OTHER_NAME': 'x'}, clear=True):
            reply = namespace['main']()
        self.assertEqual(_snapshot(self.base), before)
        self.assertEqual([call[0] for call in calls],
                         [[executable, '--version'], [executable, 'auth', 'status']])
        for _argv, kwargs in calls:
            self.assertEqual(kwargs['env'], {'PATH': '/usr/bin', 'CLAUDE_CONFIG_DIR': config_dir})
            self.assertIs(kwargs['shell'], False)
            self.assertIs(kwargs['stdin'], subprocess.DEVNULL)
            self.assertEqual(kwargs['cwd'], '/')
            self.assertLessEqual(kwargs['timeout'], 10)
        self.assertEqual(reply, {'v': 1, 'present': True, 'version': '2.1.3',
                                 'status_exit': 0, 'logged_in': True})
        self.assertNotIn(HOST_TEXT, json.dumps(reply))
        for writer in ('open(', 'mkstemp', 'unlink', 'rename', 'replace(', 'mkdir', 'chmod'):
            self.assertNotIn(writer, script)

    def test_absent_cli_starts_no_command(self):
        script, namespace = self._script_namespace(str(self.base / 'missing' / 'claude'), '/srv/c')

        def fake_run(*_args, **_kwargs):
            raise AssertionError('no command may start')
        with patch('subprocess.run', fake_run), patch('os.geteuid', return_value=1000):
            reply = namespace['main']()
        self.assertEqual(reply, {'v': 1, 'present': False, 'version': None,
                                 'status_exit': None, 'logged_in': None})

    def test_non_zero_exit_and_unclear_output_are_reported_as_they_are(self):
        executable = self._fake_cli()
        _script, namespace = self._script_namespace(executable, '/srv/c')

        def fake_run(argv, **_kwargs):
            if argv[1] == '--version':
                return SimpleNamespace(returncode=1, stdout=b'2.1.3\n')
            return SimpleNamespace(returncode=1, stdout=b'signed in as ' + HOST_TEXT.encode())
        with patch('subprocess.run', fake_run), patch('os.geteuid', return_value=1000):
            reply = namespace['main']()
        self.assertEqual(reply, {'v': 1, 'present': True, 'version': None,
                                 'status_exit': 1, 'logged_in': None})

    def test_root_is_refused_before_any_command(self):
        _script, namespace = self._script_namespace(self._fake_cli(), '/srv/c')
        with patch('subprocess.run', _never_transport), patch('os.geteuid', return_value=0):
            reply = namespace['main']()
        self.assertEqual(reply, {'v': 1, 'error': 'ROOT_REFUSED'})


if __name__ == '__main__':
    unittest.main()
