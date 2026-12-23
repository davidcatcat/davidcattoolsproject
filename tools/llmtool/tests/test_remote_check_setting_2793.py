"""#2793: read the user's per-project remote-check setting.

Every path lives in a temporary home. No network, SSH or real user file is
touched; the catalogue may record place ids as it does for other readers.
"""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from llmtool import place_catalogue as pc
from llmtool import remote_check_setting as rcs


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


class RemoteCheckSettingTest(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.config = self.root / '.config' / 'llmtool'
        self.config.mkdir(parents=True)
        self.places = self.config / 'places.json'
        self.setting = self.config / 'remote-checks.json'
        environ = mock.patch.dict(os.environ, {
            'HOME': str(self.root),
            'XDG_CONFIG_HOME': str(self.root / '.config'),
            'XDG_STATE_HOME': str(self.root / '.local' / 'state'),
        })
        environ.start()
        self.addCleanup(environ.stop)

    def write_json(self, path, value):
        path.write_text(json.dumps(value), encoding='utf-8')
        os.chmod(path, 0o600)
        return path

    def write_catalogue(self, places=None):
        return self.write_json(self.places, {
            'places': [_ssh_place()] if places is None else places,
        })

    def write_setting(self, value):
        return self.write_json(self.setting, value)

    def assertRefused(self, result, code):
        self.assertEqual(result, {
            'ok': False, 'code': code, 'place': None, 'repo_path': None,
        })
        self.assertIn(code, rcs.REFUSAL_CODES)

    def test_not_set_for_missing_file_or_project_not_in_file(self):
        result = rcs.read_remote_check_setting('example-project')
        self.assertEqual(result, {
            'ok': True, 'code': rcs.REMOTE_CHECK_SETTING_NOT_SET,
            'place': None, 'repo_path': None,
        })
        self.assertNotIn(rcs.REMOTE_CHECK_SETTING_NOT_SET, rcs.REFUSAL_CODES)

        self.write_catalogue()
        self.write_setting({
            'other-project': {'place_id': 'build-one', 'repo_path': '/srv/alpha'},
        })
        self.assertEqual(rcs.read_remote_check_setting('example-project'), {
            'ok': True, 'code': rcs.REMOTE_CHECK_SETTING_NOT_SET,
            'place': None, 'repo_path': None,
        })
        self.write_setting({})
        self.assertEqual(
            rcs.read_remote_check_setting('example-project')['code'],
            rcs.REMOTE_CHECK_SETTING_NOT_SET)

    def test_found_returns_place_identity_and_entry_repository_path(self):
        self.write_catalogue()
        self.write_setting({
            'example-project': {
                'place_id': 'build-one',
                'repo_path': '/srv/example-project',
            },
        })
        result = rcs.read_remote_check_setting('example-project')
        self.assertEqual(result, {
            'ok': True,
            'code': rcs.REMOTE_CHECK_SETTING_FOUND,
            'place': {
                'id': 'build-one',
                'user': 'runner',
                'host': 'build-host.example',
            },
            'repo_path': '/srv/example-project',
        })
        self.assertNotEqual(result['repo_path'], '/srv/other-repository')

    def test_two_projects_on_one_host_have_their_own_paths(self):
        self.write_catalogue()
        self.write_setting({
            'alpha-project': {
                'place_id': 'build-one',
                'repo_path': '/srv/alpha-repository',
            },
            'beta-project': {
                'place_id': 'build-one',
                'repo_path': '/srv/beta-repository',
            },
        })
        alpha = rcs.read_remote_check_setting('alpha-project')
        beta = rcs.read_remote_check_setting('beta-project')
        self.assertEqual(alpha['code'], rcs.REMOTE_CHECK_SETTING_FOUND)
        self.assertEqual(beta['code'], rcs.REMOTE_CHECK_SETTING_FOUND)
        self.assertEqual(alpha['place'], beta['place'])
        self.assertEqual(alpha['repo_path'], '/srv/alpha-repository')
        self.assertEqual(beta['repo_path'], '/srv/beta-repository')

    def test_changed_file_is_read_fresh_on_the_next_call(self):
        self.write_catalogue(places=[
            _ssh_place(),
            _ssh_place(id='build-two', host='other-host.example'),
        ])
        self.write_setting({
            'example-project': {
                'place_id': 'build-one',
                'repo_path': '/srv/first-repository',
            },
        })
        first = rcs.read_remote_check_setting('example-project')
        self.assertEqual(first['place']['id'], 'build-one')
        self.assertEqual(first['repo_path'], '/srv/first-repository')

        self.write_setting({
            'example-project': {
                'place_id': 'build-two',
                'repo_path': '/srv/second-repository',
            },
        })
        second = rcs.read_remote_check_setting('example-project')
        self.assertEqual(second['place'], {
            'id': 'build-two', 'user': 'runner', 'host': 'other-host.example',
        })
        self.assertEqual(second['repo_path'], '/srv/second-repository')

    def test_default_path_uses_temporary_home(self):
        self.write_catalogue()
        self.write_setting({
            'example-project': {
                'place_id': 'build-one',
                'repo_path': '/srv/example-project',
            },
        })
        self.assertEqual(rcs.default_path(), self.setting)
        self.assertEqual(
            rcs.read_remote_check_setting('example-project')['code'],
            rcs.REMOTE_CHECK_SETTING_FOUND)

    def test_file_care_refusals(self):
        self.write_catalogue()
        valid = {'example-project': {
            'place_id': 'build-one', 'repo_path': '/srv/example-project',
        }}
        self.write_setting(valid)
        os.chmod(self.setting, 0o644)
        self.assertRefused(rcs.read_remote_check_setting('example-project'),
                           rcs.REMOTE_CHECK_SETTING_MODE_INVALID)

        os.chmod(self.setting, 0o600)
        owner = os.lstat(self.setting).st_uid
        with mock.patch.object(rcs.os, 'getuid', return_value=owner + 1):
            self.assertRefused(rcs.read_remote_check_setting('example-project'),
                               rcs.REMOTE_CHECK_SETTING_NOT_OWNED)

        self.setting.unlink()
        target = self.config / 'target.json'
        self.write_json(target, valid)
        self.setting.symlink_to(target)
        self.assertRefused(rcs.read_remote_check_setting('example-project'),
                           rcs.REMOTE_CHECK_SETTING_NOT_REGULAR)

        self.setting.unlink()
        self.setting.write_bytes(b'{}' + b' ' * rcs.MAX_SETTING_BYTES)
        os.chmod(self.setting, 0o600)
        self.assertRefused(rcs.read_remote_check_setting('example-project'),
                           rcs.REMOTE_CHECK_SETTING_TOO_LARGE)

    def test_json_and_shape_refusals(self):
        self.write_catalogue()
        self.setting.write_text('{"example-project":', encoding='utf-8')
        os.chmod(self.setting, 0o600)
        self.assertRefused(rcs.read_remote_check_setting('example-project'),
                           rcs.REMOTE_CHECK_SETTING_JSON_INVALID)

        self.setting.write_text(
            '{"example-project": {"place_id": "build-one", "repo_path": "/srv/a"},'
            ' "example-project": {"place_id": "build-one", "repo_path": "/srv/b"}}',
            encoding='utf-8')
        os.chmod(self.setting, 0o600)
        self.assertRefused(rcs.read_remote_check_setting('example-project'),
                           rcs.REMOTE_CHECK_SETTING_KEY_REPEATED)

        for value in (
            [],
            {'example-project': []},
            {'example-project': {
                'place_id': 'build-one', 'repo_path': '/srv/a', 'extra': 1}},
            {'example-project': {'place_id': 1, 'repo_path': '/srv/a'}},
        ):
            with self.subTest(value=value):
                self.write_setting(value)
                self.assertRefused(rcs.read_remote_check_setting('example-project'),
                                   rcs.REMOTE_CHECK_SETTING_SHAPE_INVALID)

    def test_path_and_project_key_refusals(self):
        self.write_catalogue()
        for bad_path in ('relative/path', '/srv/../other'):
            with self.subTest(path=bad_path):
                self.write_setting({
                    'example-project': {'place_id': 'build-one', 'repo_path': bad_path},
                })
                self.assertRefused(rcs.read_remote_check_setting('example-project'),
                                   rcs.REMOTE_CHECK_SETTING_REPO_PATH_INVALID)
        self.assertRefused(rcs.read_remote_check_setting('Bad_Project'),
                           rcs.REMOTE_CHECK_SETTING_PROJECT_KEY_INVALID)
        self.setting.unlink()
        self.assertRefused(rcs.read_remote_check_setting('Bad_Project'),
                           rcs.REMOTE_CHECK_SETTING_PROJECT_KEY_INVALID)
        self.write_setting({
            'example-project': {
                'place_id': 'build-one', 'repo_path': '/srv/example-project',
            },
            'Bad_Project': {'place_id': 'build-one', 'repo_path': '/srv/other'},
        })
        self.assertRefused(rcs.read_remote_check_setting('example-project'),
                           rcs.REMOTE_CHECK_SETTING_PROJECT_KEY_INVALID)

    def test_catalogue_and_place_refusals(self):
        valid = {'example-project': {
            'place_id': 'build-one', 'repo_path': '/srv/example-project',
        }}
        self.write_setting(valid)
        self.assertRefused(rcs.read_remote_check_setting('example-project'),
                           rcs.REMOTE_CHECK_SETTING_CATALOGUE_MISSING)

        self.write_catalogue()
        os.chmod(self.places, 0o644)
        self.assertRefused(rcs.read_remote_check_setting('example-project'),
                           rcs.REMOTE_CHECK_SETTING_CATALOGUE_REFUSED)
        os.chmod(self.places, 0o600)

        self.write_setting({
            'example-project': {'place_id': 'absent-one', 'repo_path': '/srv/a'},
        })
        self.assertRefused(rcs.read_remote_check_setting('example-project'),
                           rcs.REMOTE_CHECK_SETTING_PLACE_UNKNOWN)

        self.write_catalogue(places=[_ci_place()])
        self.write_setting({
            'example-project': {'place_id': 'ci-one', 'repo_path': '/srv/a'},
        })
        self.assertRefused(rcs.read_remote_check_setting('example-project'),
                           rcs.REMOTE_CHECK_SETTING_PLACE_KIND_INVALID)

    def test_mistake_in_another_entry_refuses_the_whole_file(self):
        self.write_catalogue()
        self.write_setting({
            'example-project': {
                'place_id': 'build-one', 'repo_path': '/srv/example-project',
            },
            'other-project': {
                'place_id': 'build-one', 'repo_path': '/srv/../wrong',
            },
        })
        result = rcs.read_remote_check_setting('example-project')
        self.assertRefused(result, rcs.REMOTE_CHECK_SETTING_REPO_PATH_INVALID)
        serialized = json.dumps(result)
        for hidden in ('example-project', 'other-project', 'build-one',
                       'build-host.example', 'runner', '/srv/example-project',
                       '/srv/../wrong'):
            self.assertNotIn(hidden, serialized)


if __name__ == '__main__':
    unittest.main()
