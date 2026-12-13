"""#3987: the OpenCode route setting may send a run to the Mac when no host is free.

No SSH, network, host access or real OpenCode process: a full host is a real
place lock in a temporary lock directory, every other host answer is a fixed
remote run result, and the Mac's CLI is a small script in the temporary
directory. Fixed, non-secret values only (Owner #763 A).
"""

from __future__ import annotations

import dataclasses
import json
import unittest
from unittest.mock import patch

from llmtool import opencode_direct_developer as odd
from llmtool import remote_developer_run as rdr
from llmtool import remote_route_setting as rrs
from llmtool import task_submission_cli as submission_cli
from llmtool.developer_routes import claude as claude_route

from test_opencode_remote_route_3987 import _Dispatch
from test_opencode_route_wiring import _result
from test_opencode_several_hosts_4028 import (
    _DONE, _FIRST, _SECOND, _UNREACHABLE, _RunCase, _TempCase, _entry, _several)

_ONE = {'route': 'remote', 'host_entry': _entry(_FIRST)}
_FORMS = (_ONE, _several(_entry(_FIRST), _entry(_SECOND)))
_EVENTS = (
    {'type': 'text', 'sessionID': 'ses_Abc123', 'part': {'text': 'Done.'}},
    {'type': 'step_finish', 'sessionID': 'ses_Abc123',
     'part': {'tokens': {'input': 1, 'output': 1}}},
)


class SettingTests(_TempCase):
    def _path(self, value):
        path = self.tmp / 'route.json'
        path.write_text(json.dumps(value), encoding='utf-8')
        return path

    def test_on_and_off_are_accepted_in_both_forms(self):
        for form in _FORMS:
            for word, on in (('on', True), ('off', False)):
                with self.subTest(form=sorted(form), word=word):
                    route, _, refusal, full_to_mac = submission_cli._opencode_route_selection(
                        self._path({**form, 'full_to_mac': word}))
                    self.assertEqual((route, refusal, full_to_mac),
                                     (submission_cli.OPENCODE_ROUTE_REMOTE, None, on))

    def test_any_other_value_refuses_the_whole_setting(self):
        for form in _FORMS:
            for bad in (True, False, None, 1, 'ON', 'yes', '', ['on'], {'on': 'on'}):
                with self.subTest(form=sorted(form), bad=bad):
                    self.assertEqual(
                        submission_cli.select_opencode_route(
                            self._path({**form, 'full_to_mac': bad})),
                        (submission_cli.OPENCODE_ROUTE_REFUSED, None,
                         rrs.ROUTE_SETTING_SHAPE_INVALID))

    def test_the_claude_route_refuses_the_value(self):
        for word in ('on', 'off'):
            with self.subTest(word=word):
                self.assertEqual(
                    claude_route.select_claude_route(
                        self._path({**_ONE, 'full_to_mac': word})),
                    (claude_route.CLAUDE_ROUTE_REFUSED, None,
                     rrs.ROUTE_SETTING_SHAPE_INVALID))


class RunTests(_RunCase):
    def _mac_cli(self, exit_code=0):
        """A Mac CLI that reads its prompt and answers fixed events."""
        path = self.tmp / 'opencode'
        lines = ['#!/bin/sh', 'cat >/dev/null']
        lines += [f"printf '%s\\n' '{json.dumps(event)}'" for event in _EVENTS]
        path.write_text('\n'.join([*lines, f'exit {exit_code}', '']), encoding='utf-8')
        path.chmod(0o755)
        return str(path)

    def _run_on_mac(self, exit_code=0, **more):
        with patch.object(odd, '_version', return_value='opencode v2.0.32'):
            return self._run(full_to_mac=True, executable=self._mac_cli(exit_code), **more)

    def test_every_host_full_runs_on_the_mac_and_says_why(self):
        self._fill(_FIRST)
        self._fill(_SECOND)
        environment = odd._safe_environment
        configs = []

        def capture_config(path, directory):
            configs.append(json.loads(path.read_bytes()))
            return environment(path, directory)

        for more, calls in (({}, [_FIRST, _SECOND]), ({'more_host_entries': ()}, [_FIRST])):
            with self.subTest(calls=calls):
                self.calls.clear()
                self.authorize.reset_mock()
                self.spawn.reset_mock()
                with patch.object(odd, '_command_sources_ok', return_value=True), \
                        patch.object(odd, '_safe_environment', side_effect=capture_config):
                    result = self._run_on_mac(remote_commands=True, **more)
                self.assertIsNone(result.commands)
                self.assertEqual(configs.pop(), odd.configuration(
                    read_paths=['src.py'], write_paths=['src.py']))
                self.assertEqual((result.executed_on, result.fallback_reason, result.text),
                                 ('MAC', 'HOST_FULL', 'Done.'))
                self.assertIsNone(result.command_tool_code)
                self.assertEqual(self.calls, calls)
                # The host attempts and the Mac run are one authorized run.
                self.authorize.assert_called_once()
                self.spawn.assert_called_once()
        self.transport.assert_not_called()

    def test_a_failed_mac_run_still_says_why_it_was_there(self):
        self._fill(_FIRST)
        with self.assertRaises(odd.DirectOpenCodeError) as caught:
            self._run_on_mac(1, more_host_entries=())
        error = caught.exception
        self.assertTrue(error.attempted)
        self.assertEqual((error.executed_on, error.fallback_reason), ('MAC', 'HOST_FULL'))

    def test_a_full_and_an_unreachable_host_run_on_the_mac(self):
        self._fill(_FIRST)
        self.answers = {_SECOND: _UNREACHABLE}
        self.assertEqual(self._run_on_mac().fallback_reason, 'HOST_FULL_OR_UNREACHABLE')

    def test_a_host_with_a_free_place_is_used_first(self):
        self._fill(_FIRST)
        self.answers = {_SECOND: _DONE}
        result = self._run(full_to_mac=True)
        self.assertEqual((result.executed_on, result.executed_host), ('HOST', _SECOND))

    def test_a_withheld_command_tool_leaves_a_fixed_code_on_the_result(self):
        # The host still takes the run; only Bash is withheld. Inject its
        # answer so the test does not reach a transport.
        self.answers = {_FIRST: _DONE}
        with patch.object(odd, '_command_sources_ok', return_value=False):
            result = self._run(remote_commands=True)
        self.assertEqual(result.command_tool_code, odd.COMMAND_TOOL_WITHHELD)
        self.assertIsNone(result.commands)

    def test_the_setting_off_gives_no_tool_and_no_code(self):
        self.answers = {_FIRST: _DONE}
        result = self._run(remote_commands=False)
        self.assertIsNone(result.command_tool_code)
        self.assertIsNone(result.commands)

    def test_a_launch_that_may_have_happened_never_goes_to_the_mac(self):
        self._fill(_FIRST)
        for code in ('CONNECTION_FAILED', rdr.REMOTE_HOST_BUSY):
            for state in ('UNCERTAIN', 'LAUNCHED'):
                with self.subTest(code=code, state=state):
                    self.calls.clear()
                    self.answers = {
                        _SECOND: {'ok': False, 'code': code, 'launch_state': state}}
                    self._assert_error(code, [_FIRST, _SECOND], full_to_mac=True)


class RecordTests(_TempCase):
    """The delegate hands the value over, and the Task states place and cause."""

    def test_the_task_states_the_mac_and_the_cause(self):
        full = 'llmtool run host: the Mac (no named host had a free place)'
        unreachable = 'llmtool run host: the Mac (no named host could be reached)'
        ran = _result()
        failed = odd.DirectOpenCodeError(
            'OPENCODE_PROVIDER_FAILED', attempted=True, executed_on='MAC',
            fallback_reason='HOST_FULL')
        for index, (form, outcome, state, line) in enumerate((
                (_FORMS[0], dataclasses.replace(ran, fallback_reason='HOST_FULL'),
                 'DEVELOPER_RESPONDED', full),
                (_FORMS[1], dataclasses.replace(ran, fallback_reason='HOST_FULL'),
                 'DEVELOPER_RESPONDED', full),
                (_FORMS[1], dataclasses.replace(ran, fallback_reason='HOST_UNREACHABLE'),
                 'DEVELOPER_RESPONDED', unreachable),
                (_FORMS[0], failed, 'DEVELOPER_OUTCOME_UNKNOWN', full))):
            with self.subTest(index=index):
                run = _Dispatch(
                    self.tmp, name=str(index), outcome=outcome,
                    setting=json.dumps({**form, 'full_to_mac': 'on'}).encode('utf-8'))
                run.dispatch()
                self.assertIs(run.runs[0]['full_to_mac'], True)
                developer = run.store.task['developer']
                self.assertEqual((developer['state'], developer['stderr_excerpt']),
                                 (state, line))


if __name__ == '__main__':
    unittest.main()
