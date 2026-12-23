"""#2793: foreground OpenCode takes --mode direct like the default.

Stand-ins replace every route delegate, place selection, Git and Task store
write; no provider runs and no test value resembles a credential.
"""

import argparse
import contextlib
import copy
import tempfile
import unittest
from argparse import Namespace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from llmtool import task_submission_cli as cli
from llmtool.errors import LLMToolError


TASK_ID = 'a' * 32
EXECUTOR = 'executor-task-1'
ACCEPTANCE = ['focused change is present']


def _task(*, route='opencode', developer=None, project_id=None):
    task = {
        'schema_version': 2,
        'task_id': TASK_ID,
        'state': 'PM_RESPONDED',
        'request': 'Update the sample value.',
        'response': 'Bounded plan.',
        'task_binding': {'contract_digest': 'c' * 64},
        'pm_assignment': {
            'route': route,
            'risk': 'LOW',
            'goal': 'Update the sample value.',
            'acceptance': list(ACCEPTANCE),
        },
        'developer': developer,
        'completion': None,
    }
    if project_id is not None:
        task['project_id'] = project_id
    return task


class _Store:
    """Read-only Task store: any write fails the test."""

    def __init__(self, task):
        self.task = copy.deepcopy(task)
        self.reads = 0
        self.writes = 0

    def get(self, task_id):
        if task_id != self.task['task_id']:
            raise AssertionError('unexpected Task read')
        self.reads += 1
        return copy.deepcopy(self.task)

    def _write(self, *args, **kwargs):
        self.writes += 1
        raise AssertionError('unexpected Task write')

    update = compare_and_update = d6_bind_compare_and_update = _write
    prepare_direct_dispatch = authorize_direct_spawn = record_opencode_launch = _write
    create = append_read_scope_advice = _write


def _args(provider='opencode', *, mode='proposal', include_mode=True, **changes):
    values = dict(
        task_id=TASK_ID,
        provider=provider,
        selection_source='PM',
        executor_task=EXECUTOR,
        read_path=['sample.py'],
        write_path=['sample.py'],
        acceptance=list(ACCEPTANCE),
        egress_basis='Approved synthetic fixture context.',
        context_stdin=False,
        timeout=None,
        reassign_from=None,
        background=False,
        owner_ref=None,
        data_class=None,
    )
    if include_mode:
        values['mode'] = mode
    values.update(changes)
    return Namespace(**values)


class OpenCodeDirectModeTests(unittest.TestCase):
    def _common_stack(self):
        stack = contextlib.ExitStack()
        stack.enter_context(patch.object(
            cli, '_selected_project_trust', return_value=None))
        stack.enter_context(patch.object(cli, '_delegate_timeout', return_value=60))
        stack.enter_context(patch.object(
            cli, '_check_delegate_repair_cap', return_value=None))
        stack.enter_context(patch.object(
            cli, '_refuse_other_route_session_for_dispatch', return_value=None))
        stack.enter_context(patch.object(
            cli, '_refuse_project_remote_claude_at_delegate', return_value=None))
        stack.enter_context(patch.object(
            cli.developer_place_selection, 'check_unpaired', return_value=None))
        stack.enter_context(patch.object(
            cli.task_completion, '_git', side_effect=AssertionError('Git')))
        stack.enter_context(patch.object(
            cli.subprocess, 'Popen', side_effect=AssertionError('Popen')))
        return stack

    def test_foreground_opencode_reaches_delegate_with_same_arguments(self):
        calls = []

        def stand_in(args, *, store):
            calls.append((copy.deepcopy(vars(args)), store))
            return 7

        forms = (
            ('absent', dict(include_mode=False)),
            ('proposal', dict(mode='proposal')),
            ('direct', dict(mode='direct')),
        )
        with self._common_stack() as stack:
            stack.enter_context(patch.object(
                cli, '_refuse_project_remote_opencode_at_delegate', return_value=None))
            stack.enter_context(patch.object(
                cli, 'run_task_opencode_delegate', side_effect=stand_in))
            for label, changes in forms:
                with self.subTest(form=label):
                    store = _Store(_task())
                    code = cli.run_task_delegate(
                        _args('opencode', **changes), store=store)
                    self.assertEqual(code, 7)
                    self.assertEqual(store.writes, 0)
                    args_seen, store_seen = calls[-1]
                    self.assertIs(store_seen, store)
                    self.assertEqual(
                        args_seen, calls[0][0])
        self.assertEqual(len(calls), len(forms))
        first_args = calls[0][0]
        for args_seen, _store_seen in calls[1:]:
            self.assertEqual(args_seen, first_args)

    def test_project_remote_host_is_refused_in_both_forms(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        setting_path = Path(temp.name) / 'opencode-route.json'
        remote = SimpleNamespace(entries=({'host': 'remote-host'},), error=None)
        refusals = []
        forms = (
            ('absent', dict(include_mode=False)),
            ('proposal', dict(mode='proposal')),
            ('direct', dict(mode='direct')),
        )
        with self._common_stack() as stack:
            select = stack.enter_context(patch.object(
                cli.developer_place_selection, 'select', return_value=remote))
            stack.enter_context(patch.object(
                cli, 'opencode_route_setting_path', return_value=setting_path))
            delegate = stack.enter_context(patch.object(
                cli, 'run_task_opencode_delegate',
                side_effect=AssertionError('OpenCode delegate reached')))
            for label, changes in forms:
                with self.subTest(form=label):
                    select.reset_mock()
                    store = _Store(_task(project_id='alpha'))
                    args = _args('opencode', **changes)
                    with self.assertRaises(LLMToolError) as caught:
                        cli.run_task_delegate(args, store=store)
                    error = caught.exception
                    self.assertEqual(error.code, cli.PROJECT_DEVELOPER_ROUTE_UNSUPPORTED)
                    self.assertEqual(
                        error.completion_code, cli.PROJECT_DEVELOPER_ROUTE_UNSUPPORTED)
                    self.assertIs(error.prelaunch_refusal, True)
                    self.assertIn('OpenCode', str(error))
                    self.assertNotIn('Claude', str(error))
                    self.assertEqual(store.writes, 0)
                    self.assertEqual(store.task['developer'], None)
                    select.assert_called_once_with('opencode', setting_path)
                    delegate.assert_not_called()
                    refusals.append((error.code, str(error)))
        self.assertEqual(refusals[0], refusals[1])
        self.assertEqual(refusals[0], refusals[2])

    def test_other_providers_and_modes_answer_as_before(self):
        with self._common_stack() as stack:
            delegates = {
                name: stack.enter_context(
                    patch.object(cli, name, return_value=11 + index))
                for index, name in enumerate((
                    'run_task_claude_delegate', 'run_task_codex_delegate',
                    'run_task_agy_delegate', 'run_task_gw_agent_delegate'))
            }
            for provider, name in (
                    ('claude', 'run_task_claude_delegate'),
                    ('codex', 'run_task_codex_delegate'),
                    ('agy', 'run_task_agy_delegate'),
                    ('gw-agent', 'run_task_gw_agent_delegate')):
                with self.subTest(provider=provider, mode='direct'):
                    delegates[name].reset_mock()
                    store = _Store(_task(route=provider))
                    args = _args(provider, mode='direct')
                    self.assertEqual(cli.run_task_delegate(args, store=store),
                                     11 + list(delegates).index(name))
                    delegates[name].assert_called_once_with(args, store=store)
                    self.assertEqual(store.writes, 0)
            for provider, name, message in (
                    ('claude', 'run_task_claude_delegate',
                     '--provider claude requires --mode direct'),
                    ('codex', 'run_task_codex_delegate',
                     'text Developer delegation requires explicit --context-stdin'),
                    ('agy', 'run_task_agy_delegate',
                     '--provider agy requires --mode direct'),
                    ('gw-agent', 'run_task_gw_agent_delegate',
                     '--provider gw-agent requires --mode direct')):
                with self.subTest(provider=provider, mode='proposal'):
                    delegates[name].reset_mock()
                    store = _Store(_task(route=provider))
                    args = _args(provider, mode='proposal')
                    with self.assertRaises(LLMToolError) as caught:
                        cli.run_task_delegate(args, store=store)
                    self.assertIn(message, str(caught.exception))
                    delegates[name].assert_not_called()
                    self.assertEqual(store.writes, 0)
            with self.subTest(provider='unknown', mode='direct'):
                store = _Store(_task())
                with self.assertRaises(LLMToolError) as caught:
                    cli.run_task_delegate(_args('unknown', mode='direct'), store=store)
                self.assertEqual(
                    str(caught.exception),
                    '--mode direct is supported only for the Codex Developer route')
                self.assertEqual(store.writes, 0)

    def test_opencode_direct_chooses_same_replacement_route(self):
        developer = {
            'assignment_id': 'd' * 32,
            'provider_profile': 'opencode',
            'state': 'DEVELOPER_PENDING',
            'selection_source': 'PM',
            'read_paths': ['sample.py'],
            'write_paths': ['sample.py'],
            'acceptance': list(ACCEPTANCE),
            'egress_basis': 'Approved synthetic fixture context.',
        }
        quota_basis = {'worker_key': 'agy-developer', 'status': 'UNKNOWN',
                       'observation': None, 'unknown_reason': 'fixture'}
        with patch.object(cli.worker_dispatch, 'evaluate',
                          return_value=SimpleNamespace(allowed=True,
                                                       reason_code='ALLOWED')) as evaluate, \
                patch.object(cli, '_quota_gate',
                             return_value=(None, quota_basis)) as quota:
            replacements = []
            for mode in ('proposal', 'direct'):
                store = _Store(_task(developer=developer))
                replacement = cli._auto_direct_replacement(
                    _args('opencode', mode=mode), store)
                replacements.append(replacement)
                self.assertEqual(replacement.provider, 'agy')
                self.assertEqual(replacement.mode, 'direct')
                self.assertEqual(replacement.reassign_from, 'd' * 32)
                self.assertTrue(replacement._auto_direct_reassignment)
                self.assertEqual(store.writes, 0)
            self.assertEqual(vars(replacements[0]), vars(replacements[1]))
        self.assertEqual(evaluate.call_count, 2)
        self.assertEqual(quota.call_count, 2)

    def test_help_names_all_routes_that_take_mode(self):
        parser = argparse.ArgumentParser()
        actions = parser.add_subparsers(dest='subcommand')
        cli.add_task_submission_parsers(actions)
        delegate = actions.choices['delegate']
        flag = next(action for action in delegate._actions
                    if '--mode' in action.option_strings)
        for route in ('Claude', 'OpenCode', 'AGY', 'gw-agent', 'Codex'):
            with self.subTest(route=route):
                self.assertIn(route, flag.help)


if __name__ == '__main__':
    unittest.main()
