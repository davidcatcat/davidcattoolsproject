"""OpenCode requests proof per remote attempt and records only the returned facts."""

import json
from unittest.mock import patch

from llmtool import developer_place_selection as selection
import test_developer_place_selection_4198 as admission
from test_opencode_host_commands_4139 import BASH

setUpModule = admission.setUpModule
tearDownModule = admission.tearDownModule


class RemoteProofTests(admission._AdmissionCase):
    def _paired(self, name='a', commands=('first', 'second')):
        run = self._opencode(name)
        admission._deploy(run, 'opencode', commands=commands, order=('first', 'second'))
        return run

    def test_complete_proof_enables_commands_and_records_host_digest(self):
        run = self._paired()
        with patch.object(selection, 'record', wraps=selection.record) as record:
            self.assertEqual(run.dispatch(), 0)
        record.assert_called_once()
        [request] = run.requests
        self.assertEqual(request['required_points'], {'writes', 'reads', 'git', 'network'})
        self.assertIn(BASH, request['opencode_settings']['permissions'])
        self.assertEqual(run.started, ['first-host.example'])
        saved = self._record(run)
        self.assertTrue(saved['command_tool'])
        self.assertEqual(saved['ability'], dict(decision='on', boundary='place',
                                                digest=run.evidence['digest']))

    def test_unproved_network_refuses_before_start_without_fallback(self):
        run = self._paired()
        run.evidence['network'] = False
        self.assertEqual(run.dispatch(), 1)
        [request] = run.requests
        self.assertIn('network', request['required_points'])
        self.assertEqual(run.started, [])
        self.assertEqual(run.store.task['developer']['error_code'], 'REMOTE_BOUNDARY_UNPROVED')
        saved = self._record(run)
        self.assertFalse(saved['command_tool'])
        self.assertFalse(saved['evidence']['network_confined'])
        self.assertEqual(saved['evidence']['digest'], run.evidence['digest'])

    def test_busy_host_leaves_the_next_host_to_prove_its_own_points(self):
        run = self._paired()
        run.busy = True
        run.evidence['network'] = False
        path = run.setting_path.parent / 'deployment.json'
        data = json.loads(path.read_text(encoding='utf-8'))
        data['roles']['opencode-developer']['command_network_accepted'] = ['second']
        admission._put(path, data)
        with patch.object(selection, 'record', wraps=selection.record) as record:
            self.assertEqual(run.dispatch(), 0)
        record.assert_called_once()
        first, second = run.requests
        self.assertEqual(first['host_entry']['host'], 'first-host.example')
        self.assertEqual(first['required_points'], {'writes', 'reads', 'git', 'network'})
        self.assertEqual(second['required_points'], {'writes', 'reads', 'git'})
        self.assertEqual(run.started, ['second-host.example'])
        self.assertEqual(self._record(run)['evidence']['place'], 'second')

    def test_launched_result_without_agreeing_proof_is_discarded(self):
        run = self._paired()
        run.returned = dict(run.evidence, reads=False)
        self.assertEqual(run.dispatch(), 1)
        self.assertEqual(run.started, ['first-host.example'])
        developer = run.store.task['developer']
        self.assertEqual(developer['error_code'], selection.HOST_PROOF_DISAGREES)
        self.assertIsNone(developer['artifact'])
        self.assertFalse(self._record(run)['command_tool'])

    def test_legacy_and_unrequested_commands_send_no_points(self):
        for name, legacy, enabled in [('a', True, True), ('b', True, False), ('c', False, False)]:
            with self.subTest(legacy=legacy, enabled=enabled):
                if legacy:
                    run = self._opencode(name)
                    setting = dict(route='remote', host_entry=admission.opencode._host_entry())
                    if enabled:
                        setting['remote_commands'] = 'on'
                    admission._put(run.setting_path, setting)
                else:
                    run = self._paired(name, commands=())
                self.assertEqual(run.dispatch(), 0)
                [request] = run.requests
                self.assertNotIn('required_points', request)
                self.assertIs(BASH in request['opencode_settings']['permissions'], enabled)
                self.assertIs(self._record(run)['command_tool'], enabled)
