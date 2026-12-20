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

from llmtool import cli, developer_routes, doctor, worker_dispatch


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
        with patch('llmtool.doctor.shutil.which', return_value=None):
            res = doctor._check_gh()
        self.assertEqual((res['name'], res['code'], res['status']), ('gh', 'GH_CLI_MISSING', 'SKIPPED'))

        with patch('llmtool.doctor.shutil.which', return_value='/usr/local/bin/gh'), \
                patch('llmtool.doctor.subprocess.run', return_value=SimpleNamespace(returncode=0)) as run_mock:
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
                patch('llmtool.doctor.subprocess.run', return_value=SimpleNamespace(returncode=1)):
            res = doctor._check_gh()
        self.assertEqual((res['code'], res['status']), ('GH_AUTH_UNAUTHENTICATED', 'FAIL'))

        with patch('llmtool.doctor.shutil.which', return_value='/usr/local/bin/gh'), \
                patch('llmtool.doctor.subprocess.run', side_effect=subprocess.TimeoutExpired('gh', 10)):
            res = doctor._check_gh()
        self.assertEqual((res['code'], res['status']), ('GH_AUTH_TIMEOUT', 'FAIL'))

        with patch('llmtool.doctor.shutil.which', return_value='/usr/local/bin/gh'), \
                patch('llmtool.doctor.subprocess.run', side_effect=OSError('exec error')):
            res = doctor._check_gh()
        self.assertEqual((res['code'], res['status']), ('GH_AUTH_ERROR', 'FAIL'))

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
        self.assertEqual(payload['summary'], {'pass': 7, 'fail': 0, 'not_run': 1, 'skipped': 2})
        by_name = {item['name']: item for item in payload['components']}
        self.assertEqual(set(by_name), {
            'runtime', 'install_mode', 'platform', 'git', 'gh',
            'agent_clis', 'developer_routes', 'dispatch_policy', 'provider_probe',
            'project_registry',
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
        ]
        with patch('llmtool.doctor.collect_doctor_components', return_value=fake_components):
            status, out, err = self.invoke(('doctor', '--json'))
            strict_status, strict_out, strict_err = self.invoke(('doctor', '--json', '--strict'))

        self.assertEqual((status, err), (0, ''))
        payload = json.loads(out)
        self.assertEqual(payload['overall'], 'not-ready')
        self.assertFalse(payload['degraded'])
        self.assertEqual(payload['summary'], {'pass': 7, 'fail': 1, 'not_run': 1, 'skipped': 2})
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
        ]
        with patch('llmtool.doctor.shutil.which', return_value='/usr/bin/codex'), \
                patch('llmtool.doctor.collect_doctor_components', return_value=fake_components), \
                patch.object(doctor.DiagnosticsReader, 'inspect_store',
                             side_effect=doctor.ReaderError('STORE_UNSAFE')):
            status, out, err = self.invoke(('doctor', '--json'))
        self.assertEqual((status, err), (1, ''))
        payload = json.loads(out)
        self.assertEqual(payload['overall'], 'not-ready')
        self.assertEqual(payload['summary'], {'pass': 7, 'fail': 1, 'not_run': 1, 'skipped': 2})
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
        self.assertEqual(both_payload['summary'], {'pass': 7, 'fail': 2, 'not_run': 1, 'skipped': 2})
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

    def test_component_requiredness_and_remediation_validation_and_rules(self):
        with self.assertRaisesRegex(ValueError, 'invalid component status'):
            doctor._component('runtime', 'RUNTIME_OK', 'INVALID_STATUS')
        with self.assertRaisesRegex(ValueError, 'invalid component requiredness'):
            doctor._component('runtime', 'RUNTIME_OK', 'PASS', requiredness='invalid')
        with self.assertRaisesRegex(ValueError, 'invalid component requiredness'):
            doctor._component('unknown_component', 'UNKNOWN_CODE', 'PASS')

        with patch('llmtool.doctor.Path.home', return_value=self.user):
            components = doctor.collect_doctor_components()
        self.assertGreaterEqual(len(components), 10)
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
            ('config', 'CONFIG_INVALID', 'FAIL'),
            ('diagnostics_store', 'STORE_UNAVAILABLE', 'FAIL'),
        ]
        for name, code, status in non_pass_cases:
            entry = doctor._component(name, code, status)
            self.assertEqual(entry['requiredness'], expected_requiredness[name])
            self.assertTrue(entry['remediation'].strip(), (name, code))
            self.assertNotIn('gh auth status', entry['remediation'])
            self.assertNotIn('llmtool doctor', entry['remediation'])


if __name__ == '__main__':
    unittest.main()
