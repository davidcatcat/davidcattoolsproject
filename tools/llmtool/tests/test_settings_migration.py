"""Legacy selections, retired converter and refusal boundaries (#4197, #4203)."""

import contextlib
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest import mock

from llmtool import deployment_setting, place_catalogue, remote_route_setting
from llmtool import selfdev_test_backend, settings_migration as migration, task_store


def write_pair(root, files):
    for name, doc in files.items():
        path = root / name
        path.write_text(json.dumps(doc), encoding='utf-8')
        path.chmod(0o600)


ROUTES = ('claude', 'opencode')
_SWITCHES = {'on': True, 'off': False}


def _switch(value):
    if type(value) is not str or value not in _SWITCHES:
        raise ValueError('route fixture switch must be on or off')
    return _SWITCHES[value]


def _route_answer(value):
    """Return the route answer for one well-formed old-form description."""
    data = dict(json.loads(value) if isinstance(value, bytes) else value)
    stated = {}
    if 'remote_commands' in data:
        stated['remote_commands'] = _switch(data.pop('remote_commands'))
    if data.get('route') == 'remote' and 'full_to_mac' in data:
        if _switch(data.pop('full_to_mac')):
            stated['full_to_mac'] = True
    if data == {'route': 'mac'}:
        return {**remote_route_setting._mac(), **stated}
    if data.get('route') == 'remote' and set(data) == {'route', 'host_entry'}:
        entries = [remote_route_setting._checked_entry(data['host_entry'])]
        answer = {'host_entry': entries[0]}
    elif data.get('route') == 'remote' and set(data) == {'route', 'host_entries'}:
        entries = remote_route_setting._checked_entries(data['host_entries'])
        answer = {'host_entry': entries[0], 'host_entries': entries}
    else:
        raise ValueError('route fixture needs a well-formed description')
    return {'ok': True, 'code': remote_route_setting.ROUTE_SETTING_REMOTE,
            'route': 'remote', **answer, **stated}


def _route_spec(entry):
    signin = dict(entry['config_dirs'])
    for key in migration.EXTRA_PATHS:
        if entry.get(key) is not None:
            signin['@legacy-' + key] = entry[key]
    return {'executable': entry['executable'], 'signin': signin, 'confinement': 'place'}


def write_hosts(path, config):
    """Use the familiar receipt IDs as SSH place IDs in runtime fixtures."""
    hosts = config.get('hosts', [dict(config, name='ec2-1')])
    first = config.get('default', 'ec2-1')
    places = []
    for host in hosts:
        entry = dict(host)
        name = entry.pop('name')
        places.append(dict(entry, id=name, kind='ssh', capacity=1,
                           routes={'claude': migration.UNAVAILABLE}))
    order = [first] + [p['id'] for p in places if p['id'] != first]
    places.append(dict(id='local', kind='local', capacity=1,
                       routes={route: migration.UNAVAILABLE for route in ROUTES}))
    write_pair(path.parent, {'places.json': {'places': places},
                             'deployment.json': {'roles': {}, 'tests': {'exact_head': order}}})
    return path


def legacy_route_view(path):
    """Answer a standalone well-formed route description as the old view did."""
    if not path.exists():
        return contextlib.nullcontext()
    answer = _route_answer(path.read_bytes())
    return mock.patch.object(migration, 'developer_view', return_value=answer)


def write_routes(root, **routes):
    """Write the pair for well-formed route descriptions with the old field mapping.

    A route not named stays on the local place. A malformed description is a
    fixture error; a case that needs an old file beside the pair writes it.
    """
    places = [{'id': 'local', 'kind': 'local', 'capacity': 1,
               'routes': {route: migration.UNAVAILABLE for route in ROUTES}}]
    runs = {}
    roles = {}
    for route in ROUTES:
        selection = _route_answer(routes.get(route, {'route': 'mac'}))
        if route in routes:
            (root / (route + '-route.json')).unlink(missing_ok=True)
        assignment = roles[route + '-developer'] = {'places': []}
        if selection['route'] == 'mac':
            assignment['places'].append('local')
            continue
        for entry in selection.get('host_entries', [selection['host_entry']]):
            connection = {k: entry[k] for k in ('host', 'user', 'repo_path')}
            connection.update(ssh_config=entry.get('ssh_config', False),
                              capacity=entry.get('places', 1))
            key = tuple(connection.values())
            if key not in runs:
                runs[key] = dict(connection, id=f'run-{len(runs) + 1}', kind='ssh',
                                 python='/usr/bin/python3', routes={})
                places.append(runs[key])
            place = runs[key]
            place['routes'][route] = _route_spec(entry)
            assignment['places'].append(place['id'])
            if selection.get('remote_commands') is True:
                assignment.setdefault('commands', {})[place['id']] = 'on'
        if selection.get('full_to_mac'):
            assignment['overflow'] = 'local'
    tests = {'in_run': [place['id'] for place in runs.values()]}
    write_pair(root, {'places.json': {'places': places},
                      'deployment.json': {'roles': roles, 'tests': tests}})


def developer(host):
    return dict(host=host, user='runner', repo_path='/srv/repo', places=2,
                executable='/bin/cli', config_dirs={'alpha': '/srv/alpha'})


def _test_host(host):
    return dict(host=host, user='runner', repo_path='/srv/tests', python='/bin/python3')


class MigrationTests(unittest.TestCase):
    def setUp(self):
        home = tempfile.TemporaryDirectory()
        self.addCleanup(home.cleanup)
        environment = mock.patch.dict(os.environ, HOME=home.name)
        environment.start()
        self.addCleanup(environment.stop)
        os.environ.pop('XDG_CONFIG_HOME', None)
        os.environ.pop('XDG_STATE_HOME', None)
        self.root = Path(home.name) / '.config' / 'llmtool'
        self.root.mkdir(parents=True)

    def put(self, name, data):
        path = self.root / name
        path.write_text(json.dumps(data), encoding='utf-8')
        path.chmod(0o600)

    def test_unconfigured_defaults_and_unpaired_retirement(self):
        from llmtool import developer_place_selection, doctor
        path = self.root / 'deployment.json'
        self.assertEqual(remote_route_setting.read_route_setting(path)['route'], 'mac')
        self.assertIsNone(migration.read_new_settings(self.root, optional=True))
        self.assertEqual(selfdev_test_backend.read_backend(), 'ec2')
        with self.assertRaisesRegex(task_store.LLMToolError, 'missing or invalid'):
            task_store.read_remote_test_hosts()
        code = 'SETTINGS_FILES_RETIRED'
        for name in migration.RETIRED:
            with self.subTest(name=name):
                old = self.root / name
                old.mkdir()
                with self.assertRaises(migration.SettingsFilesRetired):
                    migration.read_new_settings(self.root)
                with self.assertRaises(migration.SettingsFilesRetired):
                    task_store.read_remote_test_hosts()
                answer = remote_route_setting.read_route_setting(path)
                self.assertEqual(answer['code'], code)
                for text in ('places.json', 'deployment.json', 'no longer read',
                             'docs/guides/settings-pair-move-procedure.md'):
                    self.assertIn(text, answer['message'])
                self.assertNotIn('converter', answer['message'].lower())
                self.assertNotIn('settings_migration', answer['message'])
                for route in ('claude', 'opencode', 'gw-agent'):
                    choice = developer_place_selection.select(
                        route, path, commands_only=route == 'gw-agent')
                    self.assertEqual(choice.error, code)
                transport = mock.Mock()
                for line in (doctor.remote_claude_line, doctor.remote_opencode_line):
                    self.assertIn(code, line(path, transport=transport))
                transport.assert_not_called()
                old.rmdir()

    def test_converter_modes_and_attributes_are_retired(self):
        for name in ('convert', 'read_settings', '_write', '_reverse', '_encode',
                     '_legacy', '_preview_hosts', '_agree'):
            self.assertFalse(hasattr(migration, name))
        self.put('remote-test.json', _test_host('one.example'))
        self.put('selfdev-test-backend.json', {'backend': 'ec2'})
        self.put('claude-route.json', dict(route='remote', remote_commands='on',
                                           host_entry=developer('one.example'), full_to_mac='on'))
        before = {p: p.read_bytes() for p in self.root.iterdir()}
        for argv in (['--dry-run'], ['--write'], ['--to-legacy'], ['--overwrite'],
                     ['--check', '--overwrite'], []):
            with self.subTest(argv=argv):
                err = io.StringIO()
                with contextlib.redirect_stderr(err):
                    with self.assertRaises(SystemExit) as ctx:
                        migration.main(argv)
                self.assertNotEqual(ctx.exception.code, 0)
                self.assertEqual(before, {p: p.read_bytes() for p in self.root.iterdir()})

    def test_paired_settings_refuse_every_old_file_for_every_reader(self):
        from llmtool import developer_place_selection, doctor, test_place_selection
        write_routes(self.root, claude={'route': 'mac'}, opencode={'route': 'mac'})
        path = self.root / 'deployment.json'
        code = 'SETTINGS_FILES_RETIRED'
        for name in migration.OLD:
            with self.subTest(name=name):
                old = self.root / name
                old.write_text('{not-json', encoding='utf-8')
                with self.assertRaises(migration.SettingsFilesRetired):
                    migration.read_new_settings(self.root)
                with self.assertRaises(migration.SettingsFilesRetired):
                    test_place_selection.read(path)
                for route in ('claude', 'opencode', 'gw-agent'):
                    choice = developer_place_selection.select(
                        route, path, commands_only=route == 'gw-agent')
                    self.assertEqual(choice.error, code)
                transport = mock.Mock()
                for line in (doctor.remote_claude_line, doctor.remote_opencode_line):
                    self.assertIn(code, line(path, transport=transport))
                transport.assert_not_called()
                out, err = io.StringIO(), io.StringIO()
                with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                    status = migration.main(['--check'])
                self.assertEqual((status, out.getvalue(), err.getvalue()),
                                 (1, '', code + '\n'))
                old.unlink()

    def test_old_file_is_not_opened_and_new_files_are_not_validated(self):
        (self.root / 'places.json').write_text('{not-json', encoding='utf-8')
        old = self.root / 'claude-route.json'
        old.write_bytes(b'{not-json')
        old.chmod(0o000)
        self.addCleanup(lambda: old.chmod(0o600) if old.exists() else None)
        with mock.patch('os.open', wraps=os.open) as mock_open, \
                mock.patch.object(remote_route_setting, 'read_legacy_route_setting', create=True,
                                  side_effect=AssertionError('old route reader called')), \
                mock.patch.object(selfdev_test_backend, 'read_legacy_setting',
                                  side_effect=AssertionError('old backend reader called')), \
                mock.patch.object(task_store, 'read_legacy_remote_test_hosts',
                                  side_effect=AssertionError('old test host reader called')):
            with self.assertRaises(migration.SettingsFilesRetired):
                migration.read_new_settings(self.root)
        self.assertFalse(any(call.args[0] in (old, str(old))
                             for call in mock_open.call_args_list))

    def test_test_place_alias_conflict_still_uses_settings_legacy_conflict(self):
        entry = dict(_test_host('one.example'), kind='ssh', capacity=1,
                     routes={'claude': migration.UNAVAILABLE})
        write_pair(self.root, {
            'places.json': {'places': [dict(entry, id='test-1'), dict(entry, id='ec2-1')]},
            'deployment.json': {'roles': {}},
        })
        with self.assertRaisesRegex(migration.MigrationError, '^SETTINGS_LEGACY_CONFLICT$'):
            migration.read_new_settings(self.root)
