"""Deployment settings and command confinement decisions (#4196)."""

from dataclasses import replace
import hashlib
import json
import os
from pathlib import Path
import tempfile
import unittest
from unittest import mock

from llmtool import deployment_setting as ds


class DeploymentTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.path = Path(directory.name) / 'deployment.json'
        routes = {
            'claude': {'executable': '/bin/cli', 'signin': '/srv/account',
                       'confinement': 'place'},
            'codex': {'executable': '/bin/cli', 'signin': '/srv/account',
                      'confinement': 'route'},
            'agy': {'executable': '/bin/cli', 'signin': '/srv/account'},
        }
        places = [
            {'id': 'desk', 'kind': 'local', 'capacity': 1, 'routes': routes},
            {'id': 'pool', 'kind': 'ssh', 'capacity': 2, 'routes': routes,
             'host': 'build.example', 'user': 'runner', 'repo_path': '/srv/repo',
             'python': '/usr/bin/python3'},
            {'id': 'suite', 'kind': 'ci', 'workflow': 'tests.yml'},
        ]
        catalogue = self.path.with_name('places.json')
        catalogue.write_text(json.dumps({'places': places}), encoding='utf-8')
        catalogue.chmod(0o600)
        self.entry = {'places': ['pool'], 'overflow': 'desk', 'commands': {'pool': 'on'}}
        self.data = {
            'roles': {'claude-developer': self.entry, 'pm': {'places': ['desk']}},
            'tests': {'exact_head': ['suite', 'pool'], 'in_run': ['pool']},
        }

    def write(self):
        self.path.write_text(json.dumps(self.data), encoding='utf-8')
        self.path.chmod(0o600)

    def read(self):
        return ds.read_deployment_setting(self.path)

    def checked(self):
        self.write()
        result = self.read()
        self.assertEqual(result['code'], 'DEPLOYMENT_OK')
        return result['setting']

    def refused(self, code):
        self.assertEqual(self.read(),
                         {'ok': False, 'code': code, 'setting': None})

    def test_checked_assignments_and_tests(self):
        self.entry['places'] = ['pool', 'desk']
        del self.entry['overflow']
        self.data['roles']['agy'] = {'places': ['desk'], 'overflow': 'pool'}
        setting = self.checked()
        self.assertEqual(setting.assignment('claude-developer'),
                         ds.Assignment(('pool', 'desk'), None, frozenset({'pool'})))
        self.assertEqual(setting.assignment('agy').overflow, 'pool')
        self.assertEqual(setting.assignment('codex-reviewer').places, ('desk',))
        self.assertEqual(setting.tests, ds.TestPlaces(('suite', 'pool'), ('pool',)))

    def test_absence_owner_and_mode(self):
        self.assertEqual(self.read(),
                         {'ok': True, 'code': 'DEPLOYMENT_ABSENT', 'setting': None})
        self.write()
        with mock.patch.object(os, 'getuid', return_value=os.getuid() + 1):
            self.refused('DEPLOYMENT_NOT_OWNED')
        self.path.chmod(0o644)
        self.refused('DEPLOYMENT_MODE_INVALID')

    def test_catalogue_refusal_never_defaults(self):
        self.write()
        path = self.path.with_name('places.json')
        data = json.loads(path.read_text(encoding='utf-8'))
        data['places'][0]['routes']['claude']['confinement'] = []
        path.write_text(json.dumps(data), encoding='utf-8')
        self.refused('PLACE_CATALOGUE_SHAPE_INVALID')
        path.unlink()
        self.refused('PLACE_CATALOGUE_ABSENT')

    def test_invalid_settings(self):
        for data, code in [
            ({'roles': []}, 'DEPLOYMENT_SHAPE_INVALID'),
            ({'roles': {'unknown': self.entry}}, 'DEPLOYMENT_UNKNOWN_ROLE'),
            ({'roles': {'pm': {'places': ['missing']}}}, 'DEPLOYMENT_UNKNOWN_PLACE'),
            ({'roles': {'pm': {'places': ['desk', 'desk']}}}, 'DEPLOYMENT_DUPLICATE_PLACE'),
            ({'roles': {'pm': dict(self.entry, overflow='pool')}},
             'DEPLOYMENT_DUPLICATE_PLACE'),
            ({'roles': {}, 'tests': {'exact_head': ['missing']}},
             'DEPLOYMENT_UNKNOWN_PLACE'),
            ({'roles': {'pm': dict(self.entry, commands={'pool': True})}},
             'DEPLOYMENT_SHAPE_INVALID'),
            ({'roles': {'agy-reviewer': self.entry}}, 'DEPLOYMENT_READ_ONLY_COMMANDS'),
            ({'roles': {'claude-debug': self.entry}}, 'DEPLOYMENT_READ_ONLY_COMMANDS'),
        ]:
            with self.subTest(data=data):
                self.data = data
                self.write()
                self.refused(code)
        self.path.write_text('{"roles": {}, "roles": {}}', encoding='utf-8')
        self.refused('DEPLOYMENT_JSON_INVALID')

    def test_local_acknowledgement_by_kind(self):
        for field in ('exact_head', 'in_run'):
            with self.subTest(field=field):
                self.data['tests'] = {field: ['desk']}
                self.write()
                self.refused('DEPLOYMENT_LOCAL_ACK_REQUIRED')
                self.data['tests']['local_risk_acknowledged'] = True
                self.assertTrue(self.checked().tests.local_risk_acknowledged)

    def test_place_probe_and_overflow(self):
        setting = self.checked()
        role = 'claude-developer'
        self.assertEqual(ds.command_ability(setting, role, 'claude', 'desk'),
                         ds.Ability('off'))
        self.entry['commands']['desk'] = 'on'
        setting = self.checked()
        for place in ('desk', 'pool'):
            with self.subTest(place=place):
                digest = hashlib.sha256(place.encode()).hexdigest()
                proof = ds.BoundaryEvidence(place, 'claude', 'place', digest,
                                            writes_confined=True, reads_confined=True,
                                            git_protected=True, network_confined=True,
                                            probe_verified=True)
                for evidence in (None, replace(proof, probe_verified=False),
                                 replace(proof, reads_confined=False)):
                    self.assertEqual(ds.command_ability(setting, role, 'claude', place,
                                                        evidence=evidence),
                                     ds.Ability('PLACE_CANNOT_CONFINE_COMMANDS'))
                self.assertEqual(ds.command_ability(setting, role, 'claude', place,
                                                    evidence=proof),
                                 ds.Ability('on', 'place', digest))

    def test_route_declaration_and_missing_boundary(self):
        self.data['roles'] = {'codex-developer': self.entry, 'agy': self.entry,
                              'claude-developer': self.entry}
        setting = self.checked()
        digest = hashlib.sha256(b'declaration').hexdigest()
        declaration = ds.BoundaryEvidence('pool', 'codex', 'route', digest,
                                          writes_confined=True, reads_confined=True,
                                          git_protected=True, network_confined=True)
        self.assertEqual(ds.command_ability(setting, 'codex-developer', 'codex', 'pool',
                                            evidence=declaration),
                         ds.Ability('on', 'route', digest))
        self.assertEqual(ds.command_ability(setting, 'claude-developer', 'codex', 'pool',
                                            evidence=declaration),
                         ds.Ability('PLACE_CANNOT_CONFINE_COMMANDS'))
        self.assertEqual(ds.command_ability(setting, 'agy', 'agy', 'pool',
                                            evidence=replace(declaration, route='agy')),
                         ds.Ability('PLACE_CANNOT_CONFINE_COMMANDS'))

    def test_reviewer_and_debug_roles_require_local_places(self):
        read_only_roles = (
            'claude-reviewer',
            'codex-reviewer',
            'agy-reviewer',
            'codex-debug',
            'claude-debug',
        )
        for role in read_only_roles:
            for non_local in ('pool', 'suite'):
                with self.subTest(role=role, place=non_local):
                    self.data = {'roles': {role: {'places': [non_local]}}}
                    self.write()
                    self.refused('DEPLOYMENT_READ_ONLY_LOCAL_ONLY')
                with self.subTest(role=role, overflow=non_local):
                    self.data = {'roles': {role: {'places': ['desk'], 'overflow': non_local}}}
                    self.write()
                    self.refused('DEPLOYMENT_READ_ONLY_LOCAL_ONLY')
            with self.subTest(role=role, local='desk'):
                self.data = {'roles': {role: {'places': ['desk']}}}
                setting = self.checked()
                self.assertEqual(setting.assignment(role).places, ('desk',))

        # Earlier refusal codes come first for Reviewer and Debug roles.
        for entry, code in (
            ({'places': ['missing']}, 'DEPLOYMENT_UNKNOWN_PLACE'),
            ({'places': ['pool', 'pool']}, 'DEPLOYMENT_DUPLICATE_PLACE'),
            ({'places': ['pool'], 'overflow': 'pool'}, 'DEPLOYMENT_DUPLICATE_PLACE'),
            ({'places': ['pool'], 'commands': {'pool': 'on'}},
             'DEPLOYMENT_READ_ONLY_COMMANDS'),
            ({'places': ['desk'], 'overflow': 'pool', 'commands': {'pool': 'on'}},
             'DEPLOYMENT_READ_ONLY_COMMANDS'),
        ):
            with self.subTest(entry=entry, code=code):
                self.data = {'roles': {'codex-reviewer': entry}}
                self.write()
                self.refused(code)

        # Local overflow is accepted for Reviewer and Debug roles, and PM / Developer
        # roles on non-local places still read as before.
        places_path = self.path.with_name('places.json')
        places_data = json.loads(places_path.read_text(encoding='utf-8'))
        places_data['places'].append({
            'id': 'desk-2',
            'kind': 'local',
            'capacity': 1,
            'routes': places_data['places'][0]['routes'],
        })
        places_path.write_text(json.dumps(places_data), encoding='utf-8')
        self.data = {
            'roles': {
                'claude-reviewer': {'places': ['desk'], 'overflow': 'desk-2'},
                'claude-debug': {'places': ['desk'], 'overflow': 'desk-2'},
                'pm': {'places': ['pool']},
                'claude-developer': {'places': ['pool']},
            },
        }
        setting = self.checked()
        self.assertEqual(setting.assignment('claude-reviewer').overflow, 'desk-2')
        self.assertEqual(setting.assignment('claude-debug').overflow, 'desk-2')
        self.assertEqual(setting.assignment('pm').places, ('pool',))
        self.assertEqual(setting.assignment('claude-developer').places, ('pool',))
