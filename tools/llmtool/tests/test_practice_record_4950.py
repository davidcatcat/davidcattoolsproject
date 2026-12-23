"""#4950: the Developer record can hold two facts about a Claude host run.

Pins: count_not_listed gives the started commands that collect_commands leaves
out of its list and never raises; a real TaskStore keeps both facts, and
refuses every other shape, route and place with a fixed code when a record is
written or read; a record without the facts stays as it was. Nothing writes
the facts yet. Commands are fixed, harmless words (Owner #763 A).
"""

import hashlib
import json
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from llmtool import claude_run_commands as commands
from llmtool import task_store, task_submission_cli, worker_dispatch
from llmtool.errors import LLMToolError

import review_trust_fixture

TASK_ID, RUN_ID = 'a' * 32, 'b' * 32
DECISION = worker_dispatch.PolicyDecision('claude', True, 'OWNER_POLICY_ALLOWED', 'f' * 64)
PRACTICE, NOT_LISTED = commands.PRACTICE_FIELD, commands.NOT_LISTED_FIELD
HOST = {'where': 'HOST', 'position': 1}
FULL = [{'command': 'make build', 'end': 'SUCCEEDED'}] * commands.MAX_COMMANDS


def setUpModule():
    review_trust_fixture.start_module()


def tearDownModule():
    review_trust_fixture.stop_module()


def _use(number):
    return {'type': 'tool_use', 'name': commands.COMMAND_TOOL, 'id': 'call-%d' % number,
            'input': {'command': 'make step-%d' % number}}


def _assistant(*blocks):
    return {'type': 'assistant', 'message': {'content': list(blocks)}}


class CountTests(unittest.TestCase):
    def test_the_list_and_the_number_are_every_started_command(self):
        for started, listed, more in ((0, 0, 0), (64, 64, 0), (65, 64, 1), (200, 64, 136)):
            with self.subTest(started=started):
                events = [_assistant(_use(number)) for number in range(started)]
                self.assertEqual(commands.collect_commands(events), [
                    {'command': 'make step-%d' % number, 'end': commands.END_NO_RESULT}
                    for number in range(listed)])
                self.assertEqual(commands.count_not_listed(events), more)

    def test_a_block_that_is_no_started_command_is_not_counted(self):
        # A command without an id or a text is started all the same, in both.
        bare = {'type': 'tool_use', 'name': commands.COMMAND_TOOL}
        events = [_assistant(*[_use(number) for number in range(63)], bare),
                  None, 'text', [], {}, {'type': 'assistant'},
                  {'type': 'assistant', 'message': 'text'},
                  {'type': 'assistant', 'message': {'content': 'text'}},
                  {'type': 'user', 'message': {'content': [_use(64)]}},
                  _assistant(None, 'text', {'type': 'text'}, dict(_use(65), name='Read'),
                             dict(_use(66), name=['Bash']))]
        self.assertEqual(len(commands.collect_commands(events)), 64)
        self.assertEqual(commands.count_not_listed(events), 0)
        events.append(_assistant(bare))
        self.assertEqual(len(commands.collect_commands(events)), 64)
        self.assertEqual(commands.count_not_listed(events), 1)

    def test_events_of_a_wrong_shape_give_zero(self):
        for events in (None, 7, True, 'text', {}, {'type': 'assistant'}, object()):
            with self.subTest(kind=type(events).__name__):
                self.assertEqual(commands.count_not_listed(events), 0)


class StoreTests(unittest.TestCase):
    """Both facts through a real TaskStore."""

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        goal, criterion = 'Run the bounded task.', 'Record the result.'
        contract = {
            'schema_version': 1, 'contract_version': 1, 'task_id': TASK_ID, 'goal': goal,
            'authorized_scope': ['pm-planning'], 'forbidden_scope': [],
            'criteria': [{'criterion_id': 'result', 'description': criterion,
                          'kind': 'ARTIFACT'}],
            'previous_digest': None}
        binding = vars(task_store.parse_task_contract(json.dumps(contract)).binding(RUN_ID))
        when = '2026-01-01T00:00:00Z'
        record = {
            'schema_version': 2, 'task_id': TASK_ID, 'run_id': RUN_ID,
            'pm_session_id': 'pm-test', 'pm_provider_profile': 'test-provider',
            'pm_provider_type': 'test-provider', 'pm_model': 'test-model',
            'backend_session_semantics': 'EPHEMERAL_SINGLE_CALL',
            'native_session_id': None, 'state': 'PM_RESPONDED',
            'created_at': when, 'updated_at': when,
            'task_contract': contract, 'task_binding': binding, 'request': 'bounded request',
            'request_sha256': hashlib.sha256(b'bounded request').hexdigest(),
            'response': 'PM response', 'usage': None, 'error_code': None, 'developer': None,
            'pm_assignment': {'schema_version': 1, 'route': 'claude', 'risk': 'LOW',
                              'goal': goal, 'acceptance': [criterion]}}
        record['record_sha256'] = task_store._digest(record)
        self.store = task_store.TaskStore(Path(temp.name).resolve() / 'tasks')
        self.store.create(record)
        registration = SimpleNamespace(
            task_id='executor-d6', root='/repo/worktree', common_dir='/repo/.git',
            branch='task-branch', trusted_agent_id='claude', session_ref='session-ref',
            native_session_id=None)
        self.developer = {
            'assignment_id': 'd' * 32, 'selection_source': 'PM',
            'state': 'DEVELOPER_DISPATCHING', 'provider_profile': 'claude',
            'provider_type': 'claude-cli', 'model': 'test-model',
            'backend_session_semantics': 'CLI_REPORTED_SESSION_ID',
            'session_id': 'dev-' + 'e' * 32, 'source_sha': 'f' * 40,
            'source_sha_binding': 'D6_REGISTRY_OBSERVED',
            'read_paths': ['src.py'], 'write_paths': ['src.py'], 'acceptance': [criterion],
            'context_sha256': '1' * 64, 'egress_basis': 'Synthetic test context.',
            'input_bytes': 128, 'max_tokens': None, 'artifact_format': 'unified_diff',
            'artifact': None, 'artifact_sha256': None, 'usage': None, 'error_code': None,
            'execution': None, 'created_at': when,
            'executor_task_id': registration.task_id, 'owner_assignment_ref': None,
            'direct_result_callback': task_submission_cli._direct_result_callback(
                {'task_id': TASK_ID, 'run_id': RUN_ID, 'task_binding': binding},
                registration, 'f' * 40, test_policy='REMOTE_RECEIPT')}
        policy = patch.object(worker_dispatch, 'evaluate', return_value=DECISION)
        policy.start()
        self.addCleanup(policy.stop)

    def save(self, **fields):
        current = self.store.get(TASK_ID)
        self.store.compare_and_update(
            TASK_ID, expected={'developer': current['developer']},
            developer=dict(self.developer, **fields))
        # A new store reads the file itself.
        return task_store.TaskStore(self.store.root).get(TASK_ID)['developer']

    def assert_refused(self, code, call):
        with self.assertRaises(LLMToolError) as caught:
            call()
        self.assertEqual(caught.exception.task_store_error_code, code)

    def test_both_facts_survive_being_stored_and_read_again(self):
        alias = {'where': 'HOST', 'alias': 'build-host'}
        for fields in ({'run_place': HOST, PRACTICE: True},
                       {'run_place': alias, PRACTICE: True},
                       {'commands': FULL, NOT_LISTED: 1},
                       {'run_place': HOST, 'commands': FULL, PRACTICE: True,
                        NOT_LISTED: commands.MAX_NOT_LISTED}):
            with self.subTest(fields=sorted(fields)):
                stored = self.save(**fields)
                self.assertEqual(stored, dict(self.developer, **fields))
                self.assertIs(stored.get(PRACTICE, True), True)

    def test_a_record_without_the_facts_is_as_before(self):
        for fields in ({}, {'run_place': HOST, 'commands': FULL}):
            with self.subTest(fields=sorted(fields)):
                self.assertEqual(self.save(**fields), dict(self.developer, **fields))

    def _refused_records(self):
        """(name, code, Developer fields) of every kind of refusal."""
        for value in (False, None, 1, 'main', [], {'branch': 'main'}):
            yield ('practice value %r' % (value,), commands.PRACTICE_INVALID,
                   {'run_place': HOST, PRACTICE: value})
        yield 'practice without a place', commands.PRACTICE_INVALID, {PRACTICE: True}
        yield ('practice on the Mac', commands.PRACTICE_INVALID,
               {'run_place': {'where': 'MAC'}, PRACTICE: True})
        for value in (0, -1, commands.MAX_NOT_LISTED + 1, True, False, None, 1.0, '1', [1]):
            yield ('number %r' % (value,), commands.NOT_LISTED_INVALID,
                   {'commands': FULL, NOT_LISTED: value})
        yield 'number without a list', commands.NOT_LISTED_INVALID, {NOT_LISTED: 1}
        yield ('number with a list that is not full', commands.NOT_LISTED_INVALID,
               {'commands': FULL[1:], NOT_LISTED: 1})
        yield ('practice on another route', commands.PRACTICE_INVALID,
               {'provider_profile': 'opencode', 'run_place': HOST, PRACTICE: True})
        yield ('number on another route', commands.NOT_LISTED_INVALID,
               {'provider_profile': 'opencode', 'commands': FULL, NOT_LISTED: 1})

    def test_each_other_shape_route_and_place_is_refused_when_written(self):
        for name, code, fields in self._refused_records():
            with self.subTest(name):
                self.assert_refused(code, lambda: self.save(**fields))
        self.assertIsNone(self.store.get(TASK_ID)['developer'])

    def test_each_other_shape_route_and_place_is_refused_when_read(self):
        self.save()
        path = self.store.root / (TASK_ID + '.json')
        good = json.loads(path.read_bytes())
        for name, code, fields in self._refused_records():
            with self.subTest(name):
                record = dict(good, developer=dict(good['developer'], **fields))
                record['record_sha256'] = task_store._digest(record)
                path.write_bytes(task_store._json_bytes(record))
                self.assert_refused(
                    code, lambda: task_store.TaskStore(self.store.root).get(TASK_ID))


if __name__ == '__main__':
    unittest.main()
