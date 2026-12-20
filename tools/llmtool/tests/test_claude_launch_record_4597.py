"""#4597 item 2, piece A: the store's Claude launch step.

Option 1 of docs/design/claude-launched-interruption-4597.md. Pins, through a
real TaskStore, that task_store.TaskStore.record_claude_launch records launch
facts on a claude developer only from the STARTING dispatch boundary, that a
claude launch write without its trusted flag is still refused, and that the AGY
launch step is unchanged. Nothing calls the new step yet.
"""
import hashlib
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from llmtool import task_submission_cli as task_submission_cli_module
from llmtool import worker_dispatch
from llmtool.errors import LLMToolError
from llmtool.task_store import TaskStore, new_id
from llmtool.task_submission_cli import _record

import review_trust_fixture
import worker_policy_fixture


def setUpModule():
    review_trust_fixture.start_module()


def tearDownModule():
    review_trust_fixture.stop_module()


LAUNCH = {'pid': 123, 'start_time': '123456', 'pgid': 123}


class ClaudeLaunchRecordTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve() / 'tasks'
        self.store = TaskStore(self.root)
        worker_policy_fixture.install(self)
        allow = patch.object(worker_dispatch, 'authorize_task_store_change',
                             return_value=None)
        allow.start()
        self.addCleanup(allow.stop)

    def _task(self):
        request = 'Bounded non-sensitive developer task.'
        task = _record(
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
        return task

    @staticmethod
    def _pending(provider):
        return {
            'assignment_id': new_id(), 'selection_source': 'PM',
            'state': 'DEVELOPER_PENDING', 'provider_profile': provider,
            'provider_type': None, 'model': None,
            'backend_session_semantics': 'CLI_REPORTED_SESSION_ID',
            'session_id': 'dev-' + new_id(), 'source_sha': 'a' * 40,
            'source_sha_binding': 'D6_REGISTRY_OBSERVED',
            'read_paths': ['src.py'], 'write_paths': ['src.py'],
            'acceptance': ['the proposal is recorded'],
            'context_sha256': 'b' * 64,
            'egress_basis': 'Approved non-sensitive test context.', 'input_bytes': 10,
            'max_tokens': None, 'artifact_format': 'unified_diff',
            'artifact': None, 'artifact_sha256': None, 'usage': None,
            'error_code': None, 'created_at': '2026-10-23T00:00:00Z',
            'execution': None,
        }

    def _claude(self, boundary):
        """A claude developer in DEVELOPER_DISPATCHING at ``boundary`` (None, PREPARED, STARTING)."""
        task = self._task()
        # Each call names its own D6: a live claude developer still holds its
        # D6, so a second Task in one test must not reuse that executor id.
        registration = SimpleNamespace(
            task_id='executor-claude-' + new_id()[:12], root='/registered/root', common_dir='/repo/.git',
            branch='task-branch', result_sha='a' * 40, trusted_agent_id='claude-developer',
            session_ref='session-ref', native_session_id=None)
        pending = self._pending('claude')
        pending.update(
            owner_assignment_ref=('https://github.com/davidcatcat/davidcattoolsproject/issues/289'
                                  '#issuecomment-1'),
            executor_task_id=registration.task_id,
            direct_result_callback=task_submission_cli_module._direct_result_callback(
                task, registration, 'a' * 40, test_policy='LOCAL'))
        return self._dispatch(task, pending, 'claude-cli', 'claude-test-1', boundary)

    def _agy(self, boundary):
        pending = dict(self._pending('agy'), owner_assignment_ref=None)
        return self._dispatch(self._task(), pending, 'agy-cli', 'gemini-test', boundary)

    def _dispatch(self, task, pending, provider_type, model, boundary):
        task_id = task['task_id']
        self.store.compare_and_update(task_id, expected={'developer': None}, developer=pending)
        dispatching = dict(pending, state='DEVELOPER_DISPATCHING',
                           provider_type=provider_type, model=model)
        if boundary is None:
            self.store.update(task_id, developer=dispatching)
        else:
            prepared = self.store.prepare_direct_dispatch(
                task_id, expected_developer=pending, developer=dispatching)['developer']
            if boundary == 'STARTING':
                self.store.authorize_direct_spawn(task_id, expected_developer=prepared)
        developer = self.store.get(task_id)['developer']
        self.assertEqual(developer.get('dispatch_boundary'), boundary)
        return task_id, developer

    def _refused(self, code, call, *args, **kwargs):
        with self.assertRaises(LLMToolError) as caught:
            call(*args, **kwargs)
        self.assertEqual(caught.exception.task_store_error_code, code)

    def test_claude_at_starting_records_launch_facts(self):
        task_id, developer = self._claude('STARTING')
        self.store.record_claude_launch(
            task_id, assignment_id=developer['assignment_id'], **LAUNCH)
        saved = TaskStore(self.root).get(task_id)['developer']
        self.assertEqual(saved['state'], 'DEVELOPER_DISPATCHING')
        self.assertEqual(saved['dispatch_boundary'], 'STARTING')
        self.assertEqual(saved['execution']['status'], 'RUNNING')
        self.assertEqual((saved['execution']['child_pid'], saved['execution']['child_start_time'],
                          saved['execution']['child_pgid']), (123, '123456', 123))

    def test_claude_launch_refused_at_prepared_and_without_boundary(self):
        for boundary in ('PREPARED', None):
            with self.subTest(boundary=boundary):
                task_id, developer = self._claude(boundary)
                self._refused('DIRECT_DISPATCH_SPAWN_NOT_AUTHORIZED',
                              self.store.record_claude_launch, task_id,
                              assignment_id=developer['assignment_id'], **LAUNCH)
                self.assertIsNone(self.store.get(task_id)['developer']['execution'])

    def test_claude_launch_facts_without_trusted_flag_still_refused(self):
        task_id, developer = self._claude('STARTING')
        launch = dict(developer, execution={
            'status': 'RUNNING', 'native_session_id': None,
            'process_exit_code': None, 'stdout_sha256': None, 'elapsed_ms': None,
            'cleanup_status': 'UNKNOWN', 'usage_source': 'UNKNOWN',
            'source_bytes': None, 'source_file_count': None,
            'source_manifest_sha256': None, 'child_pid': 123,
            'child_start_time': '123456', 'child_pgid': 123})
        self._refused('CODEX_LAUNCH_IDENTITY_FORBIDDEN',
                      self.store.update, task_id, developer=launch)
        self.assertIsNone(self.store.get(task_id)['developer']['execution'])

    def test_agy_launch_unchanged(self):
        task_id, developer = self._agy('STARTING')
        saved = self.store.record_agy_launch(
            task_id, assignment_id=developer['assignment_id'], **LAUNCH)
        self.assertEqual(saved['developer']['execution']['child_pid'], 123)
        task_id, developer = self._agy('PREPARED')
        self._refused('DIRECT_DISPATCH_SPAWN_NOT_AUTHORIZED',
                      self.store.record_agy_launch, task_id,
                      assignment_id=developer['assignment_id'], **LAUNCH)


if __name__ == '__main__':
    unittest.main()
