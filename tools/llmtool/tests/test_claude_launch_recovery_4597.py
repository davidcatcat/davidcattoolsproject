"""#4597 item 2, piece C: a launched Claude dispatch is settled like AGY's.

Option 1 of docs/design/claude-launched-interruption-4597.md. Pins, through a
real TaskStore (its temporary directory resolved first, because the store
refuses a root reached through a symlink) and
task_submission_cli.run_task_claude_delegate, with the child liveness reads
replaced inside the test:

- a STARTING record with launch facts and a dead child ends
  DEVELOPER_OUTCOME_UNKNOWN with DIRECT_CHILD_NOT_RUNNING, keeps the STARTING
  boundary and holds no child launch facts;
- a STARTING record with launch facts and a live child is refused
  DIRECT_CHILD_STILL_RUNNING with the record unchanged;
- a STARTING record without launch facts, and a record with no boundary,
  keep the ambiguity refusal with the record unchanged.

No timing assertion. Every value is a fixed, non-secret placeholder (Owner #763 A).
"""
from argparse import Namespace
import hashlib
import os
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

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
LAUNCH_FIELDS = ('child_pid', 'child_start_time', 'child_pgid')
AMBIGUOUS = 'Claude outcome is ambiguous; replay refused'
_REAL_KILL = os.kill


class ClaudeLaunchRecoveryTests(unittest.TestCase):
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

    def _claude(self, boundary, *, launched):
        """A claude developer in DEVELOPER_DISPATCHING at ``boundary``; returns its binding."""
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
            # The same PM record the piece A store test builds.
            pm_assignment={'schema_version': 1, 'route': 'codex', 'risk': 'LOW',
                           'goal': 'Produce a proposal diff.',
                           'acceptance': ['the proposal is recorded']})
        self.store.create(task)
        task_id = task['task_id']
        registration = SimpleNamespace(
            task_id='executor-claude-' + new_id()[:12], root='/registered/root',
            common_dir='/repo/.git', branch='task-branch', result_sha=HEAD,
            trusted_agent_id='claude-developer', session_ref='session-ref',
            native_session_id=None)
        pending = {
            'assignment_id': new_id(), 'selection_source': 'PM',
            'state': 'DEVELOPER_PENDING', 'provider_profile': 'claude',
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
            'executor_task_id': registration.task_id,
            'direct_result_callback': cli._direct_result_callback(
                task, registration, HEAD, test_policy='LOCAL'),
        }
        self.store.compare_and_update(task_id, expected={'developer': None}, developer=pending)
        dispatching = dict(pending, state='DEVELOPER_DISPATCHING',
                           provider_type='claude-cli', model='claude-test-1')
        if boundary is None:
            self.store.update(task_id, developer=dispatching)
        else:
            prepared = self.store.prepare_direct_dispatch(
                task_id, expected_developer=pending, developer=dispatching)['developer']
            self.store.authorize_direct_spawn(task_id, expected_developer=prepared)
        if launched:
            self.store.record_claude_launch(
                task_id, assignment_id=pending['assignment_id'], **LAUNCH)
        developer = self.store.get(task_id)['developer']
        self.assertEqual(developer.get('dispatch_boundary'), boundary)
        snapshot = SimpleNamespace(head=HEAD, root=registration.root,
                                   common_dir=registration.common_dir,
                                   branch=registration.branch)
        return task_id, registration, snapshot

    @staticmethod
    def _kill(alive):
        def kill(pid, sig):
            if pid != LAUNCH['pid']:
                return _REAL_KILL(pid, sig)
            if not alive:
                raise ProcessLookupError()
            return None
        return kill

    def _delegate(self, task_id, registration, snapshot, *, alive):
        args = Namespace(
            task_id=task_id, provider='claude', mode='direct', selection_source='PM',
            executor_task=registration.task_id, read_path=['src.py'], write_path=['src.py'],
            acceptance=['the proposal is recorded'],
            egress_basis='Approved non-sensitive test context.', owner_ref=None,
            repair_packet=None, context_stdin=False, timeout=None)
        with mock.patch.object(cli, '_delegate_d6_binding',
                               return_value=(registration, snapshot)), \
                mock.patch.object(cli.os, 'kill', side_effect=self._kill(alive)), \
                mock.patch.object(cli.os, 'getpgid', return_value=LAUNCH['pgid']), \
                mock.patch.object(cli.codex_direct_developer, 'process_start_time',
                                  return_value=LAUNCH['start_time']), \
                self.assertRaises(LLMToolError) as caught:
            cli.run_task_claude_delegate(args, store=self.store)
        return str(caught.exception)

    def test_dead_launched_child_ends_outcome_unknown(self):
        task_id, registration, snapshot = self._claude('STARTING', launched=True)
        message = self._delegate(task_id, registration, snapshot, alive=False)
        self.assertEqual(message, 'DIRECT_CHILD_OUTCOME_UNKNOWN')
        developer = TaskStore(self.root).get(task_id)['developer']
        self.assertEqual(developer['state'], 'DEVELOPER_OUTCOME_UNKNOWN')
        self.assertEqual(developer['error_code'], 'DIRECT_CHILD_NOT_RUNNING')
        self.assertEqual(developer['dispatch_boundary'], 'STARTING')
        self.assertFalse(any(field in developer['execution'] for field in LAUNCH_FIELDS))

    def test_live_launched_child_is_refused_unchanged(self):
        task_id, registration, snapshot = self._claude('STARTING', launched=True)
        before = self.store.get(task_id)
        message = self._delegate(task_id, registration, snapshot, alive=True)
        self.assertEqual(message, 'DIRECT_CHILD_STILL_RUNNING')
        self.assertEqual(self.store.get(task_id), before)

    def test_records_without_launch_facts_keep_ambiguity_refusal(self):
        for boundary in ('STARTING', None):
            with self.subTest(boundary=boundary):
                task_id, registration, snapshot = self._claude(boundary, launched=False)
                before = self.store.get(task_id)
                message = self._delegate(task_id, registration, snapshot, alive=False)
                self.assertEqual(message, AMBIGUOUS)
                self.assertEqual(self.store.get(task_id), before)


if __name__ == '__main__':
    unittest.main()
