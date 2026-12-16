"""Remote Claude commands depend on the proof returned by this host attempt."""

import json
from unittest.mock import patch

from llmtool import developer_place_selection as selection, task_submission_cli as cli
import test_developer_place_selection_4198 as admission
import test_remote_claude_route_wiring_3718 as claude
from test_claude_host_commands_4139 import COMMAND_TOOL_ARGS, _tools
from test_claude_several_hosts_3718 import FIRST, _run_with_full

setUpModule = claude.setUpModule
tearDownModule = claude.tearDownModule


class RemoteProofTests(admission._AdmissionCase):
    def _run(self, name='a', *, network=True):
        run = super()._run('claude', name)
        run.process_transport = admission._ProofTransport(network=network)
        admission._deploy(run, 'claude', commands=('first', 'second'),
                          order=('first', 'second'))
        return run

    def test_tool_and_selected_points_travel_together_and_record_only_after_return(self):
        run = self._run(network=False)
        path = run.setting_path.parent / 'deployment.json'
        data = json.loads(path.read_text())
        data['roles']['claude-developer']['command_network_accepted'] = ['first']
        admission._put(path, data)
        observed = []
        run.process_transport.on_run = lambda: observed.extend(
            run.records.glob('command-ability-*.json'))
        self.assertEqual(run.run(), 0)
        self.assertEqual(observed, [])
        [payload] = run.process_transport.runs
        self.assertEqual(_tools(payload['args']), COMMAND_TOOL_ARGS)
        self.assertEqual(payload['required_points'], ['git', 'reads', 'writes'])
        record = self._record(run)
        self.assertEqual(record['ability']['decision'], 'on')
        self.assertEqual(record['ability']['digest'], run.process_transport.evidence['digest'])
        self.assertFalse(record['evidence']['network_confined'])
        self.assertTrue(record['command_tool'])

    def test_partial_proof_stops_before_spawn_and_never_tries_second_host(self):
        run = self._run(network=False)
        self.assertEqual(run.run(), 1)
        [probe] = run.process_transport.probes
        self.assertEqual(probe['required_points'], ['git', 'network', 'reads', 'writes'])
        self.assertEqual(_tools(probe['args']), COMMAND_TOOL_ARGS)
        self.assertEqual(run.process_transport.runs, [])
        self.assertEqual(run.developer['error_code'], 'REMOTE_BOUNDARY_UNPROVED')
        record = self._record(run)
        self.assertFalse(record['command_tool'])
        self.assertEqual(record['evidence']['place'], 'first')
        self.assertFalse(record['evidence']['network_confined'])

    def test_no_points_never_calls_host(self):
        run = self._run()
        with patch.object(selection.Selection, 'required_points', return_value=None), \
                patch.object(cli, 'run_remote_claude') as host:
            self.assertEqual(run.run(), 1)
        host.assert_not_called()
        self.assertEqual(run.developer['error_code'], selection.HOST_PROOF_INVALID)

    def test_busy_or_held_makes_no_decision_before_next_host(self):
        for name, held in [('a', False), ('b', True)]:
            with self.subTest(held=held):
                run = self._run(name)
                with patch.object(selection, 'record', wraps=selection.record) as record:
                    self.assertEqual(_run_with_full(run, FIRST, held=held), 0)
                record.assert_called_once()
                self.assertEqual(self._record(run)['evidence']['place'], 'second')
                self.assertTrue(self._record(run)['command_tool'])

    def test_launched_run_uses_only_call_return_even_when_route_has_complete_proof(self):
        original = cli.run_remote_claude
        for name, code in [('a', selection.HOST_PROOF_INVALID),
                           ('b', selection.HOST_PROOF_DISAGREES)]:
            with self.subTest(code=code):
                run = self._run(name)

                def host(*args, **kwargs):
                    outcome = original(*args, **kwargs)
                    proof = outcome.pop('sandbox_evidence')
                    if code == selection.HOST_PROOF_DISAGREES:
                        outcome['sandbox_evidence'] = dict(proof, git=False)
                    return outcome

                with patch.object(cli, 'run_remote_claude', side_effect=host) as call:
                    self.assertEqual(run.run(), 1)
                call.assert_called_once()
                self.assertEqual(run.developer['error_code'], code)
                self.assertEqual(self._record(run)['ability']['decision'], code)
                self.assertIsNone(run.developer['artifact'])
                self.assertEqual((run.d6 / 'src.py').read_bytes(), claude.CHANGED)
                self.assertEqual(run.developer['error_cause'], cli.CLAUDE_REMOTE_D6_CHECK_PASSED)

    def test_write_failure_prevents_acceptance(self):
        run = self._run()
        with patch.object(run.store, '_write_sidecar_at', side_effect=OSError):
            self.assertEqual(run.run(), 1)
        self.assertEqual(len(run.process_transport.runs), 1)
        self.assertEqual(run.developer['error_code'], 'COMMAND_RECORD_UNAVAILABLE')
        self.assertIsNone(run.developer['artifact'])
