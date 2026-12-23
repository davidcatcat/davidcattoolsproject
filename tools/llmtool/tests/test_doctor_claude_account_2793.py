"""#2793: doctor reports the claude-developer account folder read-only.

The role account check reports fixed codes only, reads the supplied home and
environment, shows no folder or account name, starts no program and writes
nothing. A failure is optional and does not stop the report.
"""

import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest import mock

import yaml

from llmtool import doctor, worker_dispatch


class DoctorClaudeDeveloperAccountTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name).resolve()
        self.home = self.base / 'home'
        self.config = self.home / '.config/llmtool'
        self.config.mkdir(parents=True)
        self.home.chmod(0o755)
        (self.home / '.config').chmod(0o755)
        self.config.chmod(0o700)
        self.folder = self.base / 'claude-private-folder'
        self.folder.mkdir(mode=0o700)
        self.folder.chmod(0o700)
        self.account_name = 'example-account'
        self.environ = {
            'HOME': str(self.home),
            'PATH': os.defpath,
            'XDG_CONFIG_HOME': str(self.home / '.config'),
            'XDG_STATE_HOME': str(self.home / '.local/state'),
        }
        self.scope = doctor._Scope(str(self.home), self.environ)

    def write_user_config(self, document, home=None):
        config_dir = ((self.home if home is None else home) / '.config/llmtool')
        config_dir.mkdir(parents=True, exist_ok=True)
        config_dir.chmod(0o700)
        path = config_dir / 'config.yaml'
        path.write_text(yaml.safe_dump(document), encoding='utf-8')
        return path

    def base_document(self):
        return {'providers': {'default': {'type': 'codex-cli'}}}

    def account_document(self, folder=None):
        document = self.base_document()
        document['accounts'] = {
            self.account_name: {
                'kind': 'claude',
                'config_dir': str(self.folder if folder is None else folder),
            },
        }
        document['roles'] = {
            'claude-developer': {'account': self.account_name},
        }
        return document

    def allowed(self, allowed=True, code='OWNER_POLICY_ALLOWED'):
        decision = worker_dispatch.PolicyDecision(
            'claude-developer', allowed, code, 'a' * 64)
        return mock.patch('llmtool.worker_dispatch.evaluate_for',
                          return_value=decision)

    def assert_no_private_values(self, result, *extra):
        serialized = json.dumps(result)
        for value in (str(self.base), str(self.folder), self.account_name, *extra):
            self.assertNotIn(value, serialized)

    def test_policy_not_allowing_or_unreadable_is_skipped(self):
        for code in ('OWNER_PAUSED', 'OWNER_ASSIGNMENT_REQUIRED',
                     'WORKER_POLICY_MISSING', 'WORKER_REPOSITORY_CONFIG_INVALID'):
            with self.subTest(code=code), \
                    self.allowed(False, code):
                result = doctor._check_claude_developer_account(self.scope)
            self.assertEqual((result['name'], result['code'], result['status']),
                             ('claude_developer_account',
                              'CLAUDE_DEVELOPER_ACCOUNT_SKIPPED', 'SKIPPED'))
            self.assertEqual(result['requiredness'], 'optional')
            self.assertTrue(result['remediation'].strip())
            self.assert_no_private_values(result)

    def test_a_user_with_other_workers_only_gets_skipped(self):
        self.write_user_config({
            'providers': {'default': {'type': 'codex-cli'}},
            'accounts': {'other-account': {
                'kind': 'codex', 'config_dir': str(self.folder)}},
            'roles': {'codex-developer': {'account': 'other-account'}},
        })

        def evaluate(worker_key, **kwargs):
            allowed = worker_key != 'claude-developer'
            self.assertIn(worker_key, worker_dispatch.WORKERS)
            return worker_dispatch.PolicyDecision(
                worker_key, allowed, 'OWNER_POLICY_ALLOWED' if allowed
                else 'OWNER_PAUSED', 'a' * 64)

        with mock.patch('llmtool.worker_dispatch.evaluate_for',
                        side_effect=evaluate):
            result = doctor._check_claude_developer_account(self.scope)
        self.assertEqual((result['code'], result['status']),
                         ('CLAUDE_DEVELOPER_ACCOUNT_SKIPPED', 'SKIPPED'))
        self.assertNotIn('other-account', json.dumps(result))

    def test_allowed_with_private_folder_passes_without_private_values(self):
        self.write_user_config(self.account_document())
        sentinel = self.folder / 'synthetic-sentinel'
        sentinel.write_text('kept\n', encoding='utf-8')
        before = {
            str(path.relative_to(self.base)): (
                path.lstat().st_mode, path.lstat().st_size,
                path.lstat().st_mtime_ns,
                path.read_bytes() if path.is_file() else None)
            for path in [self.base, *self.base.rglob('*')]
        }
        with self.allowed(), \
                mock.patch('subprocess.Popen', side_effect=AssertionError('program started')), \
                mock.patch('subprocess.run', side_effect=AssertionError('program started')):
            result = doctor._check_claude_developer_account(self.scope)
        self.assertEqual(result, {
            'name': 'claude_developer_account',
            'code': 'CLAUDE_DEVELOPER_ACCOUNT_OK',
            'status': 'PASS',
            'requiredness': 'optional',
            'remediation': '',
        })
        self.assert_no_private_values(result)
        after = {
            str(path.relative_to(self.base)): (
                path.lstat().st_mode, path.lstat().st_size,
                path.lstat().st_mtime_ns,
                path.read_bytes() if path.is_file() else None)
            for path in [self.base, *self.base.rglob('*')]
        }
        self.assertEqual(after, before)

    def test_missing_unconfigured_or_nonprivate_folder_fails_unconfigured(self):
        cases = []
        document = self.base_document()
        self.write_user_config(document)
        cases.append(('no account', document))
        missing = self.base / 'absent-folder'
        cases.append(('missing folder', self.account_document(missing)))
        cases.append(('non-private folder', self.account_document()))
        for label, document in cases:
            with self.subTest(label=label):
                self.write_user_config(document)
                self.folder.chmod(0o770 if label == 'non-private folder' else 0o700)
                try:
                    with self.allowed():
                        result = doctor._check_claude_developer_account(self.scope)
                finally:
                    self.folder.chmod(0o700)
                self.assertEqual((result['code'], result['status']),
                                 ('CLAUDE_DEVELOPER_ACCOUNT_UNCONFIGURED', 'FAIL'))
                self.assertEqual(result['requiredness'], 'optional')
                self.assertTrue(result['remediation'].strip())
                self.assert_no_private_values(result)

    def test_another_role_setting_mistake_uses_role_config_code(self):
        document = self.account_document()
        document['roles']['claude-developer']['provider'] = 'codex'
        self.write_user_config(document)
        with self.allowed():
            result = doctor._check_claude_developer_account(self.scope)
        self.assertEqual((result['code'], result['status']),
                         ('ROLE_CONFIG_INVALID', 'FAIL'))
        self.assert_no_private_values(result)

    def test_unexpected_error_is_one_fixed_fail_and_report_continues(self):
        self.write_user_config(self.account_document())
        with self.allowed(), \
                mock.patch('llmtool.role_config.resolve_role',
                           side_effect=RuntimeError('synthetic failure ' + str(self.base))):
            result = doctor._check_claude_developer_account(self.scope)
            components = doctor.collect_doctor_components(scope=self.scope)
        self.assertEqual((result['name'], result['code'], result['status']),
                         ('claude_developer_account',
                          'CLAUDE_DEVELOPER_ACCOUNT_CHECK_FAILED', 'FAIL'))
        self.assertEqual(result['requiredness'], 'optional')
        self.assertTrue(result['remediation'].strip())
        self.assert_no_private_values(result, 'synthetic failure')
        found = [item for item in components
                 if item['name'] == 'claude_developer_account']
        self.assertEqual(len(found), 1)
        self.assertEqual(found[0]['code'], 'CLAUDE_DEVELOPER_ACCOUNT_CHECK_FAILED')
        self.assertGreater(len(components), 1)

    def test_given_home_files_are_read(self):
        other = self.base / 'other-home'
        other_config = other / '.config/llmtool'
        other_config.mkdir(parents=True)
        other.chmod(0o755)
        (other / '.config').chmod(0o755)
        other_config.chmod(0o700)
        other_folder = self.base / 'other-private-folder'
        other_folder.mkdir(mode=0o700)
        other_folder.chmod(0o700)
        self.write_user_config(self.account_document(other_folder), home=other)
        other_environ = {
            'HOME': str(other),
            'PATH': os.defpath,
            'XDG_CONFIG_HOME': str(other / '.config'),
            'XDG_STATE_HOME': str(other / '.local/state'),
        }
        self.assertFalse((self.home / '.config/llmtool/config.yaml').exists())
        with self.allowed(), \
                mock.patch.object(doctor.Path, 'home', return_value=self.home):
            direct = doctor._check_claude_developer_account(
                doctor._Scope(str(other), other_environ))
            result = doctor.readiness(home=other, environ=other_environ)
        self.assertEqual((direct['code'], direct['status']),
                         ('CLAUDE_DEVELOPER_ACCOUNT_OK', 'PASS'))
        component = [item for item in result.components
                     if item['name'] == 'claude_developer_account'][0]
        self.assertEqual((component['code'], component['status']),
                         ('CLAUDE_DEVELOPER_ACCOUNT_OK', 'PASS'))
        self.assertNotIn(str(other), json.dumps(component))
        self.assertNotIn(str(other_folder), json.dumps(component))

    def test_failure_is_optional_and_does_not_stop_readiness(self):
        self.write_user_config(self.base_document())
        with self.allowed():
            result = doctor.readiness(home=self.home, environ=self.environ)
        component = [item for item in result.components
                     if item['name'] == 'claude_developer_account'][0]
        self.assertEqual((component['code'], component['status']),
                         ('CLAUDE_DEVELOPER_ACCOUNT_UNCONFIGURED', 'FAIL'))
        self.assertEqual(component['requiredness'], 'optional')
        self.assertNotIn('claude_developer_account', result.required_failures)
        others = [item for item in result.components
                  if item['name'] != 'claude_developer_account']
        with self.allowed(), \
                mock.patch.object(doctor, 'collect_doctor_components',
                                  return_value=others):
            baseline = doctor.readiness(home=self.home, environ=self.environ)
        self.assertEqual(result.overall, baseline.overall)
        self.assertEqual(result.required_failures, baseline.required_failures)

    def test_component_follows_remote_checks_in_collection(self):
        with self.allowed():
            components = doctor.collect_doctor_components(scope=self.scope)
        names = [item['name'] for item in components]
        self.assertEqual(names[-2:], ['remote_checks', 'claude_developer_account'])


if __name__ == '__main__':
    unittest.main()
