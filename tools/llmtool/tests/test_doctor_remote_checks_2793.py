"""#2793: doctor reports the remote-checks setting read-only."""

from __future__ import annotations

import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest import mock

from llmtool import doctor


def _ssh_place(**overrides):
    place = {
        'id': 'build-one',
        'kind': 'ssh',
        'host': 'build-host.example',
        'user': 'runner',
        'repo_path': '/srv/other-repository',
        'python': '/usr/bin/python3',
        'capacity': 2,
        'routes': {
            'claude': {
                'executable': '/usr/local/bin/claude',
                'signin': '/srv/signin-alpha',
                'confinement': 'place',
            },
        },
    }
    place.update(overrides)
    return place


def _ci_place(**overrides):
    place = {
        'id': 'ci-one',
        'kind': 'ci',
        'workflow': '.github/workflows/tests.yml',
    }
    place.update(overrides)
    return place


class DoctorRemoteChecksTest(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name).resolve()
        self.home = self.base / 'home'
        self.config = self.home / '.config' / 'llmtool'
        self.config.mkdir(parents=True)
        self.home.chmod(0o755)
        (self.home / '.config').chmod(0o755)
        self.config.chmod(0o700)
        self.places = self.config / 'places.json'
        self.setting = self.config / 'remote-checks.json'
        (self.config / 'config.yaml').write_text(
            'providers:\n  default:\n    type: codex-cli\n', encoding='utf-8')
        self.environ = {
            'HOME': str(self.home),
            'PATH': os.defpath,
            'XDG_CONFIG_HOME': str(self.home / '.config'),
            'XDG_STATE_HOME': str(self.home / '.local/state'),
        }
        self.scope = doctor._Scope(str(self.home), self.environ)

    def write_json(self, path, value, mode=0o600):
        path.write_text(json.dumps(value), encoding='utf-8')
        path.chmod(mode)
        return path

    def write_good_setting(self, home=None):
        config = (self.home / '.config' / 'llmtool'
                  if home is None else home / '.config' / 'llmtool')
        self.write_json(config / 'places.json', {'places': [_ssh_place()]})
        self.write_json(config / 'remote-checks.json', {
            'example-project': {
                'place_id': 'build-one',
                'repo_path': '/srv/example-project',
            },
            'alpha-project': {
                'place_id': 'build-one',
                'repo_path': '/srv/alpha-project',
            },
        })
        return config

    def assert_no_private_values(self, result, *extra):
        serialized = json.dumps(result)
        for value in (
                str(self.base), 'build-one', 'build-host.example',
                'runner', '/srv/', *extra):
            self.assertNotIn(value, serialized)

    def test_no_file_is_skipped(self):
        result = doctor._check_remote_checks(self.scope)
        self.assertEqual((result['name'], result['code'], result['status']),
                         ('remote_checks', 'REMOTE_CHECK_SETTING_NOT_SET',
                          'SKIPPED'))
        self.assertEqual(result['requiredness'], 'optional')
        self.assertEqual(result['details'], {'projects': []})
        self.assertTrue(result['remediation'].strip())
        self.assert_no_private_values(result)

    def test_good_file_passes_with_only_project_keys(self):
        self.write_good_setting()
        result = doctor._check_remote_checks(self.scope)
        self.assertEqual((result['name'], result['code'], result['status']),
                         ('remote_checks', 'REMOTE_CHECK_SETTING_OK', 'PASS'))
        self.assertEqual(result['requiredness'], 'optional')
        self.assertEqual(result['remediation'], '')
        self.assertEqual(result['details'],
                         {'projects': ['alpha-project', 'example-project']})
        self.assert_no_private_values(result)

    def test_wrong_rights_fails_with_setting_code(self):
        self.write_good_setting()
        self.setting.chmod(0o644)
        result = doctor._check_remote_checks(self.scope)
        self.assertEqual((result['code'], result['status']),
                         ('REMOTE_CHECK_SETTING_MODE_INVALID', 'FAIL'))
        self.assertTrue(result['remediation'].strip())
        self.assert_no_private_values(result)

    def test_missing_place_fails_with_setting_code(self):
        self.write_json(self.places, {'places': [_ssh_place()]})
        self.write_json(self.setting, {
            'example-project': {
                'place_id': 'absent-place',
                'repo_path': '/srv/example-project',
            },
        })
        result = doctor._check_remote_checks(self.scope)
        self.assertEqual((result['code'], result['status']),
                         ('REMOTE_CHECK_SETTING_PLACE_UNKNOWN', 'FAIL'))
        self.assertTrue(result['remediation'].strip())
        self.assert_no_private_values(result, 'absent-place')

    def test_non_ssh_place_fails_with_setting_code(self):
        self.write_json(self.places, {'places': [_ci_place()]})
        self.write_json(self.setting, {
            'example-project': {
                'place_id': 'ci-one',
                'repo_path': '/srv/example-project',
            },
        })
        result = doctor._check_remote_checks(self.scope)
        self.assertEqual((result['code'], result['status']),
                         ('REMOTE_CHECK_SETTING_PLACE_KIND_INVALID', 'FAIL'))
        self.assertTrue(result['remediation'].strip())
        self.assert_no_private_values(result, 'ci-one')

    def test_unexpected_error_is_one_fixed_fail_and_does_not_stop_report(self):
        with mock.patch(
                'llmtool.remote_check_setting.check_remote_check_setting_readonly',
                side_effect=RuntimeError('synthetic failure ' + str(self.home))):
            result = doctor._check_remote_checks(self.scope)
            components = doctor.collect_doctor_components(scope=self.scope)
        self.assertEqual((result['name'], result['code'], result['status']),
                         ('remote_checks', 'REMOTE_CHECKS_CHECK_FAILED', 'FAIL'))
        self.assertEqual(result['requiredness'], 'optional')
        self.assertTrue(result['remediation'].strip())
        serialized = json.dumps(result)
        self.assertNotIn('synthetic failure', serialized)
        self.assertNotIn(str(self.base), serialized)
        remote = [item for item in components
                  if item['name'] == 'remote_checks']
        self.assertEqual(len(remote), 1)
        self.assertEqual(remote[0]['code'], 'REMOTE_CHECKS_CHECK_FAILED')
        self.assertGreater(len(components), 1)

    def test_given_home_files_are_read(self):
        other = self.base / 'other-home'
        other_config = other / '.config' / 'llmtool'
        other_config.mkdir(parents=True)
        other.chmod(0o755)
        (other / '.config').chmod(0o755)
        other_config.chmod(0o700)
        (other_config / 'config.yaml').write_text(
            'providers:\n  default:\n    type: codex-cli\n', encoding='utf-8')
        self.write_good_setting(home=other)
        self.assertFalse(self.setting.exists())
        with mock.patch.object(doctor.Path, 'home', return_value=self.home):
            direct = doctor._check_remote_checks(
                doctor._Scope(str(other), self.environ))
            result = doctor.readiness(home=other, environ=self.environ)
        self.assertEqual((direct['code'], direct['status']),
                         ('REMOTE_CHECK_SETTING_OK', 'PASS'))
        component = [item for item in result.components
                     if item['name'] == 'remote_checks'][0]
        self.assertEqual((component['code'], component['status']),
                         ('REMOTE_CHECK_SETTING_OK', 'PASS'))
        self.assertEqual(component['details'],
                         {'projects': ['alpha-project', 'example-project']})

    def test_no_record_of_place_ids_is_written(self):
        self.write_good_setting()
        history = self.config / 'place-id-endpoints.json'
        lock = self.config / 'place-id-endpoints.json.lock'
        before = {
            str(item.relative_to(self.base)): (
                item.lstat().st_mode, item.lstat().st_size,
                item.lstat().st_mtime_ns,
                item.read_bytes() if item.is_file() else None,
            )
            for item in [self.base, *self.base.rglob('*')]
        }
        result = doctor._check_remote_checks(self.scope)
        self.assertEqual((result['code'], result['status']),
                         ('REMOTE_CHECK_SETTING_OK', 'PASS'))
        self.assertFalse(history.exists())
        self.assertFalse(lock.exists())
        after = {
            str(item.relative_to(self.base)): (
                item.lstat().st_mode, item.lstat().st_size,
                item.lstat().st_mtime_ns,
                item.read_bytes() if item.is_file() else None,
            )
            for item in [self.base, *self.base.rglob('*')]
        }
        self.assertEqual(after, before)


if __name__ == '__main__':
    unittest.main()
