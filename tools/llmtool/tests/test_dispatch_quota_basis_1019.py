"""#1019 A11c G2: each Developer dispatch records the quota basis its gate used.

The TaskStore and its worker availability record are real. The Owner policy is
the shared test fixture and the D6 and provider boundaries are replaced. No
credential-shaped value appears here (Owner #763 A).
"""

from __future__ import annotations

import contextlib
import copy
from datetime import datetime, timedelta, timezone
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
for path in (ROOT, Path(__file__).resolve().parent):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

from llmtool import task_store  # noqa: E402
from llmtool import task_submission_cli as cli  # noqa: E402
from llmtool import worker_availability as wa  # noqa: E402
from llmtool import worker_dispatch  # noqa: E402
from llmtool.errors import LLMToolError  # noqa: E402
import test_task_store  # noqa: E402
import worker_policy_fixture  # noqa: E402

TASK = '1' * 32
HEAD = 'a' * 40
DIGEST = 'e' * 64
WORKER = 'opencode-developer'
REPO = {'slug': 'davidcatcat/davidcattoolsproject', 'dispatch_issue': 289,
        'dispatch_evidence_pr': 1}


def _unknown(worker):
    return {'worker_key': worker, 'status': 'UNKNOWN', 'observation': None,
            'unknown_reason': 'QUOTA_GATE_READ_UNAVAILABLE'}


def _no_observation(worker):
    return {'worker_key': worker, 'status': 'NO_OBSERVATION', 'observation': None,
            'unknown_reason': None}


def _observed(worker, status):
    return {'worker_key': worker, 'status': status, 'unknown_reason': None,
            'observation': {
                'observed_at': '2026-11-30T00:00:00Z',
                'fresh_until': '2026-11-30T00:30:00Z',
                'source': 'TEST_FIXTURE', 'evidence_sha256': DIGEST}}


class _Case(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.store = task_store.TaskStore(Path(temporary.name).resolve() / 'tasks')
        self.policy_path = worker_policy_fixture.install(self)
        patcher = mock.patch.object(worker_dispatch, 'repository_config', return_value=REPO)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.now = datetime.now(timezone.utc).replace(microsecond=0)

    def observe(self, status, *, minutes_ago=1, fresh_minutes=30, worker=WORKER):
        """Write one quota observation and return its stored identity."""
        observed = self.now - timedelta(minutes=minutes_ago)
        identity = {
            'observed_at': observed.strftime('%Y-%m-%dT%H:%M:%SZ'),
            'fresh_until': (observed + timedelta(minutes=fresh_minutes)).strftime(
                '%Y-%m-%dT%H:%M:%SZ'),
            'source': 'TEST_FIXTURE', 'evidence_sha256': DIGEST}
        self.store.record_worker_observation(
            worker_key=worker, layer=wa.QUOTA_LAYER, status=status, **identity)
        return identity


class QuotaGateBasisTests(_Case):
    def gate(self, store=None, provider='opencode'):
        return cli._quota_gate(self.store if store is None else store, provider,
                               owner_assignment_ref=None, policy_task_id=TASK)

    def test_fresh_failure_keeps_the_refusal_and_names_the_observation(self):
        identity = self.observe('FAIL')
        refusal, basis = self.gate()
        self.assertEqual(refusal, wa.REFUSAL_CODE)
        self.assertEqual(refusal, wa.quota_refusal(self.store, WORKER, policy_task_id=TASK))
        self.assertEqual(basis, {'worker_key': WORKER, 'status': 'FAIL',
                                 'observation': identity, 'unknown_reason': None})

    def test_pass_is_ok_with_the_observation_identity(self):
        identity = self.observe('PASS')
        self.assertEqual(self.gate(), (None, {
            'worker_key': WORKER, 'status': 'OK', 'observation': identity,
            'unknown_reason': None}))

    def test_absent_expired_and_other_worker_are_no_observation(self):
        self.assertEqual(self.gate(), (None, _no_observation(WORKER)))
        self.observe('FAIL', worker='agy')
        self.assertEqual(self.gate(), (None, _no_observation(WORKER)))
        self.observe('FAIL', minutes_ago=120)
        self.assertEqual(self.gate(), (None, _no_observation(WORKER)))

    def test_one_gate_read_and_no_other(self):
        self.observe('PASS')
        with mock.patch.object(self.store, 'get_worker_observations',
                               wraps=self.store.get_worker_observations) as reader:
            self.gate()
        self.assertEqual(reader.call_count, 1)

    def test_missing_failing_or_unusable_read_is_the_fixed_unknown(self):
        failing = SimpleNamespace(get_worker_observations=mock.Mock(
            side_effect=LLMToolError('WORKER_AVAILABILITY_INVALID')))
        # A view without the observation identity cannot be recorded.
        partial = SimpleNamespace(get_worker_observations=lambda: {
            WORKER: {wa.QUOTA_LAYER: {'status': 'PASS'}}})
        for label, store in (('no reader', SimpleNamespace()), ('failing', failing),
                             ('partial', partial)):
            with self.subTest(label=label):
                self.assertEqual(self.gate(store), (None, _unknown(WORKER)))

    def test_worker_the_gate_never_reads_is_the_fixed_unknown(self):
        with mock.patch.object(self.store, 'get_worker_observations') as reader:
            self.assertEqual(self.gate(provider='codex'),
                             (None, _unknown('codex-developer')))
        reader.assert_not_called()

    def test_dispatch_basis_uses_only_this_workers_gate_read(self):
        captured = _observed(WORKER, 'OK')
        stored = cli._dispatch_quota_basis(
            SimpleNamespace(quota_basis=captured), 'opencode')
        self.assertEqual(stored, captured)
        self.assertIsNot(stored['observation'], captured['observation'])
        self.assertEqual(cli._dispatch_quota_basis(SimpleNamespace(), 'opencode'),
                         _unknown(WORKER))
        self.assertEqual(cli._dispatch_quota_basis(
            SimpleNamespace(quota_basis=captured), 'agy'), _unknown('agy'))


class _ClaimStore:
    """A synthetic Task over real observations; it stops at the Developer claim."""

    def __init__(self, observations, task):
        self.observations = observations
        self.task = task
        self.claimed = []
        self.reads = 0

    def get(self, task_id):
        return copy.deepcopy(self.task)

    def get_worker_observations(self):
        self.reads += 1
        return self.observations.get_worker_observations()

    def d6_bind_compare_and_update(self, task_id, *, executor_task_id, expected,
                                   **changes):
        self.claimed.append(changes['developer'])
        raise task_store.TaskStoreConflict()


class DispatchRecordTests(_Case):
    """The Developer record the real OpenCode delegate claims."""

    def dispatch(self, entry):
        task = {'task_id': TASK, 'run_id': '2' * 32, 'state': 'PM_RESPONDED',
                'schema_version': 2, 'request': 'Edit one file.',
                'response': 'Use the OpenCode route.', 'developer': None,
                'task_binding': {'contract_digest': 'd' * 64},
                'pm_assignment': {'route': 'opencode', 'risk': 'LOW',
                                  'goal': 'Edit one file',
                                  'acceptance': ['source changes']}}
        store = _ClaimStore(self.store, task)
        args = SimpleNamespace(
            task_id=TASK, provider='opencode', mode='proposal', background=False,
            pm_session=None, owner_ref=None, executor_task='executor-d6',
            selection_source='PM', timeout=600, read_path=['source.py'],
            write_path=['source.py'], acceptance=['source changes'],
            egress_basis='Task authorized source files only.')
        registration = SimpleNamespace(
            task_id='executor-d6', root='/registered/d6', common_dir='/registered/.git',
            branch='feat/task', trusted_agent_id='agent', session_ref='session',
            native_session_id=None, source_sha=HEAD)
        replaced = {
            '_scope_advice_items': [], '_delegate_timeout': 600,
            '_validate_acceptance_scope': None, '_check_delegate_repair_cap': None,
            '_delegate_d6_binding': (registration, SimpleNamespace(head=HEAD)),
            '_reject_claude_reserved_d6': None,
            '_assignment_paths': (['source.py'], ['source.py']),
            '_validate_delegate_workflow_grants': None,
            '_opencode_developer_prompt': 'bounded task prompt',
            '_opencode_developer_profile': ('fixture-model', 600),
            '_developer_card_prefix': ('', 'd' * 64),
            '_remote_receipt_test_policy': None, '_direct_result_callback': None,
        }
        with contextlib.ExitStack() as stack:
            for name, value in replaced.items():
                stack.enter_context(mock.patch.object(cli, name, return_value=value))
            stack.enter_context(mock.patch.object(
                cli, '_auto_direct_replacement', side_effect=lambda args, store: args))
            stack.enter_context(mock.patch.object(
                cli, '_delegate_chain_gate',
                side_effect=lambda args, store, binding, claim: claim()))
            stack.enter_context(mock.patch('llmtool.pm_caller.check_caller'))
            with self.assertRaises(LLMToolError) as caught:
                entry(args, store=store)
        self.assertIn('duplicate dispatch refused', str(caught.exception))
        self.assertEqual(len(store.claimed), 1)
        return store.claimed[0], store.reads

    def test_checked_dispatch_records_no_observation(self):
        developer, reads = self.dispatch(cli.run_task_delegate_checked)
        self.assertEqual(developer['quota_basis'], _no_observation(WORKER))
        self.assertEqual(reads, 1)

    def test_checked_dispatch_records_ok(self):
        identity = self.observe('PASS')
        developer, reads = self.dispatch(cli.run_task_delegate_checked)
        self.assertEqual(developer['quota_basis'], {
            'worker_key': WORKER, 'status': 'OK', 'observation': identity,
            'unknown_reason': None})
        self.assertEqual(reads, 1)

    def test_fresh_failure_the_gate_defers_on_is_recorded(self):
        # The gate defers to the route on an Owner policy refusal; the route's
        # own policy check sits in the store write, which this store replaces.
        identity = self.observe('FAIL')
        worker_policy_fixture.update(self.policy_path, WORKER, 'PAUSED')
        developer, _reads = self.dispatch(cli.run_task_delegate_checked)
        self.assertEqual(developer['quota_basis'], {
            'worker_key': WORKER, 'status': 'FAIL', 'observation': identity,
            'unknown_reason': None})

    def test_dispatch_without_a_captured_gate_read_records_unknown(self):
        self.observe('PASS')
        developer, reads = self.dispatch(cli.run_task_delegate)
        self.assertEqual(developer['quota_basis'], _unknown(WORKER))
        self.assertEqual(reads, 0)


class StoredQuotaBasisTests(_Case):
    def task(self):
        task = test_task_store.TaskStoreTests._codex_dispatch_task(None)
        self.store.create(task)
        return task

    def write(self, task, basis):
        developer = dict(test_task_store.TaskStoreTests._developer_assignment(),
                         quota_basis=basis)
        return self.store.compare_and_update(
            task['task_id'], expected={'developer': None}, developer=developer)

    def test_each_basis_persists(self):
        worker = 'codex-developer'
        for basis in (_observed(worker, 'FAIL'), _observed(worker, 'OK'),
                      _no_observation(worker), _unknown(worker)):
            with self.subTest(status=basis['status']):
                task = self.task()
                self.write(task, basis)
                self.assertEqual(
                    self.store.get(task['task_id'])['developer']['quota_basis'], basis)

    def test_record_without_the_field_stays_valid(self):
        task = self.task()
        saved = self.store.compare_and_update(
            task['task_id'], expected={'developer': None},
            developer=test_task_store.TaskStoreTests._developer_assignment())
        self.assertNotIn('quota_basis', saved['developer'])

    def test_malformed_basis_is_refused(self):
        worker = 'codex-developer'
        ok = _observed(worker, 'OK')
        observation = ok['observation']
        cases = (
            None, {}, 'OK', dict(ok, extra=None), _no_observation('agy'),
            dict(ok, status='PASS'), dict(ok, status=['OK']),
            dict(ok, observation=None),
            dict(ok, unknown_reason='QUOTA_GATE_READ_UNAVAILABLE'),
            dict(_no_observation(worker), observation=observation),
            dict(_unknown(worker), unknown_reason=None),
            dict(_unknown(worker), unknown_reason='OTHER_REASON'),
            dict(_unknown(worker), observation=observation),
            dict(ok, observation=dict(observation, extra=None)),
            dict(ok, observation=dict(observation, observed_at='soon')),
            dict(ok, observation=dict(observation, fresh_until=None)),
            dict(ok, observation=dict(observation, source='OTHER')),
            dict(ok, observation=dict(observation, evidence_sha256='e')),
        )
        task = self.task()
        for basis in cases:
            with self.subTest(basis=basis):
                with self.assertRaises(LLMToolError):
                    self.write(task, basis)
        self.assertIsNone(self.store.get(task['task_id'])['developer'])


if __name__ == '__main__':
    unittest.main()
