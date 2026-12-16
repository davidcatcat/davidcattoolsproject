"""Owner acceptance of the home LLM route's command network use (O-11)."""

from dataclasses import replace
import hashlib
import json

from llmtool import deployment_setting as ds
import test_place_catalogue as catalogue

ROLE = 'gw-agent'
ACCEPTED = 'command_network_accepted'


class NetworkAcceptedTests(catalogue._TempDirCase):
    def setUp(self):
        super().setUp()
        routes = {
            'agy': catalogue._route(executable='/opt/agy', signin='/srv/agy'),
            'gw-agent': catalogue._gateway_route(confinement='place'),
        }
        self.write_json({'places': [catalogue._local_place(routes=routes),
                                    catalogue._ssh_place(routes=routes)]})
        self.entry = {'places': ['local-1', 'run-1'],
                      'commands': {'local-1': 'on', 'run-1': 'on'},
                      ACCEPTED: ['local-1']}
        self.roles = {ROLE: self.entry}

    def read(self):
        path = self.root / 'deployment.json'
        path.write_text(json.dumps({'roles': self.roles}), encoding='utf-8')
        path.chmod(0o600)
        return ds.read_deployment_setting(path)

    def setting(self):
        result = self.read()
        self.assertEqual(result['code'], 'DEPLOYMENT_OK')
        return result['setting']

    def proof(self, place):
        # Every fact proved except the network, which the gateway cannot confine.
        return ds.BoundaryEvidence(place, ROLE, 'place',
                                   hashlib.sha256(place.encode()).hexdigest(),
                                   writes_confined=True, reads_confined=True,
                                   git_protected=True, network_confined=False,
                                   probe_verified=True)

    def test_acceptance_replaces_only_the_network_fact(self):
        setting = self.setting()
        self.assertEqual(setting.assignment(ROLE).network_accepted,
                         frozenset({'local-1'}))
        proof = self.proof('local-1')
        self.assertEqual(ds.command_ability(setting, ROLE, ROLE, 'local-1',
                                            evidence=proof),
                         ds.Ability('on', 'place', proof.digest))
        refusal = ds.Ability('PLACE_CANNOT_CONFINE_COMMANDS')
        for name, evidence, route in (
                ('none', None, ROLE),
                ('digest', replace(proof, digest='not a digest'), ROLE),
                ('writes', replace(proof, writes_confined=False), ROLE),
                ('reads', replace(proof, reads_confined=False), ROLE),
                ('git', replace(proof, git_protected=False), ROLE),
                ('probe', replace(proof, probe_verified=False), ROLE),
                ('place', replace(proof, place='run-1'), ROLE),
                ('kind', replace(proof, kind='route'), ROLE),
                ('route', replace(proof, route='agy'), 'agy')):
            with self.subTest(fact=name):
                self.assertEqual(ds.command_ability(setting, ROLE, route, 'local-1',
                                                    evidence=evidence), refusal)

    def test_network_still_needed_without_acceptance(self):
        setting = self.setting()
        remote = self.proof('run-1')
        self.assertEqual(ds.command_ability(setting, ROLE, ROLE, 'run-1',
                                            evidence=remote),
                         ds.Ability('PLACE_CANNOT_CONFINE_COMMANDS'))
        self.assertEqual(ds.command_ability(
            setting, ROLE, ROLE, 'run-1',
            evidence=replace(remote, network_confined=True)),
            ds.Ability('on', 'place', remote.digest))
        del self.entry[ACCEPTED]
        setting = self.setting()
        self.assertEqual(setting.assignment(ROLE).network_accepted, frozenset())
        self.assertEqual(ds.command_ability(setting, ROLE, ROLE, 'local-1',
                                            evidence=self.proof('local-1')),
                         ds.Ability('PLACE_CANNOT_CONFINE_COMMANDS'))

    def test_misplaced_acceptance_refuses_the_setting(self):
        local_only = {'places': ['local-1'], 'commands': {'local-1': 'on'},
                      ACCEPTED: ['local-1']}
        for name, roles in (
                ('other role', {'agy': local_only}),
                ('not local', {ROLE: dict(self.entry, **{ACCEPTED: ['run-1']})}),
                ('unknown place', {ROLE: dict(self.entry, **{ACCEPTED: ['missing']})}),
                ('commands off', {ROLE: dict(self.entry, commands={'run-1': 'on'})}),
                ('not a list', {ROLE: dict(self.entry, **{ACCEPTED: 'local-1'})})):
            with self.subTest(case=name):
                self.roles = roles
                self.assertEqual(self.read(), {'ok': False,
                                               'code': 'DEPLOYMENT_SHAPE_INVALID',
                                               'setting': None})
