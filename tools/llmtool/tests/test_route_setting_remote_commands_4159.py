"""#4159: the remote_commands value in the user's own Claude route setting.

The converter interprets the old command words. A paired deployment requires
a successful sandbox probe before the host may run with the command tool.

No SSH, network, host access or provider process: the Claude runs go through
the injected transports and route runner of test_remote_claude_route_wiring_3718,
as test_claude_host_commands_4139 does. Commands and settings are fixed,
non-secret words only (Owner #763 A).
"""

from __future__ import annotations

import json
import os
import unittest
from unittest import mock

from llmtool import remote_sandbox_evidence, settings_migration
from llmtool import claude_run_commands as commands
from llmtool import remote_route_setting as rrs
from llmtool import task_submission_cli as cli
from llmtool.developer_routes import ClaudeRoute

from test_claude_host_commands_4139 import (
    COMMAND_TOOL_ARGS, FILE_TOOLS_ARGS, _CommandTransport, _command_args, _tools,
    _with_config)
from test_claude_several_hosts_3718 import FIRST, SECOND, _first, _run_with_full, _second
from test_remote_claude_route_wiring_3718 import (
    LOCAL_EXECUTABLE, _DirTransport, _ProcessTransport, _Run, _TmpCase, _expected_args,
    _local_runner, _never, setUpModule, tearDownModule)

__all__ = ('setUpModule', 'tearDownModule')


def _one_host(value):
    setting = {'route': 'remote', 'host_entry': _first()}
    setting[commands.SETTING_KEY] = value
    return json.dumps(setting).encode('utf-8')


def _two_hosts_full_to_mac(value):
    setting = {'route': 'remote', 'host_entries': [_first(), _second()],
               'full_to_mac': 'on', commands.SETTING_KEY: value}
    return json.dumps(setting).encode('utf-8')


def _mac(value):
    return json.dumps({'route': 'mac', commands.SETTING_KEY: value}).encode('utf-8')


class ProvedTransport(_ProcessTransport):
    """The injected host reports the four probe results before spawning."""

    def __call__(self, argv, script, timeout):
        reply = super().__call__(argv, script, timeout)
        if b'\nS\n' in reply.stdout and b'\nP ' not in reply.stdout:
            proof = remote_sandbox_evidence.build_evidence(
                [], writes=True, reads=True, git=True, network=True)
            raw = json.dumps(proof).encode()
            reply.stdout = reply.stdout.replace(
                b'\nS\n', b'\nP %d\n' % len(raw) + raw + b'S\n', 1)
        return reply


class HostRunTests(_TmpCase):
    def _host_run(self, setting_value, config_value, name):
        run = _Run(self.tmp, name=name, setting=_one_host(setting_value),
                   dir_transport=_DirTransport(), process_transport=ProvedTransport())
        run.store._dirfd = lambda: os.open(self.tmp, os.O_RDONLY)
        run.store._write_sidecar_at = mock.Mock()
        return _with_config(run, config_value)

    def test_the_user_setting_on_gives_the_command_tool_without_the_configuration(self):
        run = self._host_run('on', None, 'a')
        self.assertEqual(run.run(), 0)
        args = run.process_transport.runs[0]['args']
        self.assertEqual(_tools(args), COMMAND_TOOL_ARGS)
        self.assertEqual(args, _command_args(args[-1]))
        self.assertEqual(run.developer['state'], 'DEVELOPER_RESPONDED')

    def test_the_user_setting_off_wins_over_the_configuration_on(self):
        run = self._host_run('off', 'on', 'a')
        self.assertEqual(run.run(), 0)
        args = run.process_transport.runs[0]['args']
        self.assertEqual(_tools(args), FILE_TOOLS_ARGS)
        self.assertEqual(args, _expected_args(args[-1]))
        self.assertNotIn(commands.FIELD, run.developer)


class RefusedValueTests(_TmpCase):
    def test_a_value_that_is_not_a_plain_word_refuses_the_whole_setting_before_any_run(self):
        for name, value in (('a', 'yes'), ('b', 'ON'), ('c', True), ('d', None)):
            with self.subTest(value=value):
                run = _with_config(_Run(
                    self.tmp, name=name, setting=_one_host(value), route_runner=_never,
                    dir_transport=_DirTransport(), process_transport=_CommandTransport()),
                    'on')
                self.assertEqual(run.run(), 1)
                developer = run.developer
                self.assertEqual(developer['state'], 'DEVELOPER_UNAVAILABLE')
                self.assertEqual(developer['error_code'], rrs.ROUTE_SETTING_SHAPE_INVALID)
                self.assertIsNone(developer['execution'])
                self.assertEqual(run.dir_transport.ops, [])
                self.assertEqual(run.process_transport.runs, [])
                self.assertNotIn(mock.call('claude'), run.which.call_args_list)
                run.for_platform.assert_not_called()


class MacRunTests(_TmpCase):
    def _assert_file_tools(self, requests):
        self.assertEqual(len(requests), 1)
        request = requests[0][0]
        self.assertNotIn(commands.REQUEST_KEY, request)
        args = ClaudeRoute({'executable': LOCAL_EXECUTABLE}).build_argv(
            LOCAL_EXECUTABLE, request)[1:]
        self.assertEqual(_tools(args), FILE_TOOLS_ARGS)
        self.assertEqual(args, _expected_args(request['prompt']))

    def test_a_setting_with_the_value_and_no_remote_hosts_gives_no_command_tool(self):
        for name, setting_value, config_value in (('a', 'on', None), ('b', 'on', 'on'),
                                                  ('c', 'off', 'on')):
            with self.subTest(setting=setting_value, config=config_value):
                requests = []
                run = _with_config(_Run(
                    self.tmp, name=name, setting=_mac(setting_value),
                    route_runner=_local_runner(requests), dir_transport=_never,
                    process_transport=_never), config_value)
                self.assertEqual(run.run(), 0)
                self._assert_file_tools(requests)
                self.assertNotIn(commands.FIELD, run.developer)

    def test_a_run_full_hosts_send_to_the_mac_has_the_file_tools(self):
        for name, setting_value, config_value in (('a', 'on', None), ('b', 'on', 'on'),
                                                  ('c', 'off', 'on')):
            with self.subTest(setting=setting_value, config=config_value):
                requests = []
                run = _with_config(_Run(
                    self.tmp, name=name, setting=_two_hosts_full_to_mac(setting_value),
                    route_runner=_local_runner(requests), dir_transport=_DirTransport(),
                    process_transport=_ProcessTransport()), config_value)
                self.assertEqual(_run_with_full(run, FIRST, SECOND), 0)
                self._assert_file_tools(requests)
                self.assertNotIn(commands.FIELD, run.developer)


class OpenCodeSettingTests(_TmpCase):
    def test_opencode_uses_the_same_two_words_and_only_on_a_host(self):
        path = self.tmp / 'opencode-route.json'
        for setting, route, enabled in (
                (_one_host('on'), cli.OPENCODE_ROUTE_REMOTE, True),
                (_one_host('off'), cli.OPENCODE_ROUTE_REMOTE, False),
                (_mac('on'), cli.OPENCODE_ROUTE_MAC, False)):
            path.write_bytes(setting)
            value = rrs.read_legacy_route_setting(path, remote_commands=True)
            selected = value['route'].upper()
            refusal = None if value['ok'] else value['code']
            tool = settings_migration.legacy_commands('opencode', value, {})
            self.assertEqual((selected, refusal, tool), (route, None, enabled))
        for setting in (_one_host('yes'), _one_host(True), _mac('ON'), _mac(None)):
            with self.subTest(setting=setting):
                path.write_bytes(setting)
                self.assert_invalid(path)
        # An unknown key is refused the same way on main.
        path.write_bytes(json.dumps({'route': 'mac', 'other': 'on'}).encode('utf-8'))
        self.assert_invalid(path)

    def assert_invalid(self, path):
        value = rrs.read_legacy_route_setting(path, remote_commands=True)
        self.assertEqual((value['ok'], value['route'], value['code']),
                         (False, None, rrs.ROUTE_SETTING_SHAPE_INVALID))


if __name__ == '__main__':
    unittest.main()
