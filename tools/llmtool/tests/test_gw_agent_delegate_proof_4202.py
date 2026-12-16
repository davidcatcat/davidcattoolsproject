"""Local gateway admission from the checked proof, before task preparation."""

import copy
from dataclasses import asdict
import hashlib
import json
from pathlib import Path
import unittest
from unittest.mock import patch

from llmtool import developer_place_selection as selection, task_submission_cli as cli
from llmtool.developer_routes import base, gw_agent
import test_gw_agent_route_wiring as wiring
import test_place_catalogue as catalogue

setUpModule = wiring.setUpModule
tearDownModule = wiring.tearDownModule


class GatewayProofTests(unittest.TestCase):
    def setUp(self):
        self.case = wiring.GwAgentRealStoreTests()
        self.addCleanup(self.case.doCleanups)
        self.case.setUp()
        self.config = self.case.base / '.config' / 'llmtool'
        self.target = 'gateway-proof.md'
        self.events = []
        self.files = []
        self.launches = []

    def deploy(self, *, commands=True, accepted=True):
        role = {'places': ['local-1']}
        if commands:
            role['commands'] = {'local-1': 'on'}
            if accepted:
                role['command_network_accepted'] = ['local-1']
        routes = {'gw-agent': catalogue._gateway_route(confinement='place')}
        for name, data in (
                ('places.json', {'places': [catalogue._local_place(routes=routes)]}),
                ('deployment.json', {'roles': {'gw-agent': role}})):
            path = self.config / name
            path.write_text(json.dumps(data), encoding='utf-8')
            path.chmod(0o600)

    def records(self):
        return [json.loads(path.read_bytes())
                for path in self.case.store_root.glob('command-ability-*.json')]

    def delegate(self, *, missing=None):
        def runner(route, request, **kwargs):
            self.original = copy.deepcopy(request)
            self.callback = kwargs.get('command_decision')
            boundary = kwargs['boundary']
            verify = boundary.verify
            prepare = route.prepare_files
            launch = kwargs['on_launch']

            def checked(*args, **options):
                self.events.append('proof')
                self.proof = verify(*args, **options)
                self.proof['network_confined'] = False
                if missing:
                    del self.proof[missing]
                return self.proof

            def prepared(tmp, value):
                self.events.append('prepare')
                self.before_files = self.records()
                prepare(tmp, value)
                self.files.append((Path(tmp) / 'task.json').read_bytes())
                self.main_argv = route.build_argv(
                    request['executable'], dict(request, _route_tmpdir=tmp))

            def launched():
                self.events.append('launch')
                self.launches.append(self.records())
                launch()

            def process(argv, *args):
                self.argv = list(argv)
                try:
                    return base._default_runner(argv, *args)
                finally:
                    process.last_cleanup_status = base._default_runner.last_cleanup_status

            kwargs['on_launch'] = launched
            with patch.object(boundary, 'verify', checked), \
                 patch.object(route, 'prepare_files', prepared):
                return cli.run_route(route, request, runner=process, **kwargs)

        return self.case._delegate(self.target, route_runner=runner)

    def test_checked_proof_recorded_before_permission_and_launch(self):
        self.deploy()
        code, task = self.delegate()
        self.assertEqual(self.events, ['proof', 'prepare', 'launch'])
        self.assertNotIn('allow_commands', self.original['task'])
        self.assertIs(json.loads(self.files[0])['allow_commands'], True)
        [record] = self.before_files
        self.assertEqual(self.launches, [[record]])
        self.assertEqual(record['assignment_id'], task['developer']['assignment_id'])
        self.assertEqual(record['source_sha'], self.case.head)
        expected = selection.probe_boundary(
            'gw-agent', 'local-1', {'confinement': 'place'}, self.proof)
        self.assertEqual(record['evidence'], asdict(expected))
        self.assertEqual(record['ability']['digest'], expected.digest)
        self.assertEqual(record['ability']['decision'], 'on')
        self.assertTrue(record['command_tool'])
        self.assertEqual(code, 0)
        self.case._assert_success_persisted(task, self.target)

    def refused(self, reason, **options):
        code, task = self.delegate(**options)
        self.assertEqual(code, 1)
        self.assertEqual(task['developer']['error_code'], 'DEVELOPER_' + reason)
        self.assertEqual(self.events, ['proof'])
        self.assertEqual(self.files, [])
        self.assertEqual(self.launches, [])
        self.assertNotIn('allow_commands', self.original['task'])

    def test_missing_read_proof_stops_at_gateway_boundary(self):
        self.deploy()
        self.refused('BLOCKED_WRITE_ISOLATION', missing='reads_confined')
        self.assertEqual(self.records(), [])

    def test_open_network_without_acceptance_records_refusal(self):
        self.deploy(accepted=False)
        self.refused('PLACE_CANNOT_CONFINE_COMMANDS')
        [record] = self.records()
        self.assertFalse(record['command_tool'])
        self.assertFalse(record['evidence']['network_confined'])
        self.assertEqual(record['ability']['decision'], 'PLACE_CANNOT_CONFINE_COMMANDS')

    def test_unwritable_decision_stops_before_file_preparation(self):
        self.deploy()
        write = self.case.store._write_sidecar_at

        def unavailable(directory, name, raw, *, code):
            if code == 'COMMAND_RECORD':
                raise OSError
            return write(directory, name, raw, code=code)

        with patch.object(self.case.store, '_write_sidecar_at', unavailable):
            self.refused('COMMAND_RECORD_UNAVAILABLE')
        self.assertEqual(self.records(), [])

    def unchanged(self):
        code, task = self.delegate()
        self.assertEqual(code, 0)
        self.case._assert_success_persisted(task, self.target)
        self.assertIsNone(self.callback)
        self.assertNotIn('allow_commands', self.original['task'])
        self.assertEqual(self.files, [gw_agent._canonical(self.original['task']) + b'\n'])
        self.assertEqual(self.argv, self.main_argv)
        developer = task['developer']
        self.assertNotIn('commands', developer)
        prompt = self.original['prompt'].encode()
        self.assertEqual(developer['context_sha256'], hashlib.sha256(prompt).hexdigest())
        self.assertEqual(developer['input_bytes'], len(prompt))
        self.assertEqual(self.launches, [[]])
        self.assertEqual(self.records(), [])

    def test_legacy_settings(self):
        self.unchanged()

    def test_paired_settings_without_commands(self):
        self.deploy(commands=False)
        self.unchanged()
