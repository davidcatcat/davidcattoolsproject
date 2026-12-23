"""#2793: a Claude Developer start without an account folder says what to do.

Stop N2 of docs/design/a13-4-installed-claude-task-way-2793.md. The real role
resolver reads a config.yaml in a temporary home. The refusal carries a fixed
code and a next step, and comes before any Task write and any program.
"""

import contextlib
import copy
import os
from argparse import Namespace
from pathlib import Path
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import yaml

from llmtool import task_submission_cli as cli
from llmtool.config import user_config_path
from llmtool.errors import LLMToolError

CODE = 'CLAUDE_DEVELOPER_ACCOUNT_UNCONFIGURED'
SENTENCE = 'claude-developer config_dir is unavailable or invalid'
ROUTE = {'default_model': 'claude-test-1', 'default_effort': 'high',
         'denied_dirs': ['.claude']}


class _Store:
    """One-record store with reads only: any write method raises AttributeError."""

    def __init__(self, project):
        self.task = {
            'schema_version': 2, 'task_id': 'a' * 32, 'run_id': 'b' * 32,
            'state': 'PM_RESPONDED', 'response': 'PM response', 'request': 'Claude request',
            'task_binding': {'contract_digest': 'c' * 64},
            'pm_assignment': {'route': 'claude', 'risk': 'LOW', 'goal': 'Claude goal',
                              'acceptance': ['record the bounded result']},
            'developer': None, 'completion': None,
        }
        if project is not None:
            self.task['project_id'] = project

    def get(self, _task_id):
        return self.task


class ClaudeAccountRefusalTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name).resolve()
        environment = patch.dict(os.environ, {'HOME': str(self.home)})
        environment.start()
        self.addCleanup(environment.stop)
        for name in list(os.environ):
            if (name in ('XDG_CONFIG_HOME', 'XDG_STATE_HOME', 'CLAUDE_CONFIG_DIR') or
                    name.startswith('LLMTOOL_ROLE_')):
                del os.environ[name]
        # Claude's usual folder is there, and must not be used.
        (self.home / '.claude').mkdir(mode=0o700)

    def _save_account(self, folder):
        path = user_config_path(self.home)
        path.parent.mkdir(parents=True)
        path.write_text(yaml.safe_dump({
            'accounts': {'example': {'kind': 'claude', 'config_dir': str(folder)}},
            'roles': {'claude-developer': {'account': 'example'}}}), encoding='utf-8')

    def _assert_refusal(self, error):
        self.assertEqual(error.code, CODE)
        self.assertIs(error.prelaunch_refusal, True)
        message = str(error)
        self.assertTrue(message.startswith(CODE + ': ' + SENTENCE), message)
        next_step = message.partition('; next: ')[2]
        for part in ('config.yaml', 'account of the kind claude', 'own private folder',
                     'role claude-developer', 'sign in to Claude once for that folder'):
            self.assertIn(part, next_step)

    def _start(self, store):
        """Start the real delegate; return (refusal, number of worktree bindings)."""
        registration = SimpleNamespace(
            task_id='executor-d6', root=str(self.home), common_dir=str(self.home / '.git'),
            trusted_agent_id='claude-developer')
        snapshot = SimpleNamespace(head='d' * 40)
        args = Namespace(
            task_id='a' * 32, provider='claude', mode='direct', background=False,
            owner_ref=None, context_stdin=False, selection_source='PM',
            acceptance=['record the bounded result'],
            egress_basis='Approved non-sensitive Task context.',
            executor_task='executor-d6', cwd=str(self.home),
            read_path=['src.py'], write_path=['src.py'], repair_packet=None)
        started = AssertionError('a program was started')
        with contextlib.ExitStack() as stack:
            enter = stack.enter_context
            enter(patch.object(cli.task_completion, 'validate_task_binding'))
            binding = enter(patch.object(cli, '_delegate_d6_binding',
                                         return_value=(registration, snapshot)))
            enter(patch.object(cli.worker_dispatch, 'evaluate', return_value=SimpleNamespace(
                allowed=True, reason_code='OWNER_POLICY_ALLOWED')))
            enter(patch.object(cli, '_validate_delegate_workflow_grants'))
            enter(patch.object(cli, 'load_route_config',
                               return_value={'routes': {'claude': dict(ROUTE)}}))
            popen = enter(patch('subprocess.Popen', side_effect=started))
            runner = enter(patch.object(cli, 'run_route', side_effect=started))
            with self.assertRaises(LLMToolError) as caught:
                cli.run_task_claude_delegate(args, store=store, route_runner=runner)
        popen.assert_not_called()
        runner.assert_not_called()
        return caught.exception, binding.call_count

    def test_start_without_an_account_folder_is_refused_and_changes_nothing(self):
        # A project Task asks for the profile before the worktree binding, a
        # Task of no project after it.
        for project, bindings in ((None, 1), ('alpha', 0)):
            with self.subTest(project=project):
                store = _Store(project)
                before = copy.deepcopy(store.task)
                error, bound = self._start(store)
                self._assert_refusal(error)
                self.assertEqual(bound, bindings)
                self.assertEqual(store.task, before)

    def test_an_account_folder_is_used_as_before(self):
        folder = self.home / 'claude-account'
        folder.mkdir(mode=0o700)
        self._save_account(folder)
        profile = cli._claude_developer_profile(dict(ROUTE))
        self.assertEqual(tuple(profile), ('claude-test-1', 'high', str(folder)))
        self.assertEqual(profile.account, 'example')

    def test_a_named_folder_that_is_not_usable_keeps_its_refusal(self):
        self._save_account(self.home / 'absent')
        with self.assertRaises(LLMToolError) as caught:
            cli._claude_developer_profile(dict(ROUTE))
        self.assertEqual(caught.exception.code, 'ROLE_CONFIG_INVALID')
        self.assertEqual(str(caught.exception),
                         'claude-developer role configuration is invalid')


if __name__ == '__main__':
    unittest.main()
