"""Read-only inspection of the installed settings pair."""

import contextlib
import io
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest import mock

from llmtool import place_catalogue, settings_migration as migration, task_store


class PairCheckTests(unittest.TestCase):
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

    def pair(self):
        routes = {'claude': {'executable': '/bin/cli', 'signin': {'alpha': '/srv/alpha'}}}
        names = ['test-1', 'north']
        self.put('places.json', {'places': [
            dict(id=name, kind='ssh', capacity=1, host=name + '.example', user='runner',
                 repo_path='/srv/repo', python='/bin/python3', routes=routes)
            for name in names]})
        self.put('deployment.json', {'roles': {
            'claude-developer': {'places': names, 'commands': dict.fromkeys(names, 'on'),
                                 'command_network_accepted': ['north']},
            'pm': {'places': names},
        }})

    def snapshot(self):
        return {p.name: (p.read_bytes(), p.stat().st_mtime_ns, p.stat().st_mode)
                for p in self.root.iterdir()}

    def check(self, expected, status=1):
        before = self.snapshot()
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            result = migration.main(['--check'])
        self.assertEqual(self.snapshot(), before)
        self.assertEqual(result, status)
        self.assertEqual(out.getvalue(), '' if status else expected + '\n')
        self.assertEqual(err.getvalue(), expected + '\n' if status else '')

    def test_counts_without_place_bindings(self):
        self.pair()
        self.check('OK claude-developer commands=2 network_accepted=1', status=0)

    def test_absent_and_incomplete_never_fall_back(self):
        self.put('claude-route.json', {'route': 'mac'})
        self.check('SETTINGS_PAIR_ABSENT')
        (self.root / 'claude-route.json').unlink()
        self.put('deployment.json', {'roles': {}})
        self.check('SETTINGS_PAIR_INCOMPLETE')

    def test_retired_old_file_beside_pair_refused(self):
        from test_settings_migration import write_routes
        write_routes(self.root, claude={'route': 'mac'})
        self.put('claude-route.json', {'route': 'mac'})
        self.check('SETTINGS_FILES_RETIRED')
        self.pair()
        self.check('SETTINGS_FILES_RETIRED')

    def test_shape_refusals(self):
        self.pair()
        self.put('deployment.json', {'roles': {'claude-developer': {
            'places': ['north'], 'command_network_accepted': ['north']}}})
        self.check('DEPLOYMENT_SHAPE_INVALID')
        self.put('places.json', {'places': 'north'})
        self.check('PLACE_CATALOGUE_SHAPE_INVALID')

    def test_history_conflicts(self):
        self.pair()
        self.put(task_store.REMOTE_TEST_HOST_HISTORY_NAME, {
            'format': 1, 'hosts': {'ec2-1': ['runner', 'previous.example']}})
        self.check('ROUTE_SETTING_UNREADABLE')
        self.put(place_catalogue.PLACE_HISTORY_NAME, {
            'format': 1, 'places': {'north': ['local']}})
        self.check('PLACE_CATALOGUE_ENDPOINT_CHANGED')
