"""Issue #3328: an ENV_BOOTSTRAP_ stop that never launched is re-dispatched once.

An OpenCode developer record that ended DEVELOPER_UNAVAILABLE with an
ENV_BOOTSTRAP_ error code at the durable boundary PREPARED, with no execution,
goes back to DEVELOPER_DISPATCHING under the same Task and assignment. The
dispatch gate classifies that write as RECOVERY and admits it once per
assignment. Every other existing developer record keeps the duplicate-dispatch
refusal.

The end-to-end cases drive the real delegate, TaskStore and dispatch gate; only
the provider launch and the dispatcher bootstrap helper are replaced, as the
neighbouring OpenCode delegate tests do. The fixtures come from
test_task_submission_cli: its setUp, PM Task builder and argument builder are
borrowed by name so that module's tests are not collected a second time.
"""

import io
import os
import unittest
from contextlib import ExitStack, redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import test_task_submission_cli as base
from llmtool import task_submission_cli as submission_cli
from llmtool import worker_dispatch
from llmtool.errors import LLMToolError
from llmtool.opencode_direct_developer import DirectOpenCodeError
from llmtool.task_store import TaskStore
from llmtool.task_submission_cli import run_task_delegate

DUPLICATE = 'duplicate dispatch refused'
ENV_CODE = 'ENV_BOOTSTRAP_DISPATCHER_DIRTY'


def setUpModule():
    base.setUpModule()


def tearDownModule():
    base.tearDownModule()


class EnvBootstrapRedispatchTests(unittest.TestCase):
    setUp = base.TaskSubmissionCLITests.setUp
    invoke = base.TaskSubmissionCLITests.invoke
    _pm_task_with_opencode_assignment = (
        base.TaskSubmissionCLITests._pm_task_with_opencode_assignment)
    _opencode_delegate_args = base.TaskSubmissionCLITests._opencode_delegate_args

    # ---- helpers -------------------------------------------------------

    def _store(self):
        return TaskStore(Path(self.home) / '.local/state/llmtool/tasks')

    def _delegate(self, args, run, bootstrap_error=None):
        """One real run_task_delegate; return its exit code."""
        output = io.StringIO()
        with ExitStack() as stack:
            stack.enter_context(patch.dict(os.environ, {'HOME': str(self.home)}))
            os.environ.pop('XDG_CONFIG_HOME', None)
            os.environ.pop('XDG_STATE_HOME', None)
            stack.enter_context(patch(
                'llmtool.task_submission_cli.opencode_direct_developer.run', run))
            if bootstrap_error is not None:
                stack.enter_context(patch(
                    'llmtool.task_submission_cli._bootstrap_registered_d6',
                    side_effect=DirectOpenCodeError(bootstrap_error)))
            stack.enter_context(redirect_stdout(output))
            return run_task_delegate(args)

    def _stopped_task(self, code=ENV_CODE):
        """A Task whose first OpenCode dispatch stopped at the bootstrap helper."""
        task = self._pm_task_with_opencode_assignment()
        args = self._opencode_delegate_args(task)
        run = MagicMock()
        self.assertEqual(self._delegate(args, run, bootstrap_error=code), 1)
        run.assert_not_called()
        developer = self._store().get(task['task_id'])['developer']
        self.assertEqual(developer['state'], 'DEVELOPER_UNAVAILABLE')
        self.assertEqual(developer['error_code'], code)
        self.assertEqual(developer['dispatch_boundary'], 'PREPARED')
        self.assertIsNone(developer['execution'])
        return task, args

    def _actions(self, task_id, action):
        audit = self._store().get(task_id)['dispatch_audit']
        return [entry for entry in audit if entry['action'] == action]

    @staticmethod
    def _launch_then(error):
        """A launch stub: take the adapter authorization and the spawn boundary, then fail."""
        def launch(**kwargs):
            worker_dispatch.authorize_dispatch(
                kwargs['dispatch_store'], kwargs['dispatch_task_id'],
                'opencode-developer', 'DISPATCH')
            kwargs['spawn_authorization']()
            raise error
        return launch

    # ---- the re-dispatch ----------------------------------------------

    def test_same_route_and_scope_redispatches_through_recovery(self):
        task, args = self._stopped_task()
        store = self._store()
        before = store.get(task['task_id'])
        run = MagicMock(side_effect=self._launch_then(
            DirectOpenCodeError('OPENCODE_RUNTIME_UNAVAILABLE')))

        code = self._delegate(args, run)

        self.assertEqual(code, 1)
        run.assert_called_once()
        after = store.get(task['task_id'])
        old, new = before['developer'], after['developer']
        # Same Task and same assignment: no new Task, no new assignment.
        self.assertEqual(store.task_ids(), [task['task_id']])
        for field in ('assignment_id', 'session_id', 'created_at', 'read_paths',
                      'write_paths', 'acceptance', 'source_sha', 'provider_profile',
                      'model', 'direct_result_callback'):
            self.assertEqual(new[field], old[field], field)
        self.assertEqual(after['completion'], before['completion'])
        # The launch reached the adapter gate and the spawn boundary.
        self.assertEqual(new['state'], 'DEVELOPER_UNAVAILABLE')
        self.assertEqual(new['error_code'], 'OPENCODE_RUNTIME_UNAVAILABLE')
        self.assertEqual(new['dispatch_boundary'], 'STARTING')
        # The dispatch audit records one ALLOWED RECOVERY for this assignment and
        # no REPAIR or REASSIGN.
        recoveries = self._actions(task['task_id'], 'RECOVERY')
        self.assertEqual(len(recoveries), 1)
        self.assertEqual(recoveries[0]['decision'], 'ALLOWED')
        self.assertEqual(recoveries[0]['worker_key'], 'opencode-developer')
        self.assertEqual(recoveries[0]['assignment_id'], old['assignment_id'])
        self.assertEqual(self._actions(task['task_id'], 'REPAIR'), [])
        self.assertEqual(self._actions(task['task_id'], 'REASSIGN'), [])
        # The adapter took exactly one authorization for the recovered launch.
        adapter = [entry for entry in self._actions(task['task_id'], 'DISPATCH')
                   if 'authorization_id' in entry]
        self.assertEqual([entry['decision'] for entry in adapter], ['ALLOWED'])
        self.assertEqual(adapter[0]['assignment_id'], old['assignment_id'])
        self.assertEqual(after.get('review_repair_claims', []), [])

    def test_second_bootstrap_stop_is_refused_by_the_recovery_limit(self):
        task, args = self._stopped_task()
        run = MagicMock()
        # The one recovery is admitted and stops at the bootstrap helper again.
        self.assertEqual(self._delegate(args, run, bootstrap_error=ENV_CODE), 1)
        run.assert_not_called()
        store = self._store()
        again = store.get(task['task_id'])['developer']
        self.assertEqual(again['state'], 'DEVELOPER_UNAVAILABLE')
        self.assertEqual(again['error_code'], ENV_CODE)
        self.assertEqual(again['dispatch_boundary'], 'PREPARED')
        self.assertEqual(len(self._actions(task['task_id'], 'RECOVERY')), 1)

        with self.assertRaises(worker_dispatch.WorkerDispatchDenied) as raised:
            self._delegate(args, run)

        self.assertEqual(raised.exception.dispatch_code, 'WORKER_RECOVERY_LIMIT_REACHED')
        run.assert_not_called()
        recoveries = self._actions(task['task_id'], 'RECOVERY')
        self.assertEqual([entry['decision'] for entry in recoveries], ['ALLOWED', 'BLOCKED'])
        self.assertEqual(recoveries[1]['reason_code'], 'WORKER_RECOVERY_LIMIT_REACHED')
        self.assertEqual(store.get(task['task_id'])['developer'], again)

    # ---- every other record keeps the duplicate refusal ----------------

    def _assert_refused_unchanged(self, task, args, run):
        store = self._store()
        before = store.get(task['task_id'])
        with self.assertRaises(LLMToolError) as raised:
            self._delegate(args, run)
        self.assertIn(DUPLICATE, str(raised.exception))
        run.assert_not_called()
        self.assertEqual(store.get(task['task_id']), before)

    def test_other_unavailable_code_keeps_the_duplicate_refusal(self):
        task, args = self._stopped_task()
        run = MagicMock(side_effect=self._launch_then(
            DirectOpenCodeError('OPENCODE_RUNTIME_UNAVAILABLE')))
        self.assertEqual(self._delegate(args, run), 1)
        self.assertEqual(self._store().get(task['task_id'])['developer']['error_code'],
                         'OPENCODE_RUNTIME_UNAVAILABLE')
        self._assert_refused_unchanged(task, args, MagicMock())

    def test_record_with_execution_facts_keeps_the_duplicate_refusal(self):
        task, args = self._stopped_task()
        failing = MagicMock(side_effect=self._launch_then(
            DirectOpenCodeError('OPENCODE_STREAM_FAILED', attempted=True)))
        self.assertEqual(self._delegate(args, failing), 1)
        developer = self._store().get(task['task_id'])['developer']
        self.assertEqual(developer['state'], 'DEVELOPER_OUTCOME_UNKNOWN')
        self.assertIsNotNone(developer['execution'])
        self._assert_refused_unchanged(task, args, MagicMock())

    def test_other_boundary_keeps_the_duplicate_refusal(self):
        # After a recovery that crossed the spawn boundary the record rests at
        # STARTING, whatever its code.
        task, args = self._stopped_task()
        run = MagicMock(side_effect=self._launch_then(
            DirectOpenCodeError(ENV_CODE)))
        self.assertEqual(self._delegate(args, run), 1)
        developer = self._store().get(task['task_id'])['developer']
        self.assertEqual(developer['error_code'], ENV_CODE)
        self.assertEqual(developer['dispatch_boundary'], 'STARTING')
        self._assert_refused_unchanged(task, args, MagicMock())

    def test_changed_scope_is_refused_and_never_reassigned(self):
        task, args = self._stopped_task()
        changes = {
            'egress_basis': dict(egress_basis='Owner approved a different basis'),
            'read scope': dict(read_path=['sample.py', 'README.md']),
            'write scope': dict(read_path=['sample.py', 'README.md'],
                                write_path=['README.md']),
        }
        for label, change in changes.items():
            with self.subTest(label):
                changed = self._opencode_delegate_args(task, **change)
                self._assert_refused_unchanged(task, changed, MagicMock())
        self.assertEqual(self._actions(task['task_id'], 'RECOVERY'), [])
        self.assertEqual(self._actions(task['task_id'], 'REASSIGN'), [])

    def test_changed_model_profile_is_refused(self):
        task, args = self._stopped_task()
        run = MagicMock()
        with patch.object(submission_cli, '_opencode_developer_profile',
                          return_value=('another/model-profile', 20)):
            self._assert_refused_unchanged(task, args, run)
        self.assertEqual(self._actions(task['task_id'], 'RECOVERY'), [])

    def test_changed_route_is_refused(self):
        task, args = self._stopped_task()
        for route in ('agy', 'claude'):
            with self.subTest(route):
                changed = self._opencode_delegate_args(
                    task, provider=route, mode='direct', owner_ref=None, timeout=None)
                # _delegate runs under the test HOME, so the real Task store is read.
                self._assert_refused_unchanged(task, changed, MagicMock())
        self.assertEqual(self._actions(task['task_id'], 'RECOVERY'), [])

    # ---- the eligibility rule itself ------------------------------------

    @staticmethod
    def _eligible():
        return {'provider_profile': 'opencode', 'state': 'DEVELOPER_UNAVAILABLE',
                'error_code': ENV_CODE, 'dispatch_boundary': 'PREPARED',
                'execution': None, 'artifact': None, 'artifact_sha256': None,
                'usage': None}

    def test_eligibility_accepts_only_the_never_launched_bootstrap_stop(self):
        accepts = submission_cli._env_bootstrap_redispatch_record
        self.assertTrue(accepts(self._eligible(), 'opencode'))
        self.assertTrue(accepts(dict(self._eligible(), error_code='ENV_BOOTSTRAP_REJECTED'),
                                'opencode'))
        refused = {
            'other route': dict(provider_profile='agy'),
            'role timeout code': dict(error_code='OPENCODE_TIMEOUT'),
            'other unavailable code': dict(error_code='OPENCODE_RUNTIME_UNAVAILABLE'),
            'no code': dict(error_code=None),
            'prefix only inside': dict(error_code='X_ENV_BOOTSTRAP_REJECTED'),
            'pending': dict(state='DEVELOPER_PENDING'),
            'dispatching': dict(state='DEVELOPER_DISPATCHING'),
            'outcome unknown': dict(state='DEVELOPER_OUTCOME_UNKNOWN'),
            'responded': dict(state='DEVELOPER_RESPONDED'),
            'blocked': dict(state='BLOCKED'),
            'boundary starting': dict(dispatch_boundary='STARTING'),
            'boundary stopped': dict(dispatch_boundary='STOPPED'),
            'no boundary': dict(dispatch_boundary=None),
            'execution facts': dict(execution={'status': 'UNKNOWN'}),
            'artifact': dict(artifact='x', artifact_sha256='0' * 64),
            'usage': dict(usage={'total_tokens': 1}),
            'handoff history': dict(direct_handoffs=[{'old_profile': 'agy'}]),
        }
        for label, change in refused.items():
            with self.subTest(label):
                self.assertFalse(accepts(dict(self._eligible(), **change), 'opencode'))
        for value in (None, [], 'DEVELOPER_UNAVAILABLE'):
            with self.subTest(value=value):
                self.assertFalse(accepts(value, 'opencode'))

    def test_scope_check_compares_every_bound_field(self):
        matches = submission_cli._env_bootstrap_redispatch_scope_matches
        registration = SimpleNamespace(
            task_id='executor-task-1', trusted_agent_id='executor-agent-1',
            root='/d6', common_dir='/d6/.git', branch='feat/x')
        snapshot = SimpleNamespace(head='a' * 40)
        previous = {
            'read_paths': ['a.py'], 'write_paths': ['a.py'], 'acceptance': ['done'],
            'egress_basis': 'basis', 'selection_source': 'PM', 'model': 'm',
            'max_tokens': 7, 'source_sha': 'a' * 40}
        task = {'repair_packet': None, 'completion': {
            'executor_task_id': 'executor-task-1',
            'evidence': {'executor_identity': 'executor-agent-1', 'root': '/d6',
                         'common_dir': '/d6/.git', 'branch': 'feat/x',
                         'source_sha': 'a' * 40}}}
        call = dict(read_paths=['a.py'], write_paths=['a.py'], acceptance=['done'],
                    egress_basis='basis', selection_source='PM', model='m',
                    max_tokens=7, repair_packet_text=None)
        self.assertTrue(matches(task, previous, registration, snapshot, **call))
        for field, value in (
                ('read_paths', ['b.py']), ('write_paths', ['b.py']),
                ('acceptance', ['other']), ('egress_basis', 'other'),
                ('selection_source', 'OWNER'), ('model', 'other'), ('max_tokens', 8),
                ('repair_packet_text', '{}')):
            with self.subTest(field):
                self.assertFalse(matches(
                    task, previous, registration, snapshot, **dict(call, **{field: value})))
        for field, value in (('source_sha', 'b' * 40),):
            with self.subTest(field):
                self.assertFalse(matches(
                    task, dict(previous, **{field: value}), registration, snapshot, **call))
        self.assertFalse(matches(
            task, previous, registration, SimpleNamespace(head='b' * 40), **call))
        self.assertFalse(matches(
            task, previous, SimpleNamespace(**dict(vars(registration), root='/other')),
            snapshot, **call))
        self.assertFalse(matches(
            dict(task, completion={'executor_task_id': 'other', 'evidence':
                                   task['completion']['evidence']}),
            previous, registration, snapshot, **call))
        self.assertFalse(matches(
            dict(task, completion=None), previous, registration, snapshot, **call))


if __name__ == '__main__':
    unittest.main()
