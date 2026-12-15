"""Developer role keys and proof-backed command decisions (#4202)."""

from dataclasses import replace
import hashlib
import json

from llmtool import deployment_setting, developer_place_selection as selection
import test_place_catalogue as catalogue


class SelectionTests(catalogue._TempDirCase):
    def setUp(self):
        super().setUp()
        routes = {
            'agy': catalogue._route(executable='/opt/agy', signin='/srv/agy'),
            'gw-agent': catalogue._gateway_route(confinement='place'),
            'codex': catalogue._route(executable='/opt/codex', signin='/srv/codex'),
        }
        self.write_json({'places': [catalogue._local_place(routes=routes),
                                    catalogue._ssh_place(routes=routes)]})

    def select(self, route, role, commands, *, inside=False):
        place = 'run-1' if inside else 'local-1'
        assignment = dict(places=[place], commands={place: 'on'} if commands else {})
        tests = dict(exact_head=['run-1'], in_run=['run-1'] if inside else [])
        path = self.root / 'deployment.json'
        path.write_text(json.dumps(dict(roles={role: assignment}, tests=tests)),
                        encoding='utf-8')
        path.chmod(0o600)
        selected = selection.select(route, self.root / (route + '-route.json'))
        self.assertIsNone(selected.error)
        self.assertEqual(selected.names, (place,))
        return selected

    def test_dispatch_roles_and_test_routing(self):
        for route, role in (('agy', 'agy'), ('gw-agent', 'gw-agent'),
                            ('codex', 'codex-developer')):
            with self.subTest(route=route):
                off = self.select(route, role, False)
                self.assertEqual(off.first.ability.decision, 'off')
                local = self.select(route, role, True)
                self.assertEqual(local.first.refusal, 'PLACE_CANNOT_CONFINE_COMMANDS')
                self.assertEqual(local.first.evidence.digest, '')
                self.assertEqual(local.test_place(0)['host'], 'build-host.example')
                remote = self.select(route, role, True, inside=True)
                self.assertEqual(remote.first.refusal, 'PLACE_CANNOT_CONFINE_COMMANDS')
                self.assertTrue(remote.in_run_tests())

    def test_profile_and_each_proof_fact_are_bound(self):
        selected = self.select('agy', 'agy', True)
        spec = selected.view.places['local-1']['routes']['agy']
        proof = dict(policy_sha256=hashlib.sha256(b'profile').hexdigest(),
                     verified=True, writes_confined=True, reads_confined=True,
                     git_protected=True, network_confined=True)

        def evidence(**changes):
            return selection.probe_boundary('agy', 'local-1', spec, dict(proof, **changes))

        def decision(item):
            return deployment_setting.command_ability(
                selected.view.setting, 'agy', 'agy', 'local-1', evidence=item).decision

        complete = evidence()
        self.assertEqual(decision(complete), 'on')
        other = evidence(policy_sha256=hashlib.sha256(b'other profile').hexdigest())
        self.assertNotEqual(other.digest, complete.digest)
        for field in ('writes_confined', 'reads_confined', 'git_protected',
                      'network_confined', 'verified'):
            with self.subTest(field=field):
                partial = evidence(**{field: False})
                attribute = 'probe_verified' if field == 'verified' else field
                self.assertEqual(partial, replace(complete, digest=partial.digest,
                                                  **{attribute: False}))
                self.assertRegex(partial.digest, r'^[0-9a-f]{64}$')
                self.assertNotEqual(partial.digest, complete.digest)
                self.assertEqual(decision(partial), 'PLACE_CANNOT_CONFINE_COMMANDS')
