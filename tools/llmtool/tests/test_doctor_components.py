"""Read-only component readiness checks for `llmtool doctor --json`."""

import io
import json
import os
import subprocess
import tempfile
import unittest
from contextlib import ExitStack, redirect_stderr, redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from llmtool import cli, developer_routes, doctor, folder_mode_hint, worker_dispatch


class DoctorComponentsTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name).resolve()
        self.user = self.base / 'user'
        self.project = self.base / 'project'
        self.state = self.base / 'state'
        self.project.mkdir()
        config_path = self.user / '.config/llmtool/config.yaml'
        config_path.parent.mkdir(parents=True)
        config_path.write_text('providers:\n  default:\n    type: codex-cli\n', encoding='utf-8')
        environment = patch.dict(os.environ, {
            'XDG_CONFIG_HOME': str(self.user / '.config')})
        environment.start()
        self.addCleanup(environment.stop)

    def invoke(self, argv=('doctor', '--json')):
        out = io.StringIO()
        err = io.StringIO()
        env = {'LLMTOOL_HOME': str(self.state)}
        with patch('llmtool.config.Path.home', return_value=self.user), \
                patch('llmtool.config.Path.cwd', return_value=self.project), \
                patch.dict(os.environ, env, clear=True), \
                redirect_stdout(out), redirect_stderr(err):
            status = cli.main(list(argv))
        return status, out.getvalue(), err.getvalue()

    def make_identity_home(self, name):
        home = self.base / name
        home.mkdir(mode=0o755)
        (home / '.config').mkdir(mode=0o755)
        directory = home / '.config/llmtool'
        directory.mkdir(mode=0o700)
        directory.chmod(0o700)
        return home

    def write_identity_anchors(self, home, *, owner='example-owner',
                               ai='example-ai-bot', mode=0o600):
        directory = home / '.config/llmtool'
        directory.mkdir(mode=0o700, exist_ok=True)
        directory.chmod(0o700)
        path = directory / 'owner-anchors.json'
        path.write_text(json.dumps({
            'schema_version': 1,
            'github_logins': {'owner': owner, 'ai': ai},
            'gw_agent_policy': {'issue': 120},
        }), encoding='utf-8')
        path.chmod(mode)
        return path

    @staticmethod
    def identity_env(home, *, with_xdg=True):
        environment = {'HOME': str(home), 'PATH': os.defpath}
        if with_xdg:
            environment.update({
                'XDG_CONFIG_HOME': str(home / '.config'),
                'XDG_STATE_HOME': str(home / '.local/state'),
            })
        return environment

    def test_runtime_component_pass_and_failures(self):
        with patch.object(doctor.sys, 'version_info', (3, 11, 2, 'final', 0)), \
                patch('llmtool.doctor.importlib.import_module', return_value=object()):
            res = doctor._check_runtime()
        self.assertEqual((res['name'], res['code'], res['status']), ('runtime', 'RUNTIME_OK', 'PASS'))

        with patch.object(doctor.sys, 'version_info', (3, 8, 10, 'final', 0)):
            res = doctor._check_runtime()
        self.assertEqual((res['name'], res['code'], res['status']),
                         ('runtime', 'RUNTIME_PYTHON_UNSUPPORTED', 'FAIL'))

        with patch.object(doctor.sys, 'version_info', (3, 11, 2, 'final', 0)), \
                patch('llmtool.doctor.importlib.import_module', side_effect=ImportError('no yaml')):
            res = doctor._check_runtime()
        self.assertEqual((res['name'], res['code'], res['status']),
                         ('runtime', 'RUNTIME_PYYAML_MISSING', 'FAIL'))

    def test_install_mode_source_installed_missing_and_conflict(self):
        fake_pkg = self.base / 'repo/tools/llmtool/llmtool'
        fake_pkg.mkdir(parents=True)
        fake_doctor = fake_pkg / 'doctor.py'
        fake_doctor.write_text('', encoding='utf-8')
        git_dir = self.base / 'repo/.git'
        git_dir.mkdir()

        with patch.object(doctor, '__file__', str(fake_doctor)), \
                patch('llmtool.doctor.sysconfig.get_path', return_value=str(self.base / 'data')):
            res = doctor._check_install_mode()
        self.assertEqual((res['name'], res['code'], res['status']),
                         ('install_mode', 'INSTALL_MODE_SOURCE', 'PASS'))

        git_dir.rmdir()
        with patch.object(doctor, '__file__', str(fake_doctor)), \
                patch('llmtool.doctor.sysconfig.get_path', return_value=str(self.base / 'data')):
            res = doctor._check_install_mode()
        self.assertEqual((res['name'], res['code'], res['status']),
                         ('install_mode', 'LLMTOOL_ARTIFACT_METADATA_MISSING', 'FAIL'))

        meta_file = fake_pkg / 'install-metadata.json'
        meta_file.write_text(json.dumps({
            'schema_version': 1,
            'mode': 'installed',
            'package_name': 'llmtool',
            'package_version': '0.1.0',
            'artifact_digest': 'a' * 64,
        }), encoding='utf-8')
        with patch.object(doctor, '__file__', str(fake_doctor)), \
                patch('llmtool.doctor.sysconfig.get_path', return_value=str(self.base / 'data')):
            res = doctor._check_install_mode()
        self.assertEqual((res['name'], res['code'], res['status']),
                         ('install_mode', 'INSTALL_MODE_INSTALLED', 'PASS'))

        git_dir.mkdir()
        with patch.object(doctor, '__file__', str(fake_doctor)), \
                patch('llmtool.doctor.sysconfig.get_path', return_value=str(self.base / 'data')):
            res = doctor._check_install_mode()
        self.assertEqual((res['name'], res['code'], res['status']),
                         ('install_mode', 'LLMTOOL_ARTIFACT_METADATA_CONFLICT', 'FAIL'))

        meta_file.write_text('{bad json', encoding='utf-8')
        with patch.object(doctor, '__file__', str(fake_doctor)), \
                patch('llmtool.doctor.sysconfig.get_path', return_value=str(self.base / 'data')):
            res = doctor._check_install_mode()
        self.assertEqual((res['name'], res['code'], res['status']),
                         ('install_mode', 'LLMTOOL_ARTIFACT_METADATA_INVALID', 'FAIL'))

    def test_git_and_agent_clis_presence_only(self):
        with patch('llmtool.doctor.shutil.which', return_value='/usr/bin/git'):
            self.assertEqual(doctor._check_git()['status'], 'PASS')
            self.assertEqual(doctor._check_git()['code'], 'GIT_AVAILABLE')

        with patch('llmtool.doctor.shutil.which', return_value=None):
            self.assertEqual(doctor._check_git()['status'], 'FAIL')
            self.assertEqual(doctor._check_git()['code'], 'GIT_MISSING')

        with patch('llmtool.doctor.shutil.which', return_value='relative/git'):
            self.assertEqual(doctor._check_git()['status'], 'FAIL')

        def which_all(name):
            return f'/usr/local/bin/{name}'

        with patch('llmtool.doctor.shutil.which', side_effect=which_all), \
                patch('llmtool.doctor.subprocess.run', side_effect=AssertionError('must not invoke CLIs')):
            res = doctor._check_agent_clis()
        self.assertEqual((res['code'], res['status']), ('AGENT_CLIS_ALL_AVAILABLE', 'PASS'))

        def which_partial(name):
            return '/usr/local/bin/claude' if name == 'claude' else None

        with patch('llmtool.doctor.shutil.which', side_effect=which_partial), \
                patch('llmtool.doctor.subprocess.run', side_effect=AssertionError('must not invoke CLIs')):
            res = doctor._check_agent_clis()
        self.assertEqual((res['code'], res['status']), ('AGENT_CLIS_PARTIAL', 'PASS'))

        with patch('llmtool.doctor.shutil.which', return_value=None):
            res = doctor._check_agent_clis()
        self.assertEqual((res['code'], res['status']), ('AGENT_CLIS_NONE_AVAILABLE', 'FAIL'))

    def test_gh_component_statuses(self):
        with ExitStack() as home:
            home.enter_context(
                patch('llmtool.doctor.Path.home', return_value=self.user))
            home.enter_context(
                patch.dict(os.environ, self.identity_env(self.user), clear=True))
            with patch('llmtool.doctor.shutil.which', return_value=None):
                res = doctor._check_gh()
            self.assertEqual((res['name'], res['code'], res['status']),
                             ('gh', 'GH_CLI_MISSING', 'SKIPPED'))

            with patch('llmtool.doctor.shutil.which', return_value='/usr/local/bin/gh'), \
                    patch('llmtool.doctor.subprocess.run',
                          return_value=SimpleNamespace(returncode=0)) as run_mock:
                res = doctor._check_gh()
            run_mock.assert_called_once_with(
                ['/usr/local/bin/gh', 'auth', 'status'],
                capture_output=True,
                text=True,
                stdin=subprocess.DEVNULL,
                timeout=doctor._GH_AUTH_TIMEOUT_SECONDS,
                check=False,
            )
            self.assertEqual((res['code'], res['status']), ('GH_AUTH_OK', 'PASS'))

            with patch('llmtool.doctor.shutil.which', return_value='/usr/local/bin/gh'), \
                    patch('llmtool.doctor.subprocess.run',
                          return_value=SimpleNamespace(returncode=1)):
                res = doctor._check_gh()
            self.assertEqual((res['code'], res['status']),
                             ('GH_AUTH_UNAUTHENTICATED', 'FAIL'))

            with patch('llmtool.doctor.shutil.which', return_value='/usr/local/bin/gh'), \
                    patch('llmtool.doctor.subprocess.run',
                          side_effect=subprocess.TimeoutExpired('gh', 10)):
                res = doctor._check_gh()
            self.assertEqual((res['code'], res['status']), ('GH_AUTH_TIMEOUT', 'FAIL'))

            with patch('llmtool.doctor.shutil.which', return_value='/usr/local/bin/gh'), \
                    patch('llmtool.doctor.subprocess.run',
                          side_effect=OSError('exec error')):
                res = doctor._check_gh()
            self.assertEqual((res['code'], res['status']), ('GH_AUTH_ERROR', 'FAIL'))

    def test_dispatch_folder_remediation_uses_the_checked_home(self):
        home = str(self.make_identity_home('checked'))
        code = 'WORKER_REPOSITORY_CONFIG_INVALID'
        decision = worker_dispatch.PolicyDecision('agy', False, code, None)
        for mode, env_home in ((0o775, home), (0o755, home), (0o775, str(self.user))):
            with self.subTest(mode=oct(mode), env_home=env_home), \
                    patch.object(worker_dispatch, 'evaluate_for', return_value=decision):
                (Path(home) / '.config').chmod(mode)
                result = doctor._check_dispatch_policy(doctor._Scope(home, {'HOME': env_home}))
                self.assertEqual((result['code'], result['status']), (code, 'FAIL'))
                text = result['remediation']
                self.assertNotIn(home, text)
                self.assertNotIn(env_home, text)
                if mode == 0o775 and env_home == home:
                    self.assertEqual(text, folder_mode_hint.registry_line(home))
                    self.assertIn('chmod go-w ~/.config', text)
                else:
                    self.assertNotIn('chmod', text)
                    self.assertIn('trust.json', text)
                    self.assertIn('folders above', text)
                    self.assertIn('belong to you', text)
                    self.assertIn('not be writable by group or others', text)

    def test_first_setup_and_existing_file_remedies(self):
        for name, code, filename in (
            ('dispatch_policy', 'WORKER_POLICY_MISSING', 'worker-dispatch.json'),
            ('developer_routes', 'DEVELOPER_ROUTES_INVALID', 'developer-routes.json'),
            ('developer_routes', 'ROUTE_CONFIG_INVALID', 'developer-routes.json'),
        ):
            with self.subTest(code=code):
                text = doctor._component(name, code, 'FAIL')['remediation']
                self.assertIn('llmtool setup', text)
                self.assertIn(filename, text)
                self.assertRegex(text, 'restore|repair')
                self.assertNotIn('repository', text)

    def test_developer_routes_and_dispatch_policy_components(self):
        fake_routes = {'schema_version': 1, 'routes': {'agy': {}, 'claude': {}}, 'roles': {'codex-reviewer': {}}}
        with patch('llmtool.developer_routes.load_route_config', return_value=fake_routes):
            res = doctor._check_developer_routes()
        self.assertEqual((res['name'], res['code'], res['status']),
                         ('developer_routes', 'DEVELOPER_ROUTES_OK', 'PASS'))

        with patch('llmtool.developer_routes.load_route_config',
                   side_effect=developer_routes.RouteError('ROUTE_CONFIG_INVALID')):
            res = doctor._check_developer_routes()
        self.assertEqual((res['name'], res['code'], res['status']),
                         ('developer_routes', 'ROUTE_CONFIG_INVALID', 'FAIL'))

        fake_decision = worker_dispatch.PolicyDecision('agy', True, 'OWNER_POLICY_ALLOWED', 'a' * 64)
        with patch('llmtool.worker_dispatch.evaluate', return_value=fake_decision):
            res = doctor._check_dispatch_policy()
        self.assertEqual((res['name'], res['code'], res['status']),
                         ('dispatch_policy', 'DISPATCH_POLICY_OK', 'PASS'))

        for err_code in (
                'WORKER_POLICY_MISSING',
                'WORKER_POLICY_INVALID',
                'WORKER_REPOSITORY_CONFIG_INVALID',
                'WORKER_POLICY_ENTRY_MISSING',
        ):
            bad_decision = worker_dispatch.PolicyDecision('agy', False, err_code, None)
            with self.subTest(err_code=err_code), \
                    patch('llmtool.worker_dispatch.evaluate', return_value=bad_decision):
                res = doctor._check_dispatch_policy()
            self.assertEqual((res['name'], res['code'], res['status']),
                             ('dispatch_policy', err_code, 'FAIL'))

        legacy_workers = {}
        for key in sorted(worker_dispatch.WORKERS):
            if key == 'gw-agent':
                legacy_workers[key] = {
                    'dispatch': 'PAUSED',
                    'decided_by': 'PM',
                    'decided_at': '2026-11-11',
                    'reason': 'synthetic legacy policy test',
                    'evidence': 'https://github.com/davidcatcat/davidcattoolsproject/issues/120',
                }
            else:
                legacy_workers[key] = {
                    'dispatch': 'ALLOWED',
                    'decided_by': 'Owner',
                    'decided_at': '2026-11-11',
                    'reason': 'synthetic legacy policy test',
                    'evidence': 'https://github.com/davidcatcat/davidcattoolsproject/issues/289',
                }
        legacy_policy = self.base / 'worker-dispatch.json'
        legacy_policy.write_text(
            json.dumps({'schema_version': 1, 'workers': legacy_workers}),
            encoding='utf-8',
        )
        repo_cfg = {
            'slug': 'davidcatcat/davidcattoolsproject',
            'dispatch_issue': 289,
            'dispatch_evidence_pr': 1,
        }
        with patch.object(worker_dispatch, '_POLICY_PATH', legacy_policy), \
                patch('llmtool.worker_dispatch.repository_config', return_value=repo_cfg):
            res = doctor._check_dispatch_policy()
        self.assertEqual((res['name'], res['code'], res['status']),
                         ('dispatch_policy', 'WORKER_POLICY_ENTRY_MISSING', 'FAIL'))

    def test_cli_doctor_json_outputs_one_object_without_probe_or_inference(self):
        fake_components = [
            doctor._component('runtime', 'RUNTIME_OK', 'PASS'),
            doctor._component('install_mode', 'INSTALL_MODE_SOURCE', 'PASS'),
            doctor._component('platform', 'PLATFORM_TARGETED', 'PASS'),
            doctor._component('git', 'GIT_AVAILABLE', 'PASS'),
            doctor._component('gh', 'GH_CLI_MISSING', 'SKIPPED'),
            doctor._component('agent_clis', 'AGENT_CLIS_ALL_AVAILABLE', 'PASS'),
            doctor._component('developer_routes', 'DEVELOPER_ROUTES_OK', 'PASS'),
            doctor._component('dispatch_policy', 'DISPATCH_POLICY_OK', 'PASS'),
            doctor._check_provider_probe(),
            doctor._component('project_registry', 'PROJECT_REGISTRY_ABSENT', 'SKIPPED'),
            doctor._component('github_identity', 'GITHUB_IDENTITY_OK', 'PASS', {
                'owner_anchors': 'OK',
                'ai_gh_config_dir_state': 'PRESENT',
                'ai_gh_config_dir_code': 'OK',
            }),
            doctor._component('remote_checks', 'REMOTE_CHECK_SETTING_NOT_SET', 'SKIPPED', {
                'projects': [],
            }),
            doctor._component('claude_developer_account',
                              'CLAUDE_DEVELOPER_ACCOUNT_SKIPPED', 'SKIPPED'),
        ]
        with ExitStack() as stack:
            for target in ('llmtool.cli.create_client', 'llmtool.providers.create_client',
                           'socket.socket', 'urllib.request.build_opener',
                           'llmtool.providers.codex_cli.CodexCLIProvider.__init__',
                           'llmtool.providers.claude_cli.ClaudeCLIProvider.__init__'):
                stack.enter_context(patch(target, side_effect=AssertionError(target)))
            stack.enter_context(patch('llmtool.doctor.shutil.which', return_value='/usr/bin/codex'))
            stack.enter_context(patch('llmtool.doctor.collect_doctor_components', return_value=fake_components))
            status, out, err = self.invoke(('doctor', '--json'))

        self.assertEqual((status, err), (0, ''))
        payload = json.loads(out)
        self.assertEqual(payload['schema_version'], 1)
        self.assertTrue(payload['offline_only'])
        self.assertEqual(payload['overall'], 'ready')
        self.assertFalse(payload['degraded'])
        self.assertEqual(payload['summary'], {'pass': 8, 'fail': 0, 'not_run': 1, 'skipped': 4})
        by_name = {item['name']: item for item in payload['components']}
        self.assertEqual(set(by_name), {
            'runtime', 'install_mode', 'platform', 'git', 'gh',
            'agent_clis', 'developer_routes', 'dispatch_policy', 'provider_probe',
            'project_registry', 'github_identity', 'remote_checks',
            'claude_developer_account',
        })
        self.assertEqual(by_name['provider_probe']['status'], 'NOT_RUN')
        self.assertEqual(by_name['provider_probe']['code'], 'PROVIDER_PROBE_NOT_RUN')

        with patch('llmtool.doctor.shutil.which', return_value='/usr/bin/codex'), \
                patch('llmtool.doctor.collect_doctor_components', return_value=fake_components + [
                    doctor._component('gh', 'GH_AUTH_UNAUTHENTICATED', 'FAIL')
                ]):
            fail_status, fail_out, fail_err = self.invoke(('doctor', '--json'))
            strict_status, strict_out, strict_err = self.invoke(('doctor', '--json', '--strict'))
        self.assertEqual((fail_status, fail_err), (0, ''))
        fail_payload = json.loads(fail_out)
        self.assertEqual(fail_payload['overall'], 'not-ready')
        self.assertEqual(fail_payload['summary']['fail'], 1)
        self.assertEqual((strict_status, strict_err), (1, ''))
        strict_payload = json.loads(strict_out)
        self.assertEqual(strict_payload['overall'], 'not-ready')
        self.assertEqual(strict_payload['summary']['fail'], 1)

    def test_cli_doctor_json_handles_invalid_config_within_report(self):
        config_path = self.user / '.config/llmtool/config.yaml'
        config_path.write_text('providers:\n  default: [malformed\n', encoding='utf-8')
        fake_components = [
            doctor._component('runtime', 'RUNTIME_OK', 'PASS'),
            doctor._component('install_mode', 'INSTALL_MODE_SOURCE', 'PASS'),
            doctor._component('platform', 'PLATFORM_TARGETED', 'PASS'),
            doctor._component('git', 'GIT_AVAILABLE', 'PASS'),
            doctor._component('gh', 'GH_CLI_MISSING', 'SKIPPED'),
            doctor._component('agent_clis', 'AGENT_CLIS_ALL_AVAILABLE', 'PASS'),
            doctor._component('developer_routes', 'DEVELOPER_ROUTES_OK', 'PASS'),
            doctor._component('dispatch_policy', 'DISPATCH_POLICY_OK', 'PASS'),
            doctor._check_provider_probe(),
            doctor._component('project_registry', 'PROJECT_REGISTRY_ABSENT', 'SKIPPED'),
            doctor._component('github_identity', 'GITHUB_IDENTITY_OK', 'PASS', {
                'owner_anchors': 'OK',
                'ai_gh_config_dir_state': 'PRESENT',
                'ai_gh_config_dir_code': 'OK',
            }),
            doctor._component('remote_checks', 'REMOTE_CHECK_SETTING_NOT_SET', 'SKIPPED', {
                'projects': [],
            }),
            doctor._component('claude_developer_account',
                              'CLAUDE_DEVELOPER_ACCOUNT_SKIPPED', 'SKIPPED'),
        ]
        with patch('llmtool.doctor.collect_doctor_components', return_value=fake_components):
            status, out, err = self.invoke(('doctor', '--json'))
            strict_status, strict_out, strict_err = self.invoke(('doctor', '--json', '--strict'))

        self.assertEqual((status, err), (0, ''))
        payload = json.loads(out)
        self.assertEqual(payload['overall'], 'not-ready')
        self.assertFalse(payload['degraded'])
        self.assertEqual(payload['summary'], {'pass': 8, 'fail': 1, 'not_run': 1, 'skipped': 4})
        by_name = {item['name']: item for item in payload['components']}
        self.assertEqual(by_name['config'], {
            'name': 'config',
            'code': 'CONFIG_INVALID',
            'status': 'FAIL',
            'requiredness': 'required',
            'remediation': 'Fix the llmtool configuration file syntax and required fields.',
        })
        self.assertNotIn('malformed', out + err)

        self.assertEqual((strict_status, strict_err), (1, ''))
        strict_payload = json.loads(strict_out)
        self.assertEqual(strict_payload['overall'], 'not-ready')
        self.assertEqual(strict_payload['summary']['fail'], 1)

    def test_cli_doctor_json_handles_reader_error_within_report(self):
        fake_components = [
            doctor._component('runtime', 'RUNTIME_OK', 'PASS'),
            doctor._component('install_mode', 'INSTALL_MODE_SOURCE', 'PASS'),
            doctor._component('platform', 'PLATFORM_TARGETED', 'PASS'),
            doctor._component('git', 'GIT_AVAILABLE', 'PASS'),
            doctor._component('gh', 'GH_CLI_MISSING', 'SKIPPED'),
            doctor._component('agent_clis', 'AGENT_CLIS_ALL_AVAILABLE', 'PASS'),
            doctor._component('developer_routes', 'DEVELOPER_ROUTES_OK', 'PASS'),
            doctor._component('dispatch_policy', 'DISPATCH_POLICY_OK', 'PASS'),
            doctor._check_provider_probe(),
            doctor._component('project_registry', 'PROJECT_REGISTRY_ABSENT', 'SKIPPED'),
            doctor._component('github_identity', 'GITHUB_IDENTITY_OK', 'PASS', {
                'owner_anchors': 'OK',
                'ai_gh_config_dir_state': 'PRESENT',
                'ai_gh_config_dir_code': 'OK',
            }),
            doctor._component('remote_checks', 'REMOTE_CHECK_SETTING_NOT_SET', 'SKIPPED', {
                'projects': [],
            }),
            doctor._component('claude_developer_account',
                              'CLAUDE_DEVELOPER_ACCOUNT_SKIPPED', 'SKIPPED'),
        ]
        with patch('llmtool.doctor.shutil.which', return_value='/usr/bin/codex'), \
                patch('llmtool.doctor.collect_doctor_components', return_value=fake_components), \
                patch.object(doctor.DiagnosticsReader, 'inspect_store',
                             side_effect=doctor.ReaderError('STORE_UNSAFE')):
            status, out, err = self.invoke(('doctor', '--json'))
        self.assertEqual((status, err), (1, ''))
        payload = json.loads(out)
        self.assertEqual(payload['overall'], 'not-ready')
        self.assertEqual(payload['summary'], {'pass': 8, 'fail': 1, 'not_run': 1, 'skipped': 4})
        by_name = {item['name']: item for item in payload['components']}
        self.assertEqual(by_name['diagnostics_store'], {
            'name': 'diagnostics_store',
            'code': 'STORE_UNSAFE',
            'status': 'FAIL',
            'requiredness': 'required',
            'remediation': 'Fix diagnostics store directory permissions or ownership.',
        })

        config_path = self.user / '.config/llmtool/config.yaml'
        config_path.write_text('providers:\n  default: [malformed\n', encoding='utf-8')
        with patch('llmtool.doctor.collect_doctor_components', return_value=fake_components), \
                patch.object(doctor.DiagnosticsReader, 'inspect_store',
                             side_effect=doctor.ReaderError('STORE_UNAVAILABLE')):
            both_status, both_out, both_err = self.invoke(('doctor', '--json'))
        self.assertEqual((both_status, both_err), (1, ''))
        both_payload = json.loads(both_out)
        self.assertEqual(both_payload['overall'], 'not-ready')
        self.assertEqual(both_payload['summary'], {'pass': 8, 'fail': 2, 'not_run': 1, 'skipped': 4})
        both_by_name = {item['name']: item for item in both_payload['components']}
        self.assertEqual(both_by_name['config'], {
            'name': 'config',
            'code': 'CONFIG_INVALID',
            'status': 'FAIL',
            'requiredness': 'required',
            'remediation': 'Fix the llmtool configuration file syntax and required fields.',
        })
        self.assertEqual(both_by_name['diagnostics_store'], {
            'name': 'diagnostics_store',
            'code': 'STORE_UNAVAILABLE',
            'status': 'FAIL',
            'requiredness': 'required',
            'remediation': 'Ensure the diagnostics store directory is accessible and valid.',
        })

    def test_github_identity_component_pass_skipped_and_refused(self):
        ready_home = self.make_identity_home('identity-ready')
        self.write_identity_anchors(ready_home)
        (ready_home / '.config/gh-ai').mkdir(mode=0o700)
        scope = doctor._Scope(str(ready_home), self.identity_env(ready_home))
        ready = doctor._check_github_identity(scope)
        self.assertEqual(ready, {
            'name': 'github_identity',
            'code': 'GITHUB_IDENTITY_OK',
            'status': 'PASS',
            'requiredness': 'optional',
            'remediation': '',
            'details': {
                'owner_anchors': 'OK',
                'ai_gh_config_dir_state': 'PRESENT',
                'ai_gh_config_dir_code': 'OK',
            },
        })
        serialized = json.dumps(ready)
        self.assertNotIn(str(ready_home), serialized)
        for login in ('example-owner', 'example-ai-bot'):
            self.assertNotIn(login, serialized)
        self.assertEqual(set(ready['details']),
                         {'owner_anchors', 'ai_gh_config_dir_state',
                          'ai_gh_config_dir_code'})
        with patch('llmtool.doctor.Path.home', return_value=ready_home), \
                patch.dict(os.environ, self.identity_env(ready_home), clear=True):
            self.assertEqual(doctor._check_github_identity(), ready)

        anchors_missing_home = self.make_identity_home('identity-anchors-missing')
        (anchors_missing_home / '.config/gh-ai').mkdir(mode=0o700)
        anchors_missing = doctor._check_github_identity(doctor._Scope(
            str(anchors_missing_home), self.identity_env(anchors_missing_home)))
        self.assertEqual((anchors_missing['code'], anchors_missing['status']),
                         ('OWNER_ANCHORS_MISSING', 'SKIPPED'))
        self.assertEqual(anchors_missing['details'], {
            'owner_anchors': 'OWNER_ANCHORS_MISSING',
            'ai_gh_config_dir_state': 'PRESENT',
            'ai_gh_config_dir_code': 'OK',
        })

        gh_missing_home = self.make_identity_home('identity-gh-missing')
        self.write_identity_anchors(gh_missing_home)
        gh_missing = doctor._check_github_identity(doctor._Scope(
            str(gh_missing_home), self.identity_env(gh_missing_home, with_xdg=False)))
        self.assertEqual((gh_missing['code'], gh_missing['status']),
                         ('AI_GH_CONFIG_MISSING', 'SKIPPED'))
        self.assertEqual(gh_missing['details'], {
            'owner_anchors': 'OK',
            'ai_gh_config_dir_state': 'MISSING',
            'ai_gh_config_dir_code': 'AI_GH_CONFIG_MISSING',
        })

        refused_home = self.make_identity_home('identity-refused')
        self.write_identity_anchors(refused_home)
        target = refused_home / 'target-gh'
        target.mkdir(mode=0o700)
        os.symlink(target, refused_home / '.config/gh-ai')
        refused = doctor._check_github_identity(doctor._Scope(
            str(refused_home), self.identity_env(refused_home)))
        self.assertEqual((refused['code'], refused['status']),
                         ('AI_GH_CONFIG_SYMLINK', 'FAIL'))
        self.assertEqual(refused['details'], {
            'owner_anchors': 'OK',
            'ai_gh_config_dir_state': 'REFUSED',
            'ai_gh_config_dir_code': 'AI_GH_CONFIG_SYMLINK',
        })
        self.assertTrue(refused['remediation'].strip())
        self.assertNotIn(str(refused_home), json.dumps(refused))

    def test_github_identity_component_first_code_order(self):
        both_refused_home = self.make_identity_home('identity-both-refused')
        self.write_identity_anchors(both_refused_home, mode=0o644)
        target = both_refused_home / 'target-gh'
        target.mkdir(mode=0o700)
        os.symlink(target, both_refused_home / '.config/gh-ai')
        both_refused = doctor._check_github_identity(doctor._Scope(
            str(both_refused_home), self.identity_env(both_refused_home)))
        self.assertEqual((both_refused['code'], both_refused['status']),
                         ('OWNER_ANCHORS_FILE_NOT_PRIVATE', 'FAIL'))
        self.assertEqual(both_refused['details'], {
            'owner_anchors': 'OWNER_ANCHORS_FILE_NOT_PRIVATE',
            'ai_gh_config_dir_state': 'REFUSED',
            'ai_gh_config_dir_code': 'AI_GH_CONFIG_SYMLINK',
        })

        refused_gh_home = self.make_identity_home('identity-absent-and-refused')
        (refused_gh_home / '.config/gh-ai').write_text(
            'synthetic placeholder\n', encoding='utf-8')
        refused_gh = doctor._check_github_identity(doctor._Scope(
            str(refused_gh_home), self.identity_env(refused_gh_home)))
        self.assertEqual((refused_gh['code'], refused_gh['status']),
                         ('AI_GH_CONFIG_NOT_DIRECTORY', 'FAIL'))
        self.assertEqual(refused_gh['details']['owner_anchors'], 'OWNER_ANCHORS_MISSING')

        both_absent_home = self.make_identity_home('identity-both-absent')
        both_absent = doctor._check_github_identity(doctor._Scope(
            str(both_absent_home), self.identity_env(both_absent_home)))
        self.assertEqual((both_absent['code'], both_absent['status']),
                         ('OWNER_ANCHORS_MISSING', 'SKIPPED'))

    def test_github_identity_component_unexpected_error_is_one_fixed_fail(self):
        home = self.make_identity_home('identity-error')
        scope = doctor._Scope(str(home), self.identity_env(home))
        with patch('llmtool.github_identity_readiness.github_identity_readiness',
                   side_effect=RuntimeError('synthetic failure ' + str(home))):
            result = doctor._check_github_identity(scope)
        self.assertEqual((result['name'], result['code'], result['status']),
                         ('github_identity', 'GITHUB_IDENTITY_CHECK_FAILED', 'FAIL'))
        self.assertEqual(result['requiredness'], 'optional')
        self.assertTrue(result['remediation'].strip())
        serialized = json.dumps(result)
        self.assertNotIn('synthetic failure', serialized)
        self.assertNotIn(str(home), serialized)

    def test_component_requiredness_and_remediation_validation_and_rules(self):
        with self.assertRaisesRegex(ValueError, 'invalid component status'):
            doctor._component('runtime', 'RUNTIME_OK', 'INVALID_STATUS')
        with self.assertRaisesRegex(ValueError, 'invalid component requiredness'):
            doctor._component('runtime', 'RUNTIME_OK', 'PASS', requiredness='invalid')
        with self.assertRaisesRegex(ValueError, 'invalid component requiredness'):
            doctor._component('unknown_component', 'UNKNOWN_CODE', 'PASS')

        with patch('llmtool.doctor.Path.home', return_value=self.user):
            components = doctor.collect_doctor_components()
        self.assertEqual(len(components), 13)
        self.assertEqual([item['name'] for item in components], [
            'runtime', 'platform', 'install_mode', 'git', 'gh', 'agent_clis',
            'developer_routes', 'dispatch_policy', 'provider_probe',
            'project_registry', 'github_identity', 'remote_checks',
            'claude_developer_account',
        ])
        for item in components:
            self.assertIn('requiredness', item)
            self.assertIn(item['requiredness'], doctor.COMPONENT_REQUIREDNESS)
            self.assertIn('remediation', item)
            self.assertIsInstance(item['remediation'], str)
            if item['status'] == 'PASS':
                self.assertEqual(item['remediation'], '')
            else:
                self.assertTrue(item['remediation'].strip())
                self.assertNotIn('gh auth status', item['remediation'])
                self.assertNotIn('llmtool doctor', item['remediation'])
                self.assertNotIn(str(self.user), item['remediation'])

        expected_requiredness = {
            'runtime': 'required',
            'platform': 'required',
            'install_mode': 'required',
            'git': 'required',
            'gh': 'optional',
            'agent_clis': 'required',
            'developer_routes': 'required',
            'dispatch_policy': 'required',
            'provider_probe': 'optional',
            'project_registry': 'optional',
            'github_identity': 'optional',
            'remote_checks': 'optional',
            'claude_developer_account': 'optional',
            'config': 'required',
            'diagnostics_store': 'required',
        }
        for name, req in expected_requiredness.items():
            pass_entry = doctor._component(name, 'SOME_OK', 'PASS')
            self.assertEqual(pass_entry['requiredness'], req)
            self.assertEqual(pass_entry['remediation'], '')

        non_pass_cases = [
            ('runtime', 'RUNTIME_PYTHON_UNSUPPORTED', 'FAIL'),
            ('runtime', 'RUNTIME_PYYAML_MISSING', 'FAIL'),
            ('platform', 'PLATFORM_UNSUPPORTED', 'FAIL'),
            ('install_mode', 'LLMTOOL_ARTIFACT_METADATA_MISSING', 'FAIL'),
            ('git', 'GIT_MISSING', 'FAIL'),
            ('gh', 'GH_CLI_MISSING', 'SKIPPED'),
            ('gh', 'GH_AUTH_UNAUTHENTICATED', 'FAIL'),
            ('agent_clis', 'AGENT_CLIS_NONE_AVAILABLE', 'FAIL'),
            ('developer_routes', 'ROUTE_CONFIG_INVALID', 'FAIL'),
            ('dispatch_policy', 'WORKER_POLICY_MISSING', 'FAIL'),
            ('provider_probe', 'PROVIDER_PROBE_NOT_RUN', 'NOT_RUN'),
            ('project_registry', 'PROJECT_REGISTRY_ABSENT', 'SKIPPED'),
            ('project_registry', 'PROJECT_REGISTRY_MISSING', 'FAIL'),
            ('github_identity', 'OWNER_ANCHORS_MISSING', 'SKIPPED'),
            ('github_identity', 'AI_GH_CONFIG_NOT_OWNED', 'FAIL'),
            ('github_identity', 'GITHUB_IDENTITY_CHECK_FAILED', 'FAIL'),
            ('remote_checks', 'REMOTE_CHECK_SETTING_NOT_SET', 'SKIPPED'),
            ('remote_checks', 'REMOTE_CHECK_SETTING_MODE_INVALID', 'FAIL'),
            ('remote_checks', 'REMOTE_CHECKS_CHECK_FAILED', 'FAIL'),
            ('claude_developer_account', 'CLAUDE_DEVELOPER_ACCOUNT_SKIPPED', 'SKIPPED'),
            ('claude_developer_account', 'CLAUDE_DEVELOPER_ACCOUNT_UNCONFIGURED', 'FAIL'),
            ('claude_developer_account', 'CLAUDE_DEVELOPER_ACCOUNT_CHECK_FAILED', 'FAIL'),
            ('claude_developer_account', 'ROLE_CONFIG_INVALID', 'FAIL'),
            ('config', 'CONFIG_INVALID', 'FAIL'),
            ('diagnostics_store', 'STORE_UNAVAILABLE', 'FAIL'),
        ]
        for name, code, status in non_pass_cases:
            entry = doctor._component(name, code, status)
            self.assertEqual(entry['requiredness'], expected_requiredness[name])
            self.assertTrue(entry['remediation'].strip(), (name, code))
            self.assertNotIn('gh auth status', entry['remediation'])
            self.assertNotIn('llmtool doctor', entry['remediation'])

    def test_cli_doctor_json_roles_report_resolved_unresolved_and_unavailable(self):
        fake_components = [
            doctor._component('runtime', 'RUNTIME_OK', 'PASS'),
            doctor._component('install_mode', 'INSTALL_MODE_SOURCE', 'PASS'),
            doctor._component('platform', 'PLATFORM_TARGETED', 'PASS'),
            doctor._component('git', 'GIT_AVAILABLE', 'PASS'),
            doctor._component('gh', 'GH_CLI_MISSING', 'SKIPPED'),
            doctor._component('agent_clis', 'AGENT_CLIS_ALL_AVAILABLE', 'PASS'),
            doctor._component('developer_routes', 'DEVELOPER_ROUTES_OK', 'PASS'),
            doctor._component('dispatch_policy', 'DISPATCH_POLICY_OK', 'PASS'),
            doctor._check_provider_probe(),
            doctor._component('project_registry', 'PROJECT_REGISTRY_ABSENT', 'SKIPPED'),
            doctor._component('github_identity', 'GITHUB_IDENTITY_OK', 'PASS', {
                'owner_anchors': 'OK',
                'ai_gh_config_dir_state': 'PRESENT',
                'ai_gh_config_dir_code': 'OK',
            }),
            doctor._component('remote_checks', 'REMOTE_CHECK_SETTING_NOT_SET', 'SKIPPED', {
                'projects': [],
            }),
            doctor._component('claude_developer_account',
                              'CLAUDE_DEVELOPER_ACCOUNT_SKIPPED', 'SKIPPED'),
        ]
        expected_summary = {'pass': 8, 'fail': 0, 'not_run': 1, 'skipped': 4}
        expected_names = {item['name'] for item in fake_components}

        # 1. Resolved roles report in a throwaway home.
        roles_status, roles_out, roles_err = self.invoke(('roles',))
        self.assertEqual((roles_status, roles_err), (0, ''))
        expected_lines = roles_out.splitlines()

        with patch('llmtool.doctor.shutil.which', return_value='/usr/bin/codex'), \
                patch('llmtool.doctor.collect_doctor_components', return_value=fake_components):
            status, out, err = self.invoke(('doctor', '--json'))
            strict_status, strict_out, strict_err = self.invoke(('doctor', '--json', '--strict'))
            text_status, text_out, text_err = self.invoke(('doctor',))

        self.assertEqual((status, err), (0, ''))
        self.assertEqual((strict_status, strict_err), (0, ''))
        self.assertEqual((text_status, text_err), (0, ''))
        self.assertNotIn('roles_report', text_out)
        for raw in (out, strict_out):
            payload = json.loads(raw)
            self.assertEqual(payload['overall'], 'ready')
            self.assertFalse(payload['degraded'])
            self.assertEqual(payload['summary'], expected_summary)
            self.assertEqual({item['name'] for item in payload['components']}, expected_names)
            self.assertEqual(payload['roles_report'], {
                'state': 'ok',
                'lines': expected_lines,
            })

        # 2. Unresolved role in the throwaway home leaves overall/summary/components/exit unchanged.
        config_path = self.user / '.config/llmtool/config.yaml'
        missing_dir = self.base / 'missing-account-dir'
        config_path.write_text(
            'providers:\n'
            '  default:\n'
            '    type: codex-cli\n'
            'accounts:\n'
            '  acct:\n'
            '    kind: codex\n'
            f'    config_dir: {missing_dir}\n'
            'roles:\n'
            '  codex-developer:\n'
            '    account: acct\n',
            encoding='utf-8',
        )
        unresolved_roles_status, unresolved_roles_out, unresolved_roles_err = self.invoke(('roles',))
        self.assertEqual((unresolved_roles_status, unresolved_roles_err), (1, ''))
        unresolved_lines = unresolved_roles_out.splitlines()
        self.assertIn('codex-developer\tERROR\tROLE_ACCOUNT_DIR_INVALID', unresolved_lines)

        with patch('llmtool.doctor.shutil.which', return_value='/usr/bin/codex'), \
                patch('llmtool.doctor.collect_doctor_components', return_value=fake_components):
            status, out, err = self.invoke(('doctor', '--json'))
            strict_status, strict_out, strict_err = self.invoke(('doctor', '--json', '--strict'))

        self.assertEqual((status, err), (0, ''))
        self.assertEqual((strict_status, strict_err), (0, ''))
        for raw in (out, strict_out):
            self.assertNotIn(str(self.base), raw)
            payload = json.loads(raw)
            self.assertEqual(payload['overall'], 'ready')
            self.assertFalse(payload['degraded'])
            self.assertEqual(payload['summary'], expected_summary)
            self.assertEqual({item['name'] for item in payload['components']}, expected_names)
            self.assertEqual(payload['roles_report'], {
                'state': 'failed',
                'lines': unresolved_lines,
            })

        # 3. Unavailable roles report carries one fixed code and no lines, leaving doctor results unchanged.
        with patch('llmtool.doctor.shutil.which', return_value='/usr/bin/codex'), \
                patch('llmtool.doctor.collect_doctor_components', return_value=fake_components), \
                patch('llmtool.doctor.roles_cli.role_lines',
                      side_effect=RuntimeError('synthetic failure ' + str(self.user))):
            status, out, err = self.invoke(('doctor', '--json'))
            strict_status, strict_out, strict_err = self.invoke(('doctor', '--json', '--strict'))

        self.assertEqual((status, err), (0, ''))
        self.assertEqual((strict_status, strict_err), (0, ''))
        for raw in (out, strict_out):
            self.assertNotIn('synthetic failure', raw)
            self.assertNotIn(str(self.base), raw)
            payload = json.loads(raw)
            self.assertEqual(payload['overall'], 'ready')
            self.assertFalse(payload['degraded'])
            self.assertEqual(payload['summary'], expected_summary)
            self.assertEqual({item['name'] for item in payload['components']}, expected_names)
            self.assertEqual(payload['roles_report'], {
                'state': 'unavailable',
                'lines': [],
                'refusal': doctor.DOCTOR_ROLES_REPORT_FAILED,
            })


if __name__ == '__main__':
    unittest.main()
