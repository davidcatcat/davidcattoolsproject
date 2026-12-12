"""#4139: the command tool of a Claude Developer run on a remote host.

Source: Owner 2026-12-12, #4139 relay c7648178479 decision 2 (Developers may
run commands and tests themselves, tests only on EC2 or GitHub Actions and
never on the Owner's Mac; the PM is told what was run).

No SSH, network, host access or provider process: the Claude runs go through
the injected transports and route runner of test_remote_claude_route_wiring_3718
(as test_developer_run_place_3963 does). Commands and outputs are fixed,
non-secret words only (Owner #763 A).
"""

from __future__ import annotations

import json
import subprocess
import unittest
from unittest import mock

from llmtool import claude_run_commands as commands
from llmtool import task_store
from llmtool import task_submission_cli as cli
from llmtool.developer_routes import RouteError, load_route_config, resolve_route_max_diff_bytes
from llmtool.developer_routes.claude import ClaudeRoute
from llmtool.errors import LLMToolError

from test_claude_several_hosts_3718 import FIRST, SECOND, _first, _run_with_full, _second, _setting
from test_remote_claude_route_wiring_3718 import (
    EFFORT, LOCAL_EXECUTABLE, MODEL, SESSION, STARTED, _DirTransport, _ProcessTransport, _Run,
    _TmpCase, _expected_args, _local_runner, _never, _payload, _remote_setting, setUpModule,
    tearDownModule)

__all__ = ('setUpModule', 'tearDownModule')

FILE_TOOLS_ARGS = ['--tools', 'Read,Edit,Write,Glob,Grep']
COMMAND_TOOL_ARGS = ['--tools', 'Read,Edit,Write,Glob,Grep,Bash', '--allowedTools', 'Bash']
TEST_COMMAND = 'python3 -m unittest discover -s tests'
BUILD_COMMAND = 'make build'
LIST_COMMAND = 'ls -la'
TEST_OUTPUT = 'Ran 3 tests in 0.1s OK'
BUILD_OUTPUT = 'make: no rule to make target build'


def _config(value):
    """The harness route configuration, with ``remote_commands`` set or absent."""
    claude = {'default_model': MODEL, 'allowed_models': [MODEL], 'default_effort': EFFORT,
              'denied_dirs': ['.claude'],
              'max_diff_bytes': resolve_route_max_diff_bytes('claude')}
    if value is not None:
        claude[commands.SETTING_KEY] = value
    return {'routes': {'claude': claude}}


def _with_config(run, value):
    # Entered after the harness's own configuration patch, so this one applies.
    run.patches.append(mock.patch.object(cli, 'load_route_config', return_value=_config(value)))
    return run


def _bash(tool_id, command):
    return {'type': 'assistant', 'message': {'content': [
        {'type': 'tool_use', 'id': tool_id, 'name': 'Bash',
         'input': {'command': command, 'description': 'step'}}]}}


def _bash_result(tool_id, is_error, text):
    return {'type': 'user', 'message': {'content': [
        {'type': 'tool_result', 'tool_use_id': tool_id, 'is_error': is_error,
         'content': text}]}}


def _command_stream():
    """A recorded run: a test run that passed, a build that failed, and a
    listing whose result never came back."""
    events = [
        {'type': 'system', 'subtype': 'init'},
        _bash('toolu_a', TEST_COMMAND), _bash_result('toolu_a', False, TEST_OUTPUT),
        _bash('toolu_b', BUILD_COMMAND), _bash_result('toolu_b', True, BUILD_OUTPUT),
        _bash('toolu_c', LIST_COMMAND),
        {'type': 'result', 'subtype': 'success', 'is_error': False, 'session_id': SESSION,
         'result': 'Changed src.py.', 'usage': {'input_tokens': 3, 'output_tokens': 2},
         'modelUsage': {MODEL: {'outputTokens': 2}}},
    ]
    return b''.join(json.dumps(event).encode('utf-8') + b'\n' for event in events)


class _CommandTransport(_ProcessTransport):
    """The scripted remote CLI run of the harness, with _command_stream()."""

    def __call__(self, argv, script, timeout):
        argv = list(argv)
        if argv[-1] != '-':
            return super().__call__(argv, script, timeout)
        self.runs.append(_payload(script))
        if self.on_run is not None:
            self.on_run()
        out = _command_stream()
        frames = (STARTED + b'B boot-1\nS\n' + b'O %d\n' % len(out) + out + b'E 0\n' +
                  b'X 0\n')
        return subprocess.CompletedProcess(argv, 0, frames, b'')


def _tools(args):
    index = args.index('--tools')
    return args[index:args.index('--permission-mode')]


def _command_args(prompt):
    return ClaudeRoute({'executable': LOCAL_EXECUTABLE}).build_argv(
        LOCAL_EXECUTABLE, {'model': MODEL, 'effort': EFFORT, 'prompt': prompt,
                           commands.REQUEST_KEY: True})[1:]


EXPECTED_COMMANDS = [{'command': TEST_COMMAND, 'end': commands.END_SUCCEEDED},
                     {'command': BUILD_COMMAND, 'end': commands.END_FAILED},
                     {'command': LIST_COMMAND, 'end': commands.END_NO_RESULT}]


class HostRunToolTests(_TmpCase):
    def _host_run(self, value, *, name='a', transport=None):
        run = _Run(self.tmp, name=name, setting=_remote_setting(),
                   dir_transport=_DirTransport(),
                   process_transport=transport or _CommandTransport())
        return _with_config(run, value)

    def test_setting_on_gives_a_host_run_the_command_tool(self):
        run = self._host_run('on')
        self.assertEqual(run.run(), 0)
        args = run.process_transport.runs[0]['args']
        self.assertEqual(_tools(args), COMMAND_TOOL_ARGS)
        self.assertEqual(args, _command_args(args[-1]))
        self.assertEqual(run.developer['state'], 'DEVELOPER_RESPONDED')

    def test_setting_off_absent_or_not_plain_gives_the_file_tools_of_main(self):
        for name, value in (('a', None), ('b', 'off'), ('c', 'yes'), ('d', True)):
            with self.subTest(value=value):
                run = self._host_run(value, name=name)
                self.assertEqual(run.run(), 0)
                args = run.process_transport.runs[0]['args']
                self.assertEqual(_tools(args), FILE_TOOLS_ARGS)
                self.assertEqual(args, _expected_args(args[-1]))
                self.assertNotIn(commands.FIELD, run.developer)

    def test_the_record_lists_each_command_and_its_end_without_output(self):
        run = self._host_run('on')
        self.assertEqual(run.run(), 0)
        developer = run.developer
        self.assertEqual(developer[commands.FIELD], EXPECTED_COMMANDS)
        stored = json.dumps(developer)
        self.assertNotIn(TEST_OUTPUT, stored)
        self.assertNotIn(BUILD_OUTPUT, stored)
        task_store._check_developer_commands(developer)

    def test_a_run_that_started_no_command_records_an_empty_list(self):
        run = self._host_run('on', transport=_ProcessTransport())
        self.assertEqual(run.run(), 0)
        self.assertEqual(run.developer[commands.FIELD], [])

    def test_a_file_outside_the_write_list_is_refused_with_the_code_of_main(self):
        runs = []

        def stray():
            (runs[0].d6 / 'stray.txt').write_bytes(b'stray\n')
        run = self._host_run('on', transport=_CommandTransport(on_run=stray))
        runs.append(run)
        self.assertEqual(run.run(), 1)
        self.assertEqual(_tools(run.process_transport.runs[0]['args']), COMMAND_TOOL_ARGS)
        developer = run.developer
        self.assertEqual(developer['state'], 'BLOCKED')
        self.assertEqual(developer['error_code'], 'CLAUDE_WRITE_SCOPE_VIOLATION')
        self.assertIsNone(developer['artifact'])
        self.assertEqual(developer[commands.FIELD], EXPECTED_COMMANDS)


class MacRunToolTests(_TmpCase):
    def _assert_file_tools(self, requests):
        self.assertEqual(len(requests), 1)
        request = requests[0][0]
        self.assertNotIn(commands.REQUEST_KEY, request)
        args = ClaudeRoute({'executable': LOCAL_EXECUTABLE}).build_argv(
            LOCAL_EXECUTABLE, request)[1:]
        self.assertEqual(_tools(args), FILE_TOOLS_ARGS)
        self.assertEqual(args, _expected_args(request['prompt']))

    def test_a_mac_run_has_the_file_tools_with_the_setting_on_or_off(self):
        for name, value in (('a', 'on'), ('b', 'off')):
            with self.subTest(value=value):
                requests = []
                run = _with_config(_Run(
                    self.tmp, name=name, setting=json.dumps({'route': 'mac'}).encode('utf-8'),
                    route_runner=_local_runner(requests), dir_transport=_never,
                    process_transport=_never), value)
                self.assertEqual(run.run(), 0)
                self._assert_file_tools(requests)
                self.assertNotIn(commands.FIELD, run.developer)

    def test_a_run_sent_to_the_mac_by_full_hosts_has_the_file_tools(self):
        for name, value in (('a', 'on'), ('b', 'off')):
            with self.subTest(value=value):
                requests = []
                run = _with_config(_Run(
                    self.tmp, name=name,
                    setting=_setting(_first(), _second(), full_to_mac='on'),
                    route_runner=_local_runner(requests), dir_transport=_DirTransport(),
                    process_transport=_ProcessTransport()), value)
                self.assertEqual(_run_with_full(run, FIRST, SECOND), 0)
                self._assert_file_tools(requests)
                self.assertNotIn(commands.FIELD, run.developer)


class SettingReaderTests(_TmpCase):
    def _write(self, value):
        routes = load_route_config()['routes']
        claude = dict(routes['claude'], **{commands.SETTING_KEY: value})
        path = self.tmp / 'routes.json'
        path.write_text(json.dumps({'schema_version': 1,
                                    'routes': {'agy': routes['agy'], 'claude': claude}}))
        return path

    def test_the_reader_accepts_only_a_plain_on_or_off(self):
        self.assertTrue(commands.remote_commands_on(load_route_config(self._write('on'))))
        self.assertFalse(commands.remote_commands_on(load_route_config(self._write('off'))))
        for value in ('yes', 'ON', ' on', '', True, 1, None, ['on']):
            with self.subTest(value=value):
                with self.assertRaises(RouteError) as caught:
                    load_route_config(self._write(value))
                self.assertEqual(caught.exception.code, 'ROUTE_CONFIG_INVALID')

    def test_a_configuration_that_cannot_be_read_gives_the_file_tools_only(self):
        self.assertFalse(commands.remote_commands_on(load_route_config()))
        for config in (None, {}, {'routes': None}, {'routes': {'claude': None}},
                       {'routes': {'claude': {commands.SETTING_KEY: True}}}):
            with self.subTest(config=config):
                self.assertFalse(commands.remote_commands_on(config))


class CommandRecordTests(unittest.TestCase):
    def test_the_list_is_bounded(self):
        long_command = 'echo' + ' word' * 80
        events = [_bash('toolu_long', long_command), _bash('toolu_lines', 'make build\nmake test')]
        for index in range(commands.MAX_COMMANDS + 6):
            events.append(_bash('toolu_%d' % index, LIST_COMMAND))
            events.append(_bash_result('toolu_%d' % index, False, TEST_OUTPUT))
        found = commands.collect_commands(events)
        self.assertEqual(len(found), commands.MAX_COMMANDS)
        self.assertEqual(len(found[0]['command']), commands.MAX_COMMAND_CHARS)
        self.assertEqual(found[1], {'command': 'make build make test',
                                    'end': commands.END_NO_RESULT})
        self.assertTrue(commands.valid_commands(found))


class StoreFieldTests(unittest.TestCase):
    def _developer(self, **changes):
        developer = {'provider_profile': 'claude'}
        developer.update(changes)
        return developer

    def test_the_store_accepts_the_bounded_shape_and_a_record_without_it(self):
        self.assertIn(commands.FIELD, task_store._DEVELOPER_OPTIONAL_FIELDS)
        task_store._check_developer_commands(self._developer())
        for value in ([], EXPECTED_COMMANDS,
                      [{'command': commands.WITHHELD, 'end': commands.END_ENDED}],
                      [{'command': LIST_COMMAND, 'end': commands.END_SUCCEEDED}] *
                      commands.MAX_COMMANDS):
            with self.subTest(value=value):
                task_store._check_developer_commands(self._developer(commands=value))

    def test_the_store_refuses_any_other_shape(self):
        item = {'command': LIST_COMMAND, 'end': commands.END_SUCCEEDED}
        bad = (None, {}, 'ls', [None], [{'command': LIST_COMMAND}],
               [dict(item, end='DONE')], [dict(item, command='')],
               [dict(item, command='x' * (commands.MAX_COMMAND_CHARS + 1))],
               [dict(item, command='make\nbuild')], [dict(item, output=TEST_OUTPUT)],
               [item] * (commands.MAX_COMMANDS + 1))
        cases = [self._developer(commands=value) for value in bad]
        cases.append(self._developer(provider_profile='agy', commands=[]))
        for developer in cases:
            with self.subTest(developer=developer):
                with self.assertRaises(LLMToolError) as caught:
                    task_store._check_developer_commands(developer)
                self.assertEqual(caught.exception.task_store_error_code,
                                 commands.COMMANDS_INVALID)


if __name__ == '__main__':
    unittest.main()
