"""#4139: the command action and event-stream tool name of an OpenCode run.

The installed CLI's version 2 settings name the command action ``shell``; the
earlier rule name ``bash`` no longer matches. The event stream is recognised
under the documented tool name and the earlier name, because the documentation
does not say which name a real run carries. Fixed, non-secret text only
(Owner #763 A).
"""

from __future__ import annotations

import json
import unittest

from llmtool import opencode_direct_developer as odd
from llmtool import opencode_run_commands as commands
from llmtool import remote_run_process as rrp

from test_opencode_command_screen_4139 import _commit
from test_opencode_host_commands_4139 import BASH
from test_opencode_several_hosts_4028 import _DONE, _RunCase
import test_remote_opencode_sandbox_3987 as sandbox


DENY_ALL = {'action': '*', 'resource': '*', 'effect': 'deny'}
EARLIER_RULE = {'action': commands.EARLIER_COMMAND_TOOL,
                'resource': '*', 'effect': 'allow'}


def _event(tool, command='make test', code=0):
    return {'type': 'tool_use', 'sessionID': 'ses_Abc123',
            'part': {'tool': tool, 'callID': 'first',
                     'state': {'status': 'completed',
                               'input': {'command': command},
                               'metadata': {'exit': code, 'output': 'build details'},
                               'output': 'test details'}}}


def _line(item):
    return json.dumps(item).encode() + b'\n'


def _rules(*, command_rule=None):
    rules = [DENY_ALL,
             {'action': 'read', 'resource': 'target.txt', 'effect': 'allow'},
             {'action': 'edit', 'resource': 'target.txt', 'effect': 'allow'}]
    if command_rule is not None:
        rules.append(command_rule)
    return rules


class SettingsRuleTests(_RunCase):
    """Acceptance 1: only the documented command rule is added, after deny-all."""

    def setUp(self):
        super().setUp()
        self.head = _commit(self.root)
        self.settings = []

    def _remote(self, **kwargs):
        self.calls.append(kwargs['host_entry']['host'])
        self.settings.append(kwargs['opencode_settings'])
        return _DONE

    def _run(self, **more):
        return super()._run(
            head_sha=self.head, read_paths=['notes.txt', 'src.py'], **more)

    def test_the_given_tool_adds_only_the_documented_rule(self):
        self._run(remote_commands=True)
        rules = self.settings[0]['permissions']
        self.assertEqual(rules[0], DENY_ALL)
        self.assertEqual(rules[-1], BASH)
        self.assertGreater(rules.index(BASH), rules.index(DENY_ALL))
        self.assertNotIn(EARLIER_RULE, rules)
        self.assertEqual(
            self.settings[0]['agents'][odd.AGENT]['permissions'], rules)

    def test_without_the_tool_no_command_rule_is_added(self):
        for name, more in (('absent', {}), ('off', {'remote_commands': False})):
            with self.subTest(setting=name):
                result = self._run(**more)
                self.assertIsNone(result.commands)
                rules = self.settings[-1]['permissions']
                self.assertEqual(rules[0], DENY_ALL)
                self.assertFalse([rule for rule in rules
                                  if rule.get('action') == commands.COMMAND_ACTION])
                self.assertNotIn(BASH, rules)
                self.assertNotIn(EARLIER_RULE, rules)


class CollectorTests(unittest.TestCase):
    """Acceptance 3: the collector reads either stream name and no other tool."""

    def test_either_name_gives_the_same_bounded_item(self):
        expected = [{'command': 'make test', 'end': commands.END_SUCCEEDED}]
        for tool in (commands.COMMAND_TOOL, commands.EARLIER_COMMAND_TOOL):
            with self.subTest(tool=tool):
                self.assertEqual(commands.collect_commands([_event(tool)]), expected)

    def test_another_tool_gives_no_item(self):
        self.assertEqual(commands.collect_commands([_event('read')]), [])


class HostRuleTests(sandbox._OpenCodeCase):
    """Acceptance 2 and 3: the host marks a run by that rule, then keeps either name."""

    def _output(self, item):
        self.cli = sandbox._make_cli(
            self.cli.parent, self.marker, output=_line(item))

    def test_the_host_marks_the_run_exactly_by_the_documented_rule(self):
        for name, rule, marked in (
                ('documented', BASH, True),
                ('earlier', EARLIER_RULE, False),
                ('absent', None, False)):
            with self.subTest(rule=name):
                event = _event(commands.COMMAND_TOOL)
                self.settings = {'model': 'opencode/test-free',
                                 'permissions': _rules(command_rule=rule)}
                self._output(event)
                _, code, out, _, _ = self._run()
                self.assertEqual(code, 0)
                if marked:
                    self.assertNotIn(b'build details', out)
                    self.assertNotIn(b'test details', out)
                    self.assertEqual(commands.collect_commands([json.loads(out)]),
                                     [{'command': 'make test',
                                       'end': commands.END_SUCCEEDED}])
                else:
                    self.assertEqual(out, _line(event))

    def test_both_stream_names_give_the_same_kept_evidence(self):
        self.settings = {'model': 'opencode/test-free',
                         'permissions': _rules(command_rule=BASH)}
        kept = {}
        for tool in (commands.COMMAND_TOOL, commands.EARLIER_COMMAND_TOOL):
            with self.subTest(tool=tool):
                self._output(_event(tool))
                _, code, out, _, _ = self._run()
                self.assertEqual(code, 0)
                self.assertNotIn(b'build details', out)
                self.assertNotIn(b'test details', out)
                self.assertEqual(commands.collect_commands([json.loads(out)]),
                                 [{'command': 'make test',
                                   'end': commands.END_SUCCEEDED}])
                kept[tool] = out
        self.assertEqual(kept[commands.COMMAND_TOOL],
                         kept[commands.EARLIER_COMMAND_TOOL])

    def test_another_tool_is_not_command_evidence(self):
        event = _event('read')
        self.settings = {'model': 'opencode/test-free',
                         'permissions': _rules(command_rule=BASH)}
        self._output(event)
        _, code, out, _, _ = self._run()
        self.assertEqual(code, 0)
        self.assertEqual(out, _line(event))
        self.assertEqual(commands.collect_commands([json.loads(out)]), [])


class HostRuleUnitTests(unittest.TestCase):
    """The host-side rule reader, loaded from the script text."""

    @classmethod
    def setUpClass(cls):
        namespace = {'__name__': 'llmtool_command_name_4139'}
        exec(compile(rrp._REMOTE_SCRIPT_TEMPLATE, '<host-script>', 'exec'), namespace)
        cls.allowed = staticmethod(namespace['_opencode_commands_allowed'])

    def test_only_a_rule_after_the_last_deny_all_counts(self):
        self.assertTrue(self.allowed({'permissions': _rules(command_rule=BASH)}))
        self.assertFalse(self.allowed({'permissions': _rules()}))
        self.assertFalse(self.allowed({'permissions': _rules(command_rule=EARLIER_RULE)}))
        # A rule before the last deny-all is not a grant.
        self.assertFalse(self.allowed({'permissions': [
            BASH, DENY_ALL]}))
        self.assertFalse(self.allowed(None))


if __name__ == '__main__':
    unittest.main()
