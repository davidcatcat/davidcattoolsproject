"""#4195: read and check the user-level place catalogue.

No SSH, network or sign-in access: the reader reads one local file and writes
only the id/endpoint history beside it. Every path these tests create lives in
a temporary directory.
"""

from __future__ import annotations

import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

from llmtool import place_catalogue as pc


def _route(**overrides):
    entry = {
        'executable': '/usr/local/bin/claude',
        'signin': '/srv/claude/acct-alpha',
        'confinement': 'place',
    }
    entry.update(overrides)
    return entry


def _gateway_route(**overrides):
    entry = {
        'executable': '/usr/local/bin/gateway',
        'signin_env': 'GATEWAY_SIGNIN',
        'package_path': '/opt/gateway',
        'profile': 'default',
        'confinement': 'route',
    }
    entry.update(overrides)
    return entry


def _local_place(**overrides):
    place = {
        'id': 'local-1',
        'kind': 'local',
        'capacity': 1,
        'routes': {
            'codex': {
                'executable': '/usr/local/bin/codex',
                'signin': '/srv/codex',
                'confinement': 'route',
            },
        },
    }
    place.update(overrides)
    return place


def _ssh_place(**overrides):
    place = {
        'id': 'run-1',
        'kind': 'ssh',
        'host': 'build-host.example',
        'user': 'runner',
        'ssh_config': False,
        'connect_timeout': 10,
        'keepalive_interval': 15,
        'repo_path': '/srv/repo',
        'python': '/usr/bin/python3',
        'capacity': 2,
        'routes': {
            'claude': _route(),
            'opencode': {
                'executable': '/usr/local/bin/opencode',
                'signin': {'acct-alpha': '/srv/opencode/alpha'},
                'confinement': 'place',
            },
            'gw-agent': _gateway_route(),
        },
    }
    place.update(overrides)
    return place


def _ci_place(**overrides):
    place = {
        'id': 'ci-1',
        'kind': 'ci',
        'workflow': '.github/workflows/tests.yml',
    }
    place.update(overrides)
    return place


class _TempDirCase(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.root = Path(self._tmp.name)
        self.path = self.root / 'places.json'

    def write_json(self, value):
        self.path.write_text(json.dumps(value), encoding='utf-8')
        os.chmod(self.path, 0o600)
        return self.path

    def assertRefused(self, result, code):
        self.assertEqual(result, {'ok': False, 'code': code, 'places': {}})
        self.assertIn(code, pc.REFUSAL_CODES)


class ReadTest(_TempDirCase):
    def test_one_place_of_each_kind_is_read_and_looked_up_by_id(self):
        result = pc.read_place_catalogue(self.write_json({
            'places': [_local_place(), _ssh_place(), _ci_place()],
        }))
        self.assertTrue(result['ok'])
        self.assertEqual(result['code'], pc.PLACE_CATALOGUE_OK)
        self.assertEqual(set(result['places']), {'local-1', 'run-1', 'ci-1'})

        self.assertEqual(result['places']['local-1']['kind'], 'local')
        ssh = result['places']['run-1']
        self.assertEqual(ssh['kind'], 'ssh')
        self.assertEqual(ssh['host'], 'build-host.example')
        self.assertEqual(ssh['user'], 'runner')
        self.assertEqual(ssh['repo_path'], '/srv/repo')
        self.assertEqual(ssh['python'], '/usr/bin/python3')
        self.assertEqual(ssh['capacity'], 2)
        self.assertEqual(ssh['routes']['claude']['executable'],
                         '/usr/local/bin/claude')
        self.assertEqual(ssh['routes']['claude']['signin'],
                         '/srv/claude/acct-alpha')
        self.assertEqual(ssh['routes']['opencode']['signin'],
                         {'acct-alpha': '/srv/opencode/alpha'})
        self.assertEqual(ssh['routes']['gw-agent']['signin_env'],
                         'GATEWAY_SIGNIN')
        self.assertEqual(result['places']['ci-1']['workflow'],
                         '.github/workflows/tests.yml')

    def test_absent_catalogue_is_its_own_answer(self):
        result = pc.read_place_catalogue(self.path)
        self.assertEqual(result, {
            'ok': True,
            'code': pc.PLACE_CATALOGUE_ABSENT,
            'places': {},
        })
        self.assertNotIn(pc.PLACE_CATALOGUE_ABSENT, pc.REFUSAL_CODES)
        self.assertFalse(pc.history_path_for(self.path).exists())


class FileCheckTest(_TempDirCase):
    def test_wrong_owner_or_permissions_is_refused(self):
        self.write_json({'places': [_local_place()]})
        owner = os.lstat(self.path).st_uid
        with mock.patch.object(pc.os, 'getuid', return_value=owner + 1):
            result = pc.read_place_catalogue(self.path)
        self.assertRefused(result, pc.PLACE_CATALOGUE_NOT_OWNED)

        os.chmod(self.path, 0o644)
        result = pc.read_place_catalogue(self.path)
        self.assertRefused(result, pc.PLACE_CATALOGUE_MODE_INVALID)


class MalformedCatalogueTest(_TempDirCase):
    def test_file_that_is_not_the_expected_shape_is_refused(self):
        for value in ([], {}, {'places': 'local-1'},
                      {'places': [_local_place()], 'extra': 1}):
            with self.subTest(value=type(value).__name__):
                result = pc.read_place_catalogue(self.write_json(value))
                self.assertRefused(result, pc.PLACE_CATALOGUE_SHAPE_INVALID)

    def test_wrong_id_form_and_unknown_kind_are_refused(self):
        bad_id = _ssh_place(id='Run_1')
        result = pc.read_place_catalogue(self.write_json({'places': [bad_id]}))
        self.assertRefused(result, pc.PLACE_CATALOGUE_ID_INVALID)

        bad_kind = _ssh_place()
        bad_kind['kind'] = 'company'
        result = pc.read_place_catalogue(self.write_json({'places': [bad_kind]}))
        self.assertRefused(result, pc.PLACE_CATALOGUE_KIND_INVALID)

    def test_duplicate_id_is_refused(self):
        result = pc.read_place_catalogue(self.write_json({
            'places': [_local_place(), _local_place()],
        }))
        self.assertRefused(result, pc.PLACE_CATALOGUE_DUPLICATE_ID)

    def test_root_user_is_refused(self):
        result = pc.read_place_catalogue(self.write_json({
            'places': [_ssh_place(user='root')],
        }))
        self.assertRefused(result, pc.PLACE_CATALOGUE_PLACE_INVALID)

    def test_entry_missing_a_value_its_kind_needs_is_refused(self):
        missing_python = _ssh_place()
        del missing_python['python']
        missing_workflow = _ci_place()
        del missing_workflow['workflow']
        missing_capacity = _local_place()
        del missing_capacity['capacity']
        for place in (missing_python, missing_workflow, missing_capacity):
            with self.subTest(kind=place['kind']):
                result = pc.read_place_catalogue(
                    self.write_json({'places': [place]}))
                self.assertRefused(result, pc.PLACE_CATALOGUE_PLACE_INVALID)


class RouteTest(_TempDirCase):
    def test_route_entry_carries_executable_and_signin_reference(self):
        result = pc.read_place_catalogue(self.write_json({
            'places': [_ssh_place()],
        }))
        self.assertEqual(result['code'], pc.PLACE_CATALOGUE_OK)
        routes = result['places']['run-1']['routes']
        self.assertEqual(routes['claude']['executable'], '/usr/local/bin/claude')
        self.assertEqual(routes['claude']['signin'], '/srv/claude/acct-alpha')
        self.assertNotIn('signin_env', routes['claude'])
        self.assertEqual(routes['gw-agent']['signin_env'], 'GATEWAY_SIGNIN')
        self.assertNotIn('signin', routes['gw-agent'])

    def test_gateway_route_must_name_an_environment_variable(self):
        bad = _ssh_place()
        bad['routes'] = {
            'gw-agent': {
                'executable': '/usr/local/bin/gateway',
                'signin': '/srv/gateway',
                'package_path': '/opt/gateway',
                'profile': 'default',
            },
        }
        result = pc.read_place_catalogue(self.write_json({'places': [bad]}))
        self.assertRefused(result, pc.PLACE_CATALOGUE_ROUTE_INVALID)

    def test_route_without_confinement_cannot_confine_commands(self):
        unconfined = _ssh_place()
        del unconfined['routes']['claude']['confinement']
        result = pc.read_place_catalogue(self.write_json({
            'places': [unconfined],
        }))
        route = result['places']['run-1']['routes']['claude']
        self.assertFalse(route['can_confine_commands'])
        self.assertIsNone(route['confinement'])

        confined = _ssh_place()
        confined['routes']['claude']['confinement'] = 'place'
        result = pc.read_place_catalogue(self.write_json({
            'places': [confined],
        }))
        route = result['places']['run-1']['routes']['claude']
        self.assertTrue(route['can_confine_commands'])
        self.assertEqual(route['confinement'], 'place')

        unknown = _ssh_place()
        unknown['routes']['claude']['confinement'] = 'neither'
        result = pc.read_place_catalogue(self.write_json({
            'places': [unknown],
        }))
        self.assertRefused(result, pc.PLACE_CATALOGUE_ROUTE_INVALID)


class EndpointBindingTest(_TempDirCase):
    def test_id_bound_to_an_endpoint_stays_bound(self):
        first = _ssh_place()
        result = pc.read_place_catalogue(self.write_json({'places': [first]}))
        self.assertEqual(result['code'], pc.PLACE_CATALOGUE_OK)

        moved = _ssh_place(host='other-host.example')
        result = pc.read_place_catalogue(self.write_json({'places': [moved]}))
        self.assertRefused(result, pc.PLACE_CATALOGUE_ENDPOINT_CHANGED)

        result = pc.read_place_catalogue(self.write_json({'places': [first]}))
        self.assertEqual(result['code'], pc.PLACE_CATALOGUE_OK)


class ReaderIsolationTest(unittest.TestCase):
    def test_only_deployment_and_offline_migration_use_readers_no_run_path(self):
        package = Path(__file__).resolve().parents[1] / 'llmtool'
        markers = ('import place_catalogue', 'from . import place_catalogue',
                   'from .place_catalogue', 'from llmtool import place_catalogue')
        users = []
        deployment_users = []
        migration_users = []
        for path in package.rglob('*.py'):
            text = path.read_text(encoding='utf-8')
            if path != package / 'place_catalogue.py' and any(
                    marker in text for marker in markers):
                users.append(path.relative_to(package).as_posix())
            if path != package / 'deployment_setting.py' and 'deployment_setting' in text:
                deployment_users.append(path.relative_to(package).as_posix())
            if path != package / 'settings_migration.py' and 'settings_migration' in text:
                migration_users.append(path.relative_to(package).as_posix())
        self.assertEqual(sorted(users), ['deployment_setting.py', 'settings_migration.py'])
        self.assertEqual(deployment_users, ['settings_migration.py'])
        self.assertEqual(migration_users, [])


if __name__ == '__main__':
    unittest.main()
