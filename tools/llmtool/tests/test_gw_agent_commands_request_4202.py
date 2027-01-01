"""#4202: the optional command-tool value on a gw-agent task request.

Pins: the task file field, the scope digest against samples recorded from
released gateway 0.2.1, the audit tools a run accepts, the bounded command
records, session resume across the value, and refusal of a value that is
not a plain bool.
"""

import hashlib
import json
import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

from llmtool.developer_routes import GwAgentRoute, RouteError
from llmtool.developer_routes import gw_agent
from llmtool.developer_routes.gw_agent import (
    _AUDIT_TOOLS,
    _last_tool_failure,
    _scope_digest,
    open_session_home,
    write_session_binding,
)
from llmtool.gw_agent_callsite import SessionCallSite
from llmtool.gw_agent_wiring import WiringRefused

HEAD = 'c' * 40
# Scope digests recorded from released gateway 0.2.1 for CommandsRequestTests.task().
_GATEWAY_0_2_1_DIGEST_WITHOUT_COMMANDS = (
    '26b93e8cb3d397b1aea20c97cf925789b6710c47e5bd58fb1c1b02095eea0b71'
)
_GATEWAY_0_2_1_DIGEST_WITH_COMMANDS = (
    '50e9f86780f91485df64df0f0f8148a9ac6e68ce79e09278649bee8654f100d5'
)


def _main_digest(task):
    """The digest exactly as main computed it: no command field at all."""
    scope = {'read_paths': sorted(set(task['read_paths'])),
             'write_paths': sorted(set(task['write_paths'])),
             'egress_basis': task['egress_basis'], 'data_class': task['data_class'],
             'budgets': dict(sorted(task['budgets'].items()))}
    return hashlib.sha256(json.dumps(scope, ensure_ascii=False, sort_keys=True,
                                     separators=(',', ':')).encode('utf-8')).hexdigest()


class CommandsRequestTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name)
        self.root = self.base / 'repo'
        self.root.mkdir()
        home = mock.patch.dict(os.environ, {'HOME': str(self.base)})
        home.start()
        self.addCleanup(home.stop)
        os.environ.pop('XDG_CONFIG_HOME', None)
        os.environ.pop('XDG_STATE_HOME', None)
        for patch in (mock.patch.object(gw_agent, '_gateway_credential_config', return_value={}),
                      mock.patch.object(gw_agent.llm_config, 'api_' + 'key', return_value=None)):
            patch.start()
            self.addCleanup(patch.stop)
        package = self.base / 'gateway-package'
        package.mkdir(mode=0o700)
        (package / 'api_agent_gateway').mkdir(mode=0o700)
        self.route = GwAgentRoute({
            'package_path': str(package), 'profile_name': 'fake',
            'profile': {'adapter': 'openai-chat-tools', 'base_url': 'http://127.0.0.1:9/v1',
                        'model': 'fake-model', 'auth_env': None,
                        'context_cap_tokens': 10000, 'max_output_tokens': 1000,
                        'allowed_data_classes': ['synthetic']},
            'default_model': 'fake-model', 'default_effort': 'low',
            'authorization_ref': 'pm-task-ref', 'allowed_data_classes': ['synthetic'],
        })

    def task(self, **extra):
        return dict({'schema_version': 1, 'task_id': 'task-001', 'source_sha': HEAD,
                     'goal': 'Edit one file', 'acceptance': ['source changes'],
                     'read_paths': ['source.py'], 'write_paths': ['source.py'],
                     'egress_basis': 'authorized-task-ref', 'data_class': 'synthetic',
                     'budgets': {'max_turns': 4, 'max_input_tokens': 10000,
                                 'max_output_tokens': 1000, 'max_wall_seconds': 60,
                                 'max_tool_result_bytes': 4096, 'max_sent_bytes': 100000},
                     'findings': []}, **extra)

    def request(self, **extra):
        return {'root': str(self.root), 'model': 'fake-model', 'effort': 'low',
                'expected_branch': 'main', 'expected_head': HEAD,
                'write_paths': ['source.py'], 'executable': sys.executable,
                'task': self.task(**extra)}

    def written(self, **extra):
        """Validate a request and return the bytes of the files the route writes."""
        request = self.route.validate_request(self.request(**extra))
        with tempfile.TemporaryDirectory() as tmpdir:
            self.route.prepare_files(tmpdir, request)
            task_bytes = (Path(tmpdir) / 'task.json').read_bytes()
            auth = json.loads((Path(tmpdir) / 'authorization.json').read_bytes())
        auth.pop('checked_at')
        return task_bytes, auth

    def result(self, **extra):
        return dict({'schema_version': 1, 'status': 'DONE', 'code': None,
                     'run_id': 'a' * 24, 'session_id': None, 'task_id': 'task-001',
                     'changed_paths': [], 'summary': 'done', 'served_model': 'fake-model',
                     'usage': {}, 'turns': 1, 'budget_used': {}, 'audit_sha256': 'b' * 64},
                    **extra)

    def test_yes_writes_field_and_binds_gateway_digest(self):
        task_bytes, auth = self.written(allow_commands=True)
        task = json.loads(task_bytes)
        self.assertIs(task['allow_commands'], True)
        self.assertEqual(auth['scope_digest'], _GATEWAY_0_2_1_DIGEST_WITH_COMMANDS)
        self.assertEqual(_scope_digest(self.task(allow_commands=True)),
                         _GATEWAY_0_2_1_DIGEST_WITH_COMMANDS)
        self.assertNotEqual(auth['scope_digest'], _main_digest(task))

    def test_absent_or_no_keeps_main_files_and_digest(self):
        absent_bytes, absent_auth = self.written()
        no_bytes, no_auth = self.written(allow_commands=False)
        self.assertEqual(no_bytes, absent_bytes)
        self.assertEqual(no_auth, absent_auth)
        task = json.loads(absent_bytes)
        self.assertNotIn('allow_commands', task)
        self.assertEqual(absent_auth['scope_digest'], _main_digest(task))
        self.assertEqual(absent_auth['scope_digest'], _GATEWAY_0_2_1_DIGEST_WITHOUT_COMMANDS)
        self.assertEqual(_scope_digest(self.task(allow_commands=False)), _main_digest(task))

    def test_not_a_plain_bool_is_refused_as_bad_request(self):
        for value in ('yes', 'true', 1, 0, None, [True]):
            with self.subTest(value=value), self.assertRaises(RouteError) as caught:
                self.route.validate_request(self.request(allow_commands=value))
            self.assertEqual(caught.exception.code, 'GW_AGENT_REQUEST_INVALID')

    def test_audit_admits_command_tool_only_for_a_command_run(self):
        lines = [json.dumps({'type': 'tool', 'tool': 'read_file', 'ok': False,
                             'code': 'NOT_FOUND'}).encode(),
                 json.dumps({'type': 'tool', 'tool': 'run_command', 'ok': False,
                             'code': 'COMMAND_FAILED'}).encode()]
        self.assertEqual(_last_tool_failure(lines, True), 'RUN_COMMAND_COMMAND_FAILED')
        self.assertEqual(_last_tool_failure(lines), 'READ_FILE_NOT_FOUND')
        self.assertEqual(_last_tool_failure(lines, False), 'READ_FILE_NOT_FOUND')
        # The shared list stays main's, so read-scope advice is unchanged.
        self.assertEqual(_AUDIT_TOOLS,
                         frozenset({'list_dir', 'read_file', 'grep', 'apply_edit', 'finish'}))
        for extra, expected in (({'allow_commands': True}, True), ({}, False),
                                ({'allow_commands': False}, False)):
            self.route.validate_request(self.request(**extra))
            self.assertIs(self.route._allow_commands, expected)

    def test_reported_commands_are_bounded_fixed_shape_records(self):
        self.route.validate_request(self.request(allow_commands=True))
        commands = ['echo one', 'x' * 300] + ['true'] * 64
        self.route._result = self.result(commands=commands)
        parsed = self.route.parse_output(b'', b'', '')
        records = parsed['commands']
        self.assertEqual(len(records), gw_agent._MAX_COMMAND_RECORDS)
        self.assertEqual(parsed['commands_omitted'], 2)
        self.assertEqual(records[0], {'command': 'echo one', 'truncated': False})
        self.assertEqual(records[1], {'command': 'x' * 256, 'truncated': True})
        self.assertTrue(all(set(r) == {'command', 'truncated'} for r in records))

        for bad in (None, 'echo one', [1], ['ok', None]):
            self.route._result = self.result(commands=bad)
            if bad is None:
                self.route._result.pop('commands')
            with self.subTest(commands=bad), self.assertRaises(RouteError) as caught:
                self.route.parse_output(b'', b'', '')
            self.assertEqual(caught.exception.code, 'GW_AGENT_OUTPUT_INVALID')

    def test_without_value_result_is_main_shape(self):
        for extra in ({}, {'allow_commands': False}):
            self.route.validate_request(self.request(**extra))
            self.route._result = self.result(commands=['echo one'])
            parsed = self.route.parse_output(b'', b'', '')
            self.assertEqual(set(parsed),
                             {'status', 'summary', 'session_id', 'usage', 'changed_paths'})

    def test_session_cannot_be_resumed_across_the_value(self):
        store_root = self.base / 'store' / 'task-store'
        store_root.parent.mkdir(mode=0o700)
        cases = (('exec-a', {}, {'allow_commands': True}),
                 ('exec-b', {'allow_commands': True}, {}),
                 ('exec-c', {'allow_commands': True}, {'allow_commands': False}))
        for executor, first, repair in cases:
            with self.subTest(first=first, repair=repair):
                home = open_session_home(store_root, executor)
                write_session_binding(home, root_task_id='task-001', executor_task_id=executor,
                                      session_id='0' * 32, data_class='synthetic',
                                      scope_digest=_scope_digest(self.task(**first)))
                with SessionCallSite(store_root, executor_task_id=executor, task_id='task-001',
                                     repair_excerpt='fix', data_class='synthetic') as site:
                    site.check_scope(self.task(**first))
                    with self.assertRaises(WiringRefused) as caught:
                        site.check_scope(self.task(**repair))
                self.assertEqual(caught.exception.code, 'DEVELOPER_GW_AGENT_SESSION_UNAVAILABLE')


if __name__ == '__main__':
    unittest.main()
