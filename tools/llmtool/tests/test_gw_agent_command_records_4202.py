"""#4202: home LLM (gw-agent) command records on the Developer record.

Pins: a run that had commands on keeps its command records on its Developer
record in the home LLM shape, a command text the screen flags kept as the
withheld value; the store refuses any other shape for a home LLM record; a run
without commands (every run on main) sends the gateway no commands value and
stores no command records; Claude and OpenCode records are checked as on main.

The sensitive screen is injected (Owner #763 A): no credential-shaped text.
"""

import copy
import hashlib
import json
import os
import shutil
import sys
import tempfile
import unittest
from argparse import Namespace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from llmtool import claude_run_commands, task_completion, task_store
from llmtool import task_submission_cli, worker_dispatch
from llmtool.developer_routes import GwAgentRoute, load_route_config
from llmtool.errors import LLMToolError

import _chain_gate_fixture
import review_trust_fixture

WITHHELD = claude_run_commands.WITHHELD
# The injected screen flags exactly this command text.
FLAGGED = 'echo flagged-by-injected-screen'
TASK_ID, RUN_ID = 'a' * 32, 'b' * 32
DECISION = worker_dispatch.PolicyDecision('gw-agent', True, 'OWNER_POLICY_ALLOWED', 'f' * 64)


def setUpModule():
    review_trust_fixture.start_module()


def tearDownModule():
    review_trust_fixture.stop_module()


def _injected_screen(text):
    return FLAGGED in text


class StoreShapeTests(unittest.TestCase):
    """The store's check of developer.commands, through a real TaskStore."""

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        contract_data = {
            'schema_version': 1, 'contract_version': 1, 'task_id': TASK_ID,
            'goal': 'Run the bounded gw-agent task.', 'authorized_scope': ['pm-planning'],
            'forbidden_scope': [], 'criteria': [{'criterion_id': 'result',
                'description': 'Record the result.', 'kind': 'ARTIFACT'}],
            'previous_digest': None,
        }
        binding = vars(task_store.parse_task_contract(json.dumps(contract_data)).binding(RUN_ID))
        record = {
            'schema_version': 2, 'task_id': TASK_ID, 'run_id': RUN_ID,
            'pm_session_id': 'pm-test', 'pm_provider_profile': 'test-provider',
            'pm_provider_type': 'test-provider', 'pm_model': 'test-model',
            'backend_session_semantics': 'EPHEMERAL_SINGLE_CALL',
            'native_session_id': None, 'state': 'PM_RESPONDED',
            'created_at': '2026-01-01T00:00:00Z', 'updated_at': '2026-01-01T00:00:00Z',
            'task_contract': contract_data, 'task_binding': binding,
            'request': 'bounded request',
            'request_sha256': hashlib.sha256(b'bounded request').hexdigest(),
            'response': 'PM response', 'usage': None, 'error_code': None, 'developer': None,
            'pm_assignment': {'schema_version': 1, 'route': 'gw-agent', 'risk': 'LOW',
                              'goal': 'Run the bounded gw-agent task.',
                              'acceptance': ['Record the result.']},
        }
        record['record_sha256'] = task_store._digest(record)
        self.store = task_store.TaskStore(Path(temp.name).resolve() / 'tasks')
        self.store.create(record)
        registration = SimpleNamespace(task_id='executor-d6', root='/repo/worktree',
            common_dir='/repo/.git', branch='task-branch', trusted_agent_id='codex',
            session_ref='session-ref', native_session_id=None)
        self.developer = {
            'assignment_id': 'd' * 32, 'selection_source': 'PM',
            'state': 'DEVELOPER_DISPATCHING', 'provider_profile': 'gw-agent',
            'provider_type': 'gw-agent-cli', 'model': 'qwen-agent-default',
            'backend_session_semantics': 'CLI_REPORTED_SESSION_ID',
            'session_id': 'dev-' + 'e' * 32, 'source_sha': 'f' * 40,
            'source_sha_binding': 'D6_REGISTRY_OBSERVED',
            'read_paths': ['src.py'], 'write_paths': ['src.py'],
            'acceptance': ['Record the result.'], 'context_sha256': '1' * 64,
            'egress_basis': 'Synthetic test context.', 'input_bytes': 128,
            'max_tokens': None, 'artifact_format': 'unified_diff',
            'artifact': None, 'artifact_sha256': None, 'usage': None,
            'error_code': None, 'execution': None, 'created_at': '2026-01-01T00:00:00Z',
            'direct_result_callback': task_submission_cli._direct_result_callback(
                {'task_id': TASK_ID, 'run_id': RUN_ID, 'task_binding': binding},
                registration, 'f' * 40, test_policy='REMOTE_RECEIPT'),
        }
        for patcher in (patch.object(worker_dispatch, 'evaluate', return_value=DECISION),
                        patch.object(task_store, '_emitted_sensitive',
                                     side_effect=_injected_screen)):
            patcher.start()
            self.addCleanup(patcher.stop)

    def save(self, commands):
        developer = dict(self.developer, commands=commands)
        current = self.store.get(TASK_ID)
        return self.store.compare_and_update(
            TASK_ID, expected={'developer': current['developer']}, developer=developer)

    def test_home_llm_records_are_kept_with_withheld_text(self):
        records = [{'command': 'python3 -m unittest', 'truncated': False},
                   {'command': 'x' * 256, 'truncated': True},
                   {'command': WITHHELD, 'truncated': False}]
        saved = self.save(records)
        self.assertEqual(saved['developer']['commands'], records)
        self.assertEqual(self.store.get(TASK_ID)['developer']['commands'], records)
        self.assertEqual(self.save([])['developer']['commands'], [])

    def test_home_llm_records_of_another_shape_are_refused(self):
        good = {'command': 'true', 'truncated': False}
        cases = {
            'unknown key': [dict(good, end='SUCCEEDED')],
            'missing key': [{'command': 'true'}],
            'claude shape': [{'command': 'true', 'end': 'SUCCEEDED'}],
            'truncated not bool': [dict(good, truncated=1)],
            'command not str': [dict(good, command=7)],
            'not a list': good,
            'too many items': [good] * (claude_run_commands.MAX_COMMANDS + 1),
            'over-long text': [dict(good, command='x' * 257)],
            'empty text': [dict(good, command='')],
            'unprintable text': [dict(good, command='a\nb')],
            'flagged text kept': [dict(good, command=FLAGGED)],
        }
        for name, value in cases.items():
            with self.subTest(name), self.assertRaises(LLMToolError) as caught:
                self.save(value)
            self.assertIn(claude_run_commands.COMMANDS_INVALID, str(caught.exception))
        self.assertNotIn('commands', self.store.get(TASK_ID)['developer'] or {})

    def test_claude_and_opencode_checks_are_unchanged(self):
        claude_shape = [{'command': 'python3 -m unittest', 'end': 'SUCCEEDED'}]
        gw_shape = [{'command': 'python3 -m unittest', 'truncated': False}]
        check = task_store._check_developer_commands
        for profile in ('claude', 'opencode'):
            with self.subTest(profile=profile):
                check({'provider_profile': profile, 'commands': claude_shape})
                check({'provider_profile': profile, 'commands': []})
                for bad in (gw_shape, [{'command': 'true', 'end': 'OTHER'}],
                            [{'command': FLAGGED, 'end': 'FAILED'}]):
                    with patch('llmtool.test_output_excerpts._emitted_sensitive',
                               side_effect=_injected_screen), \
                            self.assertRaises(LLMToolError):
                        check({'provider_profile': profile, 'commands': bad})
        for profile in ('codex', 'agy', 'company-gw'):
            with self.subTest(profile=profile), self.assertRaises(LLMToolError):
                check({'provider_profile': profile, 'commands': gw_shape})
        check({'provider_profile': 'gw-agent'})


class DelegateCommandRecordTests(unittest.TestCase):
    """The home LLM delegate, with the route's run injected."""

    def setUp(self):
        not_delivered = patch.object(task_submission_cli.skill_ledger, 'record_not_delivered')
        not_delivered.start()
        self.addCleanup(not_delivered.stop)
        _chain_gate_fixture.pass_through_chain_gate(self)

    def delegate(self, commands_on, gateway_commands):
        """Run the delegate once; return (stored developer, what the run saw)."""
        task = {'schema_version': 2, 'task_id': TASK_ID, 'run_id': RUN_ID,
                'state': 'PM_RESPONDED', 'response': 'PM response', 'request': 'bounded task',
                'task_binding': {'contract_digest': 'c' * 64},
                'pm_assignment': {'route': 'gw-agent', 'risk': 'LOW', 'goal': 'goal',
                                  'acceptance': ['record result']},
                'developer': None, 'completion': None}

        class Store:
            def __init__(self):
                self._temp = tempfile.TemporaryDirectory(prefix='gw-agent-store-')
                self.root = Path(self._temp.name) / 'tasks'
                self.value = copy.deepcopy(task)

            def get(self, _task_id):
                return copy.deepcopy(self.value)

            def compare_and_update(self, _task_id, *, expected, **updates):
                for key, value in expected.items():
                    if self.value.get(key) != value:
                        raise task_store.TaskStoreConflict('expected value changed')
                if type(updates.get('developer')) is dict:
                    task_store._check_developer_commands(updates['developer'])
                self.value.update(copy.deepcopy(updates))
                return copy.deepcopy(self.value)

            def d6_bind_compare_and_update(self, task_id, *, executor_task_id,
                                           expected, **updates):
                return self.compare_and_update(task_id, expected=expected, **updates)

        registration = SimpleNamespace(task_id='executor-d6', root=str(Path.cwd()),
            common_dir='/repo/.git', branch='task-branch', trusted_agent_id='codex',
            session_ref='session-ref', native_session_id=None)
        snapshot = SimpleNamespace(head='d' * 40, root=str(Path.cwd()),
            common_dir='/repo/.git', branch='task-branch')
        args = Namespace(task_id=TASK_ID, mode='direct', context_stdin=False,
            data_class='SYNTHETIC', egress_basis='Synthetic test context.',
            acceptance=['record result'], selection_source='PM', executor_task='executor-d6',
            read_path=['src.py'], write_path=['src.py'])
        store = Store()
        self.addCleanup(store._temp.cleanup)
        package = Path(tempfile.mkdtemp(prefix='gw-agent-gateway-'))
        self.addCleanup(shutil.rmtree, package, True)
        (package / 'api_agent_gateway').mkdir()
        (package / 'api_agent_gateway' / '__init__.py').write_text('', encoding='utf-8')
        home = Path(tempfile.mkdtemp(prefix='gw-agent-config-'))
        self.addCleanup(shutil.rmtree, home, True)
        profile = dict(load_route_config()['routes']['gw-agent']['profile'])
        profile.pop('data_class_map', None)
        result = SimpleNamespace(model='qwen-authorized', usage={
            'prompt_tokens': 1, 'completion_tokens': 2, 'total_tokens': 3},
            session_id='provider-session', exit_code=0, stdout_sha256='f' * 64,
            elapsed_ms=10, cleanup_status='CLEAN')
        seen = {}

        def make_route(config):
            config['package_path'] = str(package)
            return GwAgentRoute(config)

        def run_route(route, request, *, gate, **_kwargs):
            self.assertIs(gate(), DECISION)
            seen['task'] = copy.deepcopy(request['task'])
            sent = dict(request, task=dict(request['task']))
            if commands_on:
                # What the next pieces will set; nothing on main sets it.
                sent['task']['allow_commands'] = True
            route.validate_request(sent)
            with tempfile.TemporaryDirectory() as temp:
                with patch.object(route, '_load_credential', return_value=None):
                    route._prepare_files(temp, sent)
                seen['task_file'] = json.loads((Path(temp) / 'task.json').read_text())
            route._result = {
                'schema_version': 1, 'status': 'DONE', 'code': None, 'run_id': 'a' * 24,
                'session_id': None, 'task_id': sent['task']['task_id'],
                'changed_paths': ['src.py'], 'summary': 'done',
                'served_model': 'qwen-authorized', 'usage': {}, 'turns': 1,
                'budget_used': {}, 'audit_sha256': 'e' * 64, 'commands': gateway_commands}
            route.parse_output(b'', b'', '')
            route.audit_copy_path = '/tmp/gw-agent-audit'
            return result

        route_config = {'routes': {'gw-agent': {
            'allowed_data_classes': ['synthetic', 'public_repo'], 'profile': profile,
            'profile_name': 'llmtool-direct', 'authorization_ref': 'pm-task-ref',
            'default_model': 'qwen-agent-default',
            'allowed_models': ['qwen-agent-default', 'qwen-authorized'],
            'default_effort': 'low',
            'budgets': {'max_turns': 512, 'max_input_tokens': 262144,
                        'max_output_tokens': 65536, 'max_wall_seconds': 1800,
                        'max_tool_result_bytes': 262144, 'max_sent_bytes': 16777216}}}}
        patches = (
            patch.object(task_completion, 'validate_task_binding'),
            patch.object(task_completion, 'bind_executor_task',
                         return_value=(registration, snapshot)),
            patch.object(task_submission_cli, '_delegate_d6_binding',
                         return_value=(registration, snapshot)),
            patch.object(task_submission_cli, '_assignment_paths',
                         return_value=(['src.py'], ['src.py'])),
            patch.object(task_submission_cli, '_remote_receipt_test_policy',
                         return_value='REMOTE_RECEIPT'),
            patch.object(task_submission_cli, '_direct_result_callback', return_value={}),
            patch.object(task_submission_cli, 'load_route_config', return_value=route_config),
            patch.dict(os.environ, {'HOME': str(home)}),
            patch.object(task_submission_cli, '_gw_agent_endpoint', return_value=({
                'type': 'openai-compatible', 'model': 'qwen-authorized',
                'base_url': 'http://10.20.30.40:8080'}, {'max_tokens': 49152})),
            patch.object(worker_dispatch, 'authorize_dispatch'),
            patch.object(worker_dispatch, 'evaluate', return_value=DECISION),
            patch.object(task_submission_cli, 'GwAgentRoute', side_effect=make_route),
            patch.object(task_submission_cli, 'for_platform', return_value=object()),
            patch.object(task_submission_cli, 'capture_snapshot'),
            patch.object(task_submission_cli, 'cleanup_audit_copies'),
            patch.object(task_completion, 'read_d6_registration', return_value=registration),
            patch.object(task_completion, 'collect_git_snapshot', return_value=snapshot),
            patch.object(task_completion, '_worktree_diff', return_value=(['src.py'], b'diff')),
            patch.object(task_submission_cli, 'run_task_direct_result_event', return_value=0),
            patch.object(task_submission_cli, '_task_view', return_value={}),
            patch.object(claude_run_commands, 'command_withheld', side_effect=_injected_screen),
            patch.object(task_store, '_emitted_sensitive', side_effect=_injected_screen),
        )
        for patcher in patches:
            patcher.start()
        try:
            os.environ.pop('XDG_CONFIG_HOME', None)
            os.environ.pop('XDG_STATE_HOME', None)
            status = task_submission_cli.run_task_gw_agent_delegate(
                args, store=store, route_runner=run_route)
        finally:
            for patcher in reversed(patches):
                patcher.stop()
        self.assertEqual(status, 0)
        developer = store.value['developer']
        self.assertEqual(developer['state'], 'DEVELOPER_RESPONDED')
        return developer, seen

    def test_commands_on_run_stores_bounded_records_with_flagged_text_withheld(self):
        developer, seen = self.delegate(True, ['python3 -m unittest', FLAGGED,
                                               'y' * 300, ''])
        self.assertIs(seen['task_file']['allow_commands'], True)
        self.assertEqual(developer['commands'], [
            {'command': 'python3 -m unittest', 'truncated': False},
            {'command': WITHHELD, 'truncated': False},
            {'command': 'y' * 256, 'truncated': True},
            {'command': claude_run_commands.NO_COMMAND, 'truncated': False}])
        self.assertNotIn(FLAGGED, json.dumps(developer))

    def test_run_without_commands_sends_and_stores_as_main(self):
        developer, seen = self.delegate(False, ['python3 -m unittest'])
        self.assertNotIn('allow_commands', seen['task'])
        self.assertNotIn('allow_commands', seen['task_file'])
        self.assertNotIn('commands', developer)


if __name__ == '__main__':
    unittest.main()
