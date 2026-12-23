"""Tests for the platform component of `llmtool doctor --json` (issue #3094)."""

import io
import json
import os
import tempfile
import unittest
from contextlib import ExitStack, redirect_stderr, redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from llmtool import cli, doctor


class DoctorPlatformComponentTests(unittest.TestCase):
    def check(self, system, machine):
        with patch.object(doctor.sys, 'platform', system), \
                patch.object(doctor.os, 'uname',
                             return_value=SimpleNamespace(machine=machine), create=True), \
                patch.object(doctor.platform, 'machine', return_value=machine):
            return doctor._check_platform()

    def assert_targeted(self, result, family, machine):
        self.assertEqual(result, {
            'name': 'platform',
            'code': 'PLATFORM_TARGETED',
            'status': 'PASS',
            'requiredness': 'required',
            'remediation': '',
            'details': {'os_family': family, 'architecture': machine},
        })
        serialized = json.dumps(result)
        self.assertNotIn('verified', serialized)
        self.assertNotIn('certified', serialized)

    @staticmethod
    def patch_platform(stack, system, machine):
        stack.enter_context(patch.object(doctor.sys, 'platform', system))
        stack.enter_context(patch.object(
            doctor.os, 'uname', return_value=SimpleNamespace(machine=machine),
            create=True))
        stack.enter_context(patch.object(doctor.platform, 'machine', return_value=machine))

    def patch_other_checks(self, stack):
        components = {
            '_check_runtime': doctor._component('runtime', 'RUNTIME_OK', 'PASS'),
            '_check_install_mode': doctor._component(
                'install_mode', 'INSTALL_MODE_SOURCE', 'PASS'),
            '_check_git': doctor._component('git', 'GIT_AVAILABLE', 'PASS'),
            '_check_gh': doctor._component('gh', 'GH_CLI_MISSING', 'SKIPPED'),
            '_check_agent_clis': doctor._component(
                'agent_clis', 'AGENT_CLIS_ALL_AVAILABLE', 'PASS'),
            '_check_developer_routes': doctor._component(
                'developer_routes', 'DEVELOPER_ROUTES_OK', 'PASS'),
            '_check_dispatch_policy': doctor._component(
                'dispatch_policy', 'DISPATCH_POLICY_OK', 'PASS'),
            '_check_provider_probe': doctor._component(
                'provider_probe', 'PROVIDER_PROBE_NOT_RUN', 'NOT_RUN'),
            '_check_project_registry': doctor._component(
                'project_registry', 'PROJECT_REGISTRY_ABSENT', 'SKIPPED'),
            '_check_github_identity': doctor._component(
                'github_identity', 'OWNER_ANCHORS_MISSING', 'SKIPPED'),
            '_check_remote_checks': doctor._component(
                'remote_checks', 'REMOTE_CHECK_SETTING_NOT_SET', 'SKIPPED', {
                    'projects': []}),
            '_check_claude_developer_account': doctor._component(
                'claude_developer_account', 'CLAUDE_DEVELOPER_ACCOUNT_SKIPPED',
                'SKIPPED'),
        }
        for name, component in components.items():
            stack.enter_context(patch.object(doctor, name, return_value=component))

    def json_report(self, system, machine):
        with ExitStack() as stack:
            self.patch_platform(stack, system, machine)
            self.patch_other_checks(stack)
            stack.enter_context(patch.object(
                doctor, 'doctor_output', return_value=('', False, 'ready')))
            return doctor._doctor_json_report()

    def test_macos_is_a_targeted_platform(self):
        self.assert_targeted(self.check('darwin', 'arm64'), 'macOS', 'arm64')

    def test_linux_is_a_targeted_platform(self):
        self.assert_targeted(self.check('linux', 'x86_64'), 'Linux', 'x86_64')

    def test_unusual_architecture_is_reported_as_observed(self):
        self.assert_targeted(self.check('linux', 'mips64'), 'Linux', 'mips64')

    def test_windows_is_an_unsupported_platform(self):
        result = self.check('win32', 'AMD64')
        self.assertEqual(result, {
            'name': 'platform',
            'code': 'PLATFORM_UNSUPPORTED',
            'status': 'FAIL',
            'requiredness': 'required',
            'remediation': 'Run llmtool on a targeted operating system (macOS or Linux).',
            'details': {'os_family': 'Windows', 'architecture': 'AMD64'},
        })
        self.assertNotIn('verified', json.dumps(result))
        self.assertNotIn('certified', json.dumps(result))

    def test_json_report_carries_platform_and_counts(self):
        targeted = {
            'name': 'platform',
            'code': 'PLATFORM_TARGETED',
            'status': 'PASS',
            'requiredness': 'required',
            'remediation': '',
            'details': {'os_family': 'macOS', 'architecture': 'arm64'},
        }
        text, degraded, overall, any_fail, store_error = self.json_report('darwin', 'arm64')
        payload = json.loads(text)
        by_name = {item['name']: item for item in payload['components']}
        self.assertEqual(len(payload['components']), 13)
        self.assertEqual(by_name['platform'], targeted)
        self.assertEqual(by_name['github_identity']['name'], 'github_identity')
        self.assertEqual(by_name['remote_checks']['name'], 'remote_checks')
        self.assertEqual(by_name['claude_developer_account']['name'],
                         'claude_developer_account')
        self.assertEqual(payload['summary'],
                         {'pass': 7, 'fail': 0, 'not_run': 1, 'skipped': 5})
        self.assertEqual(payload['overall'], 'ready')
        self.assertFalse(degraded)
        self.assertFalse(any_fail)
        self.assertFalse(store_error)

        unsupported = {
            'name': 'platform',
            'code': 'PLATFORM_UNSUPPORTED',
            'status': 'FAIL',
            'requiredness': 'required',
            'remediation': 'Run llmtool on a targeted operating system (macOS or Linux).',
            'details': {'os_family': 'Windows', 'architecture': 'AMD64'},
        }
        text, degraded, overall, any_fail, store_error = self.json_report('win32', 'AMD64')
        payload = json.loads(text)
        by_name = {item['name']: item for item in payload['components']}
        self.assertEqual(len(payload['components']), 13)
        self.assertEqual(by_name['platform'], unsupported)
        self.assertEqual(by_name['github_identity']['name'], 'github_identity')
        self.assertEqual(by_name['remote_checks']['name'], 'remote_checks')
        self.assertEqual(by_name['claude_developer_account']['name'],
                         'claude_developer_account')
        self.assertEqual(payload['summary'],
                         {'pass': 6, 'fail': 1, 'not_run': 1, 'skipped': 5})
        self.assertEqual(payload['overall'], 'not-ready')
        self.assertFalse(degraded)
        self.assertTrue(any_fail)
        self.assertFalse(store_error)

    @staticmethod
    def tree(root):
        result = {}
        for item in [root, *root.rglob('*')]:
            info = item.lstat()
            raw = item.read_bytes() if item.is_file() else None
            result[str(item.relative_to(root))] = (
                info.st_mode, info.st_size, info.st_mtime_ns, raw,
            )
        return result

    def test_json_run_with_platform_component_writes_nothing(self):
        with tempfile.TemporaryDirectory() as temp:
            base = Path(temp).resolve()
            user = base / 'user'
            project = base / 'project'
            state = base / 'state'
            project.mkdir()
            config_path = user / '.config' / 'llmtool' / 'config.yaml'
            config_path.parent.mkdir(parents=True)
            config_path.write_text(
                'providers:\n  default:\n    type: codex-cli\n', encoding='utf-8')
            before = self.tree(base)
            out = io.StringIO()
            err = io.StringIO()
            with ExitStack() as stack:
                stack.enter_context(patch('llmtool.config.Path.home', return_value=user))
                stack.enter_context(patch('llmtool.config.Path.cwd', return_value=project))
                stack.enter_context(patch('llmtool.doctor.Path.home', return_value=user))
                # Pin diagnostics state under the temporary base; never fall
                # back to the default ~/.local/state/llmtool location.
                stack.enter_context(patch.dict(
                    os.environ, {'LLMTOOL_HOME': str(state)}, clear=True))
                self.patch_platform(stack, 'linux', 'x86_64')
                self.patch_other_checks(stack)
                stack.enter_context(redirect_stdout(out))
                stack.enter_context(redirect_stderr(err))
                status = cli.main(['doctor', '--json'])
            self.assertEqual((status, err.getvalue()), (0, ''))
            payload = json.loads(out.getvalue())
            by_name = {item['name']: item for item in payload['components']}
            self.assertEqual(by_name['platform']['code'], 'PLATFORM_TARGETED')
            self.assertEqual(by_name['platform']['details'],
                             {'os_family': 'Linux', 'architecture': 'x86_64'})
            self.assertEqual(self.tree(base), before)
            self.assertFalse((base / '.local').exists())


if __name__ == '__main__':
    unittest.main()
