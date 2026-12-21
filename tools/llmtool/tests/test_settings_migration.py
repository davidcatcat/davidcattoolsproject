"""Legacy selections, converter and refusal boundaries (#4197)."""

import contextlib
import io
import json
import os
from pathlib import Path
import stat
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
                       routes={route: migration.UNAVAILABLE for route in migration.ROUTES}))
    write_pair(path.parent, {'places.json': {'places': places},
                             'deployment.json': {'roles': {}, 'tests': {'exact_head': order}}})
    return path


def legacy_route_view(path):
    """Use the converter only for callers supplying a standalone route fixture."""
    if not path.exists():
        return contextlib.nullcontext()
    answer = remote_route_setting.read_legacy_route_setting(
        path, several_hosts=True, full_to_mac=True, remote_commands=True)
    return mock.patch.object(migration, 'developer_view', return_value=answer)


def write_routes(root, **routes):
    """Build paired fixtures with the converter's field mapping.

    Malformed inputs exercise the installed pair's legacy validation, which
    preserves the original validation code before either route can run.
    """
    selections = {route: remote_route_setting._mac() for route in migration.ROUTES}
    for route, value in routes.items():
        path = root / (route + '-route.json')
        raw = value if isinstance(value, bytes) else json.dumps(value).encode()
        try:
            selections[route] = remote_route_setting._selection(
                remote_route_setting._parse(raw), True, True, True)
        except remote_route_setting._Refused:
            path.write_bytes(raw)
            path.chmod(0o600)
        else:
            path.unlink(missing_ok=True)
    view = migration._build(selections, None, {}, {'backend': 'ec2'}, {})
    write_pair(root, view.files)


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

    def check_readers(self):
        view = migration._legacy(self.root, preview=False)
        migration.convert(write=True)
        self.assertEqual(place_catalogue.read_place_catalogue()['places'], view.places)
        self.assertEqual(deployment_setting.read_deployment_setting()['setting'], view.setting)
        self.assertEqual(migration.read_settings().setting, view.setting)
        return view

    def route(self, route):
        return remote_route_setting.read_legacy_route_setting(
            self.root / (route + '-route.json'), several_hosts=True,
            full_to_mac=True, remote_commands=True)

    def pool(self):
        self.put('remote-test.json', {
            'default': 'ec2-4',
            'hosts': [dict(_test_host('first.example'), name='ec2-1'),
                      dict(_test_host('second.example'), name='ec2-4', connect_timeout=20)]})

    def test_unconfigured_defaults_and_unpaired_retirement(self):
        from llmtool import developer_place_selection, doctor
        path = self.root / 'deployment.json'
        self.assertEqual(remote_route_setting.read_route_setting(path)['route'], 'mac')
        self.assertEqual(migration.read_settings().setting.tests.exact_head, ())
        self.assertEqual(selfdev_test_backend.read_backend(), 'ec2')
        with self.assertRaisesRegex(task_store.LLMToolError, 'missing or invalid'):
            task_store.read_remote_test_hosts()
        code = 'SETTINGS_FILES_RETIRED'
        for name in migration.RETIRED:
            with self.subTest(name=name):
                old = self.root / name
                old.mkdir()
                with self.assertRaises(migration.SettingsFilesRetired):
                    migration.read_settings()
                with self.assertRaises(migration.SettingsFilesRetired):
                    task_store.read_remote_test_hosts()
                answer = remote_route_setting.read_route_setting(path)
                self.assertEqual(answer['code'], code)
                for text in ('places.json', 'deployment.json', "llmtool's settings converter"):
                    self.assertIn(text, answer['message'])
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

    def test_default_and_explicit_mac_never_gain_remote_commands(self):
        self.put('opencode-route.json', {'route': 'mac', 'remote_commands': 'on'})
        view = self.check_readers()
        for route in ('claude', 'opencode'):
            self.assertEqual(self.route(route)['route'], 'mac')
            self.assertEqual(view.setting.assignment(route + '-developer'),
                             deployment_setting.Assignment(('local',), None, frozenset()))
        self.assertEqual(view.setting.tests.exact_head, ())

    def test_one_host_default_commands_and_single_test_alias(self):
        self.put('claude-route.json', {'route': 'remote', 'host_entry': developer('one.example')})
        self.put('remote-test.json', _test_host('unit.example'))
        view = self.check_readers()
        role = view.setting.assignment('claude-developer')
        self.assertEqual(role, deployment_setting.Assignment(('run-1',), None, frozenset()))
        self.assertEqual(view.places['run-1']['host'], self.route('claude')['host_entry']['host'])
        self.assertEqual(view.setting.tests.exact_head, ('test-1',))
        self.assertEqual(set(view.places), {'local', 'run-1', 'test-1'})
        name, hosts = task_store.read_remote_test_hosts()
        self.assertEqual(view.resolve(name)['id'], 'test-1')
        self.assertEqual(view.resolve(name)['host'], hosts[name]['host'])

    def test_shared_hosts_order_overflow_and_independent_commands(self):
        entries = [developer('north.example'), developer('south.example')]
        self.put('claude-route.json', dict(route='remote', host_entries=entries,
                                           full_to_mac='on', remote_commands='off'))
        self.put('opencode-route.json', dict(route='remote', host_entries=entries[::-1],
                                             remote_commands='on'))
        self.pool()
        view = self.check_readers()
        for route in ('claude', 'opencode'):
            old = self.route(route)
            role = view.setting.assignment(route + '-developer')
            self.assertEqual([view.places[p]['host'] for p in role.places],
                             [entry['host'] for entry in old['host_entries']])
            self.assertEqual(role.overflow, 'local' if old.get('full_to_mac') else None)
            self.assertEqual(role.commands, set(role.places) if old['remote_commands'] else set())
        self.assertEqual(view.setting.tests.in_run, ('run-1', 'run-2'))
        default, hosts = task_store.read_remote_test_hosts()
        self.assertEqual(view.setting.tests.exact_head, ('test-4', 'test-1'))
        self.assertEqual(view.resolve(default)['id'], 'test-4')
        for name, entry in hosts.items():
            self.assertEqual({k: view.resolve(name)[k] for k in entry}, entry)

    def test_hosted(self):
        self.put('selfdev-test-backend.json', {'backend': 'github-hosted'})
        self.assertTrue(selfdev_test_backend.is_hosted_backend(
            selfdev_test_backend.read_legacy_setting(self.root / migration.BACKEND)['backend']))
        view = self.check_readers()
        place, = view.setting.tests.exact_head
        self.assertEqual(view.places[place]['kind'], 'ci')
        self.assertFalse(view.setting.tests.local_risk_acknowledged)

    def test_local_requires_checked_acknowledgement(self):
        self.put('selfdev-test-backend.json', {'backend': 'local'})
        with self.assertRaises(selfdev_test_backend.SelfdevTestBackendError):
            migration.read_settings()
        self.put('selfdev-test-backend.json', {'backend': 'local', 'local_risk_acknowledged': True})
        view = self.check_readers()
        self.assertEqual(view.setting.tests.exact_head, ('local',))
        self.assertEqual(view.setting.tests.local_risk_acknowledged,
                         selfdev_test_backend.read_legacy_setting(
                             self.root / migration.BACKEND)['local_risk_acknowledged'])

    def test_preview_write_and_restore_from_new_files_alone(self):
        self.pool()
        self.put('selfdev-test-backend.json', {'backend': 'ec2'})
        self.put('claude-route.json', dict(route='remote', remote_commands='on',
                                           host_entry=developer('one.example'), full_to_mac='on'))
        entry = dict(developer('two.example'), opencode_data_dir='/srv/opencode',
                     base='/srv/work', ssh_config=True)
        self.put('opencode-route.json', dict(route='remote', remote_commands='off', host_entry=entry))
        before = {p: p.read_bytes() for p in self.root.iterdir()}
        output = io.StringIO()
        with contextlib.redirect_stdout(output):
            self.assertEqual(migration.main(['--dry-run']), 0)
        self.assertEqual(before, {p: p.read_bytes() for p in self.root.iterdir()})
        self.assertEqual(migration.main(['--write']), 0)
        for name in ('places.json', 'deployment.json'):
            path = self.root / name
            self.assertEqual(json.loads(path.read_bytes()), json.loads(output.getvalue())[name])
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)
        with self.assertRaisesRegex(migration.MigrationError, 'SETTINGS_FILE_EXISTS'):
            migration.convert(write=True)
        self.assertEqual(migration.main(['--write', '--overwrite']), 0)
        with self.assertRaisesRegex(migration.MigrationError, 'SETTINGS_FILE_EXISTS'):
            migration.convert(to_legacy=True)
        old = self.route('claude'), self.route('opencode'), task_store.read_legacy_remote_test_hosts()
        for path in before:
            path.unlink()
        self.assertEqual(migration.read_settings().resolve('ec2-4')['id'], 'test-4')
        self.assertEqual(migration.main(['--to-legacy']), 0)
        self.assertEqual(old, (self.route('claude'), self.route('opencode'),
                               task_store.read_legacy_remote_test_hosts()))
        self.assertEqual(selfdev_test_backend.read_backend(), 'ec2')
        for path in before:
            self.assertEqual(stat.S_IMODE(path.stat().st_mode), 0o600)

    def test_agreement_and_conflict(self):
        doc = dict(route='remote', host_entry=developer('one.example'), remote_commands='on')
        self.put('claude-route.json', doc)
        self.check_readers()
        for changed in (dict(doc, remote_commands='off'),
                        dict(doc, host_entry=developer('other.example'))):
            self.put('claude-route.json', changed)
            with self.assertRaisesRegex(migration.MigrationError, '^SETTINGS_LEGACY_CONFLICT$'):
                migration.read_settings()
