"""Owner acceptance of the Claude Developer's remote network use (#4202)."""

from dataclasses import replace
import hashlib
import json
from types import MappingProxyType

from llmtool import deployment_setting as ds
import test_place_catalogue as catalogue

ROLE = 'claude-developer'
ROUTE = 'claude'
ACCEPTED = 'command_network_accepted'
INVALID = {'ok': False, 'code': 'DEPLOYMENT_SHAPE_INVALID', 'setting': None}
REFUSAL = ds.Ability('PLACE_CANNOT_CONFINE_COMMANDS')


class ClaudeRemoteNetworkAcceptedTests(catalogue._TempDirCase):
    def setUp(self):
        super().setUp()
        local_routes = {'claude': catalogue._route(),
                        'gw-agent': catalogue._gateway_route(confinement='place')}
        self.write_json({'places': [
            catalogue._local_place(routes=local_routes),
            catalogue._ssh_place(),
            catalogue._ssh_place(id='run-2', host='build-host-2.example'),
        ]})
        self.entry = {'places': ['run-1', 'run-2'],
                      'commands': {'run-1': 'on', 'run-2': 'on'},
                      ACCEPTED: ['run-1']}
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

    def proof(self, place, route=ROUTE):
        # Every fact proved except the network, which the Claude CLI needs.
        return ds.BoundaryEvidence(place, route, 'place',
                                   hashlib.sha256(place.encode()).hexdigest(),
                                   writes_confined=True, reads_confined=True,
                                   git_protected=True, network_confined=False,
                                   probe_verified=True)

    def test_remote_acceptance_turns_commands_on(self):
        setting = self.setting()
        self.assertEqual(setting.assignment(ROLE).network_accepted,
                         frozenset({'run-1'}))
        proof = self.proof('run-1')
        self.assertEqual(ds.command_ability(setting, ROLE, ROUTE, 'run-1',
                                            evidence=proof),
                         ds.Ability('on', 'place', proof.digest))

    def test_acceptance_replaces_only_the_network_fact(self):
        setting = self.setting()
        proof = self.proof('run-1')
        for name, evidence in (
                ('none', None),
                ('writes', replace(proof, writes_confined=False)),
                ('reads', replace(proof, reads_confined=False)),
                ('git', replace(proof, git_protected=False)),
                ('probe', replace(proof, probe_verified=False))):
            with self.subTest(fact=name):
                self.assertEqual(ds.command_ability(setting, ROLE, ROUTE, 'run-1',
                                                    evidence=evidence), REFUSAL)

    def test_remote_place_not_listed_still_needs_network(self):
        setting = self.setting()
        proof = self.proof('run-2')
        self.assertEqual(ds.command_ability(setting, ROLE, ROUTE, 'run-2',
                                            evidence=proof), REFUSAL)
        self.assertEqual(ds.command_ability(
            setting, ROLE, ROUTE, 'run-2',
            evidence=replace(proof, network_confined=True)),
            ds.Ability('on', 'place', proof.digest))
        del self.entry[ACCEPTED]
        setting = self.setting()
        self.assertEqual(setting.assignment(ROLE).network_accepted, frozenset())
        self.assertEqual(ds.command_ability(setting, ROLE, ROUTE, 'run-1',
                                            evidence=self.proof('run-1')), REFUSAL)

    def test_misplaced_acceptance_refuses_the_setting(self):
        with_local = {'places': ['local-1', 'run-1'],
                      'commands': {'local-1': 'on', 'run-1': 'on'}}
        remote_only = {'places': ['run-1'], 'commands': {'run-1': 'on'},
                       ACCEPTED: ['run-1']}
        for name, roles in (
                ('local place', {ROLE: dict(with_local, **{ACCEPTED: ['local-1']})}),
                ('unknown place', {ROLE: dict(self.entry, **{ACCEPTED: ['missing']})}),
                ('commands off', {ROLE: dict(self.entry, commands={'run-2': 'on'})}),
                ('repeated', {ROLE: dict(self.entry, **{ACCEPTED: ['run-1', 'run-1']})}),
                ('empty', {ROLE: dict(self.entry, **{ACCEPTED: []})}),
                ('other role', {'opencode-developer': remote_only}),
                ('agy', {'agy': remote_only}),
                ('home LLM remote', {'gw-agent': remote_only})):
            with self.subTest(case=name):
                self.roles = roles
                self.assertEqual(self.read(), INVALID)

    def test_home_llm_rule_unchanged(self):
        self.roles = {'gw-agent': {'places': ['local-1'],
                                   'commands': {'local-1': 'on'},
                                   ACCEPTED: ['local-1']}}
        setting = self.setting()
        proof = self.proof('local-1', 'gw-agent')
        self.assertEqual(ds.command_ability(setting, 'gw-agent', 'gw-agent',
                                            'local-1', evidence=proof),
                         ds.Ability('on', 'place', proof.digest))

    def test_ability_rechecks_role_and_place_kind(self):
        # A setting not built by the reader cannot widen the acceptance.
        setting = self.setting()
        widened = ds.Assignment(('local-1', 'run-1'), None,
                                frozenset({'local-1', 'run-1'}),
                                frozenset({'local-1', 'run-1'}))
        local = replace(setting, roles=MappingProxyType({ROLE: widened}))
        self.assertEqual(ds.command_ability(local, ROLE, ROUTE, 'local-1',
                                            evidence=self.proof('local-1')),
                         REFUSAL)
        other = replace(setting, roles=MappingProxyType(
            {'opencode-developer': widened}))
        self.assertEqual(ds.command_ability(
            other, 'opencode-developer', 'opencode', 'run-1',
            evidence=self.proof('run-1', 'opencode')), REFUSAL)
