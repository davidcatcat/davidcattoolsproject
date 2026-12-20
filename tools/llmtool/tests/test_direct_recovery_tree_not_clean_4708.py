"""#4708: the direct child recovery names an unclean D6 tree.

Pins, through a real TaskStore (its temporary directory resolved first,
because the store refuses a root reached through a symlink) and the AGY and
Claude recovery entries (task_submission_cli.run_task_agy_delegate and
task_submission_cli.run_task_claude_delegate, both reaching
task_submission_cli._recover_direct_child_dispatch), with the delegate D6
binding (task_submission_cli._delegate_d6_binding) replaced inside the test:

- a binding failure carrying the unclean-tree completion code that
  task_completion.bind_executor_task raises is refused
  DIRECT_CHILD_D6_TREE_NOT_CLEAN with the record unchanged;
- any other binding failure keeps DIRECT_CHILD_D6_BINDING_UNVERIFIED with the
  record unchanged.

The failures are built by task_completion._stop, the builder the binding
uses. No timing assertion. Every value is a fixed, non-secret placeholder
(Owner #763 A).
"""
from argparse import Namespace
import hashlib
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from llmtool import task_completion
from llmtool import task_submission_cli as cli
from llmtool import worker_dispatch
from llmtool.errors import LLMToolError
from llmtool.task_store import TaskStore, new_id

import review_trust_fixture
import worker_policy_fixture


def setUpModule():
    review_trust_fixture.start_module()


def tearDownModule():
    review_trust_fixture.stop_module()


HEAD = 'a' * 40
LAUNCH = {'pid': 123, 'start_time': '123456', 'pgid': 123}


def _binding_failure(code):
    """The error task_completion._stop raises for ``code``."""
    try:
        task_completion._stop(code)
    except LLMToolError as exc:
        return exc
    raise AssertionError('task_completion._stop did not raise')


class DirectRecoveryTreeNotCleanTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve() / 'tasks'
        self.store = TaskStore(self.root)
        worker_policy_fixture.install(self)
        for patcher in (
                mock.patch.object(worker_dispatch, 'authorize_task_store_change',
                                  return_value=None),
                mock.patch.object(cli, '_delegate_timeout', return_value=600)):
            patcher.start()
            self.addCleanup(patcher.stop)

    def _dispatching(self, profile):
        """A ``profile`` developer in DEVELOPER_DISPATCHING the recovery takes."""
        request = 'Bounded non-sensitive developer task.'
        task = cli._record(
            new_id(), new_id(), 'pm-' + new_id(), 'pm-profile', request,
            state='PM_RESPONDED', provider_type='openai-compatible', model='pm-model',
            backend='NO_NATIVE_SESSION_ID_EXPOSED',
            request_sha=hashlib.sha256(request.encode()).hexdigest())
        task.update(
            pm_route_binding={'type': 'openai-compatible', 'model': 'pm-model',
                              'base_url': None},
            response='PM returned a bounded task.', error_code=None,
            pm_assignment={'schema_version': 1, 'route': 'codex', 'risk': 'LOW',
                           'goal': 'Produce a proposal diff.',
                           'acceptance': ['the proposal is recorded']})
        self.store.create(task)
        task_id = task['task_id']
        executor = 'executor-' + profile + '-' + new_id()[:12]
        pending = {
            'assignment_id': new_id(), 'selection_source': 'PM',
            'state': 'DEVELOPER_PENDING', 'provider_profile': profile,
            'provider_type': None, 'model': None,
            'backend_session_semantics': 'CLI_REPORTED_SESSION_ID',
            'session_id': 'dev-' + new_id(), 'source_sha': HEAD,
            'source_sha_binding': 'D6_REGISTRY_OBSERVED',
            'read_paths': ['src.py'], 'write_paths': ['src.py'],
            'acceptance': ['the proposal is recorded'],
            'context_sha256': 'b' * 64,
            'egress_basis': 'Approved non-sensitive test context.', 'input_bytes': 10,
            'max_tokens': None, 'artifact_format': 'unified_diff',
            'artifact': None, 'artifact_sha256': None, 'usage': None,
            'error_code': None, 'created_at': '2026-10-23T00:00:00Z',
            'execution': None,
            'owner_assignment_ref': ('https://github.com/davidcatcat/davidcattoolsproject/'
                                     'issues/289#issuecomment-1'),
            'executor_task_id': executor,
            'direct_result_callback': cli._direct_result_callback(
                task, SimpleNamespace(
                    task_id=executor, root='/registered/root', common_dir='/repo/.git',
                    branch='task-branch', result_sha=HEAD,
                    trusted_agent_id=profile + '-developer', session_ref='session-ref',
                    native_session_id=None),
                HEAD, test_policy='LOCAL'),
        }
        self.store.compare_and_update(task_id, expected={'developer': None}, developer=pending)
        dispatching = dict(pending, state='DEVELOPER_DISPATCHING',
                           provider_type=profile + '-cli', model=profile + '-test-1')
        if profile == 'claude':
            # The Claude entry recovers only a local launch at STARTING
            # (_claude_launched_dispatching).
            prepared = self.store.prepare_direct_dispatch(
                task_id, expected_developer=pending, developer=dispatching)['developer']
            self.store.authorize_direct_spawn(task_id, expected_developer=prepared)
            self.store.record_claude_launch(
                task_id, assignment_id=pending['assignment_id'], **LAUNCH)
        else:
            self.store.update(task_id, developer=dispatching)
        return task_id, executor

    def _recover(self, profile, failure):
        task_id, executor = self._dispatching(profile)
        before = self.store.get(task_id)
        args = Namespace(
            task_id=task_id, provider=profile, mode='direct', selection_source='PM',
            executor_task=executor, read_path=['src.py'], write_path=['src.py'],
            acceptance=['the proposal is recorded'],
            egress_basis='Approved non-sensitive test context.', owner_ref=None,
            repair_packet=None, context_stdin=False, timeout=None)
        entry = (cli.run_task_claude_delegate if profile == 'claude'
                 else cli.run_task_agy_delegate)
        with mock.patch.object(cli, '_delegate_d6_binding',
                               side_effect=failure) as binding, \
                self.assertRaises(LLMToolError) as caught:
            entry(args, store=self.store)
        binding.assert_called_once()
        self.assertEqual(TaskStore(self.root).get(task_id), before)
        return str(caught.exception)

    def test_unclean_tree_binding_failure_is_named(self):
        for profile in ('agy', 'claude'):
            with self.subTest(profile=profile):
                message = self._recover(profile, _binding_failure('D6_TREE_NOT_CLEAN'))
                self.assertEqual(message, 'DIRECT_CHILD_D6_TREE_NOT_CLEAN')

    def test_other_binding_failure_keeps_unverified(self):
        for profile in ('agy', 'claude'):
            with self.subTest(profile=profile):
                message = self._recover(
                    profile, _binding_failure('D6_SOURCE_BINDING_MISMATCH'))
                self.assertEqual(message, 'DIRECT_CHILD_D6_BINDING_UNVERIFIED')


if __name__ == '__main__':
    unittest.main()
