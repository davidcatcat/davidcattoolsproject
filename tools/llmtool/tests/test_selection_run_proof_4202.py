"""#4202: the local position's command decision from the run's own proof."""

import hashlib
import json

from llmtool import deployment_setting, developer_place_selection as selection
from llmtool.developer_routes import base
import test_place_catalogue as catalogue

REFUSED = 'PLACE_CANNOT_CONFINE_COMMANDS'
THREE = ('writes_confined', 'reads_confined', 'git_protected')
# A profile digest as a boundary's prepare() returns it, made at run time.
POLICY = hashlib.sha256(b'local boundary profile').hexdigest()


def _proof(**facts):
    """A checked proof in the shape SandboxExecBoundary.verify returns."""
    proof = dict(verified=True, policy_sha256=POLICY, probes=[],
                 writes_confined=True, reads_confined=True, git_protected=True,
                 network_confined=True)
    proof.update(facts)
    return proof


class _Route:
    """Stands in for a route's command hook; records each call."""

    def __init__(self):
        self.enabled = []

    def enable_commands(self, value):
        self.enabled.append(value)


def _runner_answer(callback, proof):
    """Ask the shared runner's own step what it makes of the callback's answer."""
    route = _Route()
    try:
        base._apply_command_decision(route, {'task': 't'}, proof, callback)
    except base.RouteError as exc:
        return exc.code, route.enabled
    return 'on' if route.enabled else 'off', route.enabled


class RunProofTests(catalogue._TempDirCase):
    def setUp(self):
        super().setUp()
        routes = {'claude': catalogue._route(),
                  'gw-agent': catalogue._gateway_route(confinement='place')}
        self.write_json({'places': [
            catalogue._local_place(routes=routes),
            catalogue._ssh_place(routes=routes)]})

    def select(self, route, roles):
        path = self.root / 'deployment.json'
        path.write_text(json.dumps({'roles': roles}), encoding='utf-8')
        path.chmod(0o600)
        selected = selection.select(route, self.root / (route + '-route.json'))
        self.assertIsNone(selected.error)
        return selected

    def test_complete_local_proof_gives_on_in_the_runner_form(self):
        claude = self.select('claude', {'claude-developer': dict(
            places=['local-1'], commands={'local-1': 'on'})})
        # Unchanged: the evidence-free first decision still refuses.
        self.assertEqual(claude.first.refusal, REFUSED)
        self.assertEqual(claude.command_need(0), selection.NEEDS_PROOF)

        proof = _proof()
        decision = claude.decide_from_run_proof(0, proof)
        evidence = selection.probe_boundary('claude', 'local-1', {'confinement': 'place'}, proof)
        self.assertEqual(decision, selection.Decision(
            'deployment', evidence, deployment_setting.Ability('on', 'place', evidence.digest)))
        self.assertRegex(evidence.digest, '^[0-9a-f]{64}$')

        seen = []
        callback = claude.run_proof_callback(0, on_decision=seen.append)
        self.assertEqual(_runner_answer(callback, proof), ('on', [{'task': 't'}]))
        self.assertEqual(seen, [decision])

        # Any one of the three unproved (False or not reported) refuses.
        for name in THREE:
            for proof in (_proof(**{name: False}),
                          {k: v for k, v in _proof().items() if k != name}):
                with self.subTest(fact=name, reported=name in proof):
                    self.assertEqual(claude.decide_from_run_proof(0, proof).refusal, REFUSED)
                    self.assertEqual(_runner_answer(callback, proof), (REFUSED, []))
        # The rule admits no network acceptance for Claude at a local place.
        self.assertEqual(_runner_answer(callback, _proof(network_confined=False)), (REFUSED, []))

        # The home LLM's network point: proved, or the Owner's acceptance here.
        for accepted, expected in ((False, REFUSED), (True, 'on')):
            entry = dict(places=['local-1'], commands={'local-1': 'on'})
            if accepted:
                entry['command_network_accepted'] = ['local-1']
            gateway = self.select('gw-agent', {'gw-agent': entry})
            with self.subTest(accepted=accepted):
                callback = gateway.run_proof_callback(0)
                self.assertEqual(_runner_answer(callback, _proof())[0], 'on')
                self.assertEqual(
                    _runner_answer(callback, _proof(network_confined=False))[0], expected)
                self.assertEqual(
                    _runner_answer(callback, _proof(network_confined=False, git_protected=False)),
                    (REFUSED, []))

    def test_bad_proof_other_place_or_other_acceptance_never_gives_on(self):
        claude = self.select('claude', {
            # Accepted for Claude at the ssh place only, not at the local one.
            'claude-developer': dict(places=['run-1', 'local-1'],
                                     commands={'run-1': 'on', 'local-1': 'on'},
                                     command_network_accepted=['run-1']),
            # Accepted at the local place for another route.
            'gw-agent': dict(places=['local-1'], commands={'local-1': 'on'},
                             command_network_accepted=['local-1'])})
        callback = claude.run_proof_callback(1)
        self.assertEqual(claude.command_need(1), selection.NEEDS_PROOF)
        self.assertEqual(_runner_answer(callback, _proof())[0], 'on')
        self.assertEqual(_runner_answer(callback, _proof(network_confined=False)), (REFUSED, []))

        hexed = _proof(policy_sha256=POLICY.upper())
        for name, proof in (('none', None), ('empty', {}), ('list', list(_proof().items())),
                            ('unverified', _proof(verified=False)),
                            ('verified text', _proof(verified='true')),
                            ('no policy', {k: v for k, v in _proof().items()
                                           if k != 'policy_sha256'}),
                            ('policy case', hexed), ('policy short', _proof(policy_sha256='ab')),
                            ('fact one', _proof(writes_confined=1)),
                            ('fact text', _proof(network_confined='true'))):
            with self.subTest(proof=name):
                decision = claude.decide_from_run_proof(1, proof)
                self.assertEqual(decision.refusal, selection.RUN_PROOF_INVALID)
                self.assertEqual(decision.evidence.digest, '')
                self.assertFalse(decision.evidence.probe_verified)
                self.assertEqual(callback(proof), selection.RUN_PROOF_INVALID)
        # The runner turns that answer into a refusal that stops the run.
        self.assertEqual(_runner_answer(callback, _proof(verified=False)),
                         (selection.RUN_PROOF_INVALID, []))

        # The remote position is not given a decision by this path.
        self.assertIsNone(claude.run_proof_callback(0))
        self.assertEqual(claude.decide_from_run_proof(0, _proof()).refusal,
                         selection.COMMAND_POSITION_INVALID)
        for position in (2, -1, '1', None):
            with self.subTest(position=position):
                self.assertIsNone(claude.run_proof_callback(position))
                self.assertFalse(claude.decide_from_run_proof(position, _proof()).enabled)

        # Not configured: the existing off, and no callback for the runner.
        off = self.select('claude', {'claude-developer': dict(places=['local-1'])})
        self.assertIsNone(off.run_proof_callback(0))
        self.assertEqual(off.decide_from_run_proof(0, _proof()), off.decide(0))
        self.assertEqual(off.first.ability.decision, 'off')

        # The old settings: decide() stays theirs, this path gives nothing.
        legacy = selection.Selection('claude')
        self.assertIsNone(legacy.run_proof_callback(0))
        self.assertEqual(legacy.decide_from_run_proof(0, _proof()).refusal,
                         selection.COMMAND_POSITION_INVALID)
