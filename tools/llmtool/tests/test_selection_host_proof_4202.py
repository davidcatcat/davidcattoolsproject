"""#4202: the selection's structural answer, host points and host-proof decision."""

from dataclasses import replace
import json
import os
from unittest import mock

from llmtool import deployment_setting, developer_place_selection as selection
from llmtool import remote_developer_run as rdr, remote_sandbox_evidence as rse
import test_place_catalogue as catalogue

REFUSED = 'PLACE_CANNOT_CONFINE_COMMANDS'
ALL_POINTS = frozenset(('writes', 'reads', 'git', 'network'))


def _host(**points):
    facts = dict(dict(writes=True, reads=True, git=True, network=True), **points)
    return rse.build_evidence(['--unshare-user', '--chdir', '/run-dir'], **facts)


class _Store:
    """The record step's writer, kept in memory."""

    def __init__(self, root):
        self.root = root
        self.written = {}

    def _dirfd(self):
        return os.open(self.root, os.O_RDONLY)

    def _write_sidecar_at(self, directory, name, data, *, code):
        self.written[name] = data


class HostProofTests(catalogue._TempDirCase):
    def setUp(self):
        super().setUp()
        routes = {'claude': catalogue._route(),
                  'gw-agent': catalogue._gateway_route(confinement='place')}
        bare = catalogue._route()
        del bare['confinement']
        self.write_json({'places': [
            catalogue._local_place(routes=routes),
            catalogue._ssh_place(routes=routes),
            catalogue._ssh_place(id='run-2', host='other-host.example',
                                 routes={'claude': bare})]})

    def select(self, route, role, places, commands):
        path = self.root / 'deployment.json'
        entry = dict(places=list(places), commands={name: 'on' for name in commands})
        path.write_text(json.dumps({'roles': {role: entry}}), encoding='utf-8')
        path.chmod(0o600)
        selected = selection.select(route, self.root / (route + '-route.json'))
        self.assertIsNone(selected.error)
        return selected

    def accept_network(self, role, place):
        """The setting's rule, widened for one role and place (as #4202 expects)."""
        real = deployment_setting.command_ability

        def ability(setting, who, route, where, *, evidence=None):
            if evidence is not None and (who, where) == (role, place):
                evidence = replace(evidence, network_confined=True)
            return real(setting, who, route, where, evidence=evidence)
        return mock.patch.object(deployment_setting, 'command_ability', ability)

    def test_remote_position_needs_proof_and_launched_evidence_is_on(self):
        selected = self.select('claude', 'claude-developer', ['run-1'], ['run-1'])
        # Unchanged: the evidence-free decision is still a refusal.
        self.assertEqual(selected.first.refusal, REFUSED)
        self.assertEqual(selected.command_need(0), selection.NEEDS_PROOF)
        self.assertEqual(selected.required_points(0), ALL_POINTS)
        with self.accept_network('claude-developer', 'run-1'):
            self.assertEqual(selected.required_points(0), ALL_POINTS - {'network'})
            accepted = selected.decide_from_host(0, _host(network=False), rdr.LAUNCH_STATE_LAUNCHED)
            self.assertTrue(accepted.enabled)
        with self.accept_network('claude-developer', 'run-2'):
            self.assertEqual(selected.required_points(0), ALL_POINTS)

        host = _host()
        decision = selected.decide_from_host(0, host, rdr.LAUNCH_STATE_LAUNCHED)
        self.assertTrue(decision.enabled)
        self.assertEqual(decision.ability, deployment_setting.Ability('on', 'place', host['digest']))
        self.assertEqual(decision.evidence, deployment_setting.BoundaryEvidence(
            'run-1', 'claude', 'place', host['digest'], writes_confined=True,
            reads_confined=True, git_protected=True, network_confined=True,
            probe_verified=True))

        store = _Store(self.root)
        selection.record(store, dict(task_id='t1', run_id='r1'),
                         dict(assignment_id='a1', source_sha='0' * 40), decision)
        stored = json.loads(store.written['command-ability-a1.json'])
        self.assertEqual(stored['ability'], dict(decision='on', boundary='place',
                                                 digest=host['digest']))
        self.assertEqual(stored['evidence']['digest'], host['digest'])
        self.assertTrue(stored['command_tool'])

    def test_off_and_structural_answers_need_no_evidence(self):
        off = self.select('claude', 'claude-developer', ['run-1'], [])
        self.assertEqual(off.command_need(0), 'off')
        self.assertIsNone(off.required_points(0))
        self.assertEqual(off.decide_from_host(0, _host(), rdr.LAUNCH_STATE_LAUNCHED), off.decide(0))
        self.assertEqual(off.first.ability.decision, 'off')

        # The route at run-2 declares no boundary kind: no proof could mend it.
        fault = self.select('claude', 'claude-developer', ['run-2'], ['run-2'])
        self.assertEqual(fault.command_need(0), REFUSED)
        self.assertIsNone(fault.required_points(0))
        refused = fault.decide_from_host(0, _host(), rdr.LAUNCH_STATE_LAUNCHED)
        self.assertEqual(refused, fault.decide(0))
        self.assertEqual(refused.evidence.digest, '')
        self.assertFalse(refused.enabled)

        # A local position is decided by the local proof, never by a host's.
        local = self.select('gw-agent', 'gw-agent', ['local-1'], ['local-1'])
        self.assertEqual(local.command_need(0), selection.NEEDS_PROOF)
        self.assertIsNone(local.required_points(0))
        self.assertEqual(local.decide_from_host(0, _host(), rdr.LAUNCH_STATE_LAUNCHED).refusal,
                         selection.HOST_PROOF_INVALID)
        for position in (1, -1, '0', None):
            with self.subTest(position=position):
                self.assertEqual(local.command_need(position), selection.COMMAND_POSITION_INVALID)
                self.assertIsNone(local.required_points(position))

    def test_no_unproved_point_or_unlaunched_run_gives_on(self):
        selected = self.select('claude', 'claude-developer', ['run-1'], ['run-1'])
        launched = rdr.LAUNCH_STATE_LAUNCHED
        for point in sorted(ALL_POINTS):
            with self.subTest(point=point):
                host = _host(**{point: False})
                decision = selected.decide_from_host(0, host, launched)
                self.assertEqual(decision.refusal, selection.HOST_PROOF_DISAGREES)
                self.assertEqual(decision.evidence.digest, host['digest'])
                not_run = selected.decide_from_host(0, host, rdr.LAUNCH_STATE_NOT_LAUNCHED)
                self.assertEqual(not_run.refusal, REFUSED)

        complete = _host()
        for state in (rdr.LAUNCH_STATE_NOT_LAUNCHED, rdr.LAUNCH_STATE_UNCERTAIN, None,
                      'launched', True):
            with self.subTest(state=state):
                decision = selected.decide_from_host(0, complete, state)
                self.assertEqual(decision.refusal, selection.HOST_PROOF_DISAGREES)

        missing = {k: v for k, v in complete.items() if k != 'git'}
        for name, value in (('none', None), ('empty', {}), ('missing point', missing),
                            ('extra key', dict(complete, probe=True)),
                            ('one', dict(complete, writes=1)),
                            ('text', dict(complete, reads='true')),
                            ('digest', dict(complete, digest='A' * 64)),
                            ('list', list(complete.items()))):
            with self.subTest(evidence=name):
                decision = selected.decide_from_host(0, value, launched)
                self.assertEqual(decision.refusal, selection.HOST_PROOF_INVALID)
                self.assertFalse(decision.enabled)
                self.assertEqual(decision.evidence.digest, '')
                self.assertFalse(any((decision.evidence.writes_confined,
                                      decision.evidence.reads_confined,
                                      decision.evidence.git_protected,
                                      decision.evidence.network_confined,
                                      decision.evidence.probe_verified)))
