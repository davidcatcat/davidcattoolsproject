"""#1019 A11c G2: a repair dispatch records the quota basis its own gate read.

The repair Task, its policy and its recorder are real or shared test fixtures.
Only the availability view, the D6 boundary and the delegate call are replaced,
so the arguments a repair hands to the Developer route are the real ones. All
values are synthetic; no credential-shaped string appears here (Owner #763 A).
"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import hashlib
from pathlib import Path
import sys
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
for path in (ROOT, Path(__file__).resolve().parent):
    if str(path) not in sys.path:
        sys.path.insert(0, str(path))

from llmtool import lineage_counts  # noqa: E402
from llmtool import review_repair  # noqa: E402
from llmtool import task_store  # noqa: E402
from llmtool import task_submission_cli as cli  # noqa: E402
from llmtool import worker_availability as wa  # noqa: E402
from llmtool.errors import LLMToolError  # noqa: E402

import review_trust_fixture
import test_review_repair as repair_fixtures
import worker_policy_fixture

WORKER = 'agy'
DIGEST = 'e' * 64
IDENTITY = {
    'observed_at': '2026-12-01T00:00:00Z',
    'fresh_until': '2026-12-01T00:30:00Z',
    'source': 'TEST_FIXTURE',
    'evidence_sha256': DIGEST,
}


def setUpModule():
    review_trust_fixture.start_module()


def tearDownModule():
    review_trust_fixture.stop_module()


def _observed(status):
    return {'worker_key': WORKER, 'status': status,
            'observation': dict(IDENTITY), 'unknown_reason': None}


def _no_observation():
    return {'worker_key': WORKER, 'status': 'NO_OBSERVATION',
            'observation': None, 'unknown_reason': None}


def _unknown():
    return {'worker_key': WORKER, 'status': 'UNKNOWN', 'observation': None,
            'unknown_reason': task_store.QUOTA_BASIS_UNKNOWN_REASON}


def _view(status):
    """One availability view holding this worker's quota layer entry."""
    entry = {'status': status}
    if status in ('FAIL', 'PASS'):
        entry.update(IDENTITY)
    return {WORKER: {wa.QUOTA_LAYER: entry}}


class _ViewStore:
    """The repair fixture store with its one availability read replaced."""

    def __init__(self, inner, view=None, error=None):
        self._inner = inner
        self._view = view
        self._error = error

    def get_worker_observations(self):
        if self._error is not None:
            raise self._error
        return self._view

    def __getattr__(self, name):
        return getattr(self._inner, name)


class _SequentialViewStore:
    """A repair store whose availability reads return different results in order."""

    def __init__(self, inner, results):
        self._inner = inner
        self._results = list(results)
        self.reads = 0

    def get_worker_observations(self):
        self.reads += 1
        result = self._results[min(self.reads - 1, len(self._results) - 1)]
        if isinstance(result, Exception):
            raise result
        return result

    def __getattr__(self, name):
        return getattr(self._inner, name)


class _ConcurrentReadStore:
    """A repair store whose first availability read waits for another reader."""

    def __init__(self, view):
        self._view = view
        self.first_read = threading.Event()
        self.unrelated_read = threading.Event()
        self._reads = 0
        self._lock = threading.Lock()

    def get_worker_observations(self):
        with self._lock:
            self._reads += 1
            first = self._reads == 1
        if first:
            self.first_read.set()
            self.unrelated_read.wait(5)
        return self._view

    @property
    def reads(self):
        with self._lock:
            return self._reads


class _OverlapStore:
    """A repair store whose two concurrent availability reads wait for each other."""

    def __init__(self, views):
        self._views = views
        self._barrier = threading.Barrier(len(views))
        self.reads = 0
        self._lock = threading.Lock()

    def get_worker_observations(self):
        name = threading.current_thread().name
        with self._lock:
            self.reads += 1
        self._barrier.wait(5)
        return self._views[name]


class RepairQuotaBasisTests(unittest.TestCase):
    def setUp(self):
        now = datetime.now(timezone.utc).replace(microsecond=0)
        IDENTITY['observed_at'] = (now - timedelta(minutes=1)).strftime(
            '%Y-%m-%dT%H:%M:%SZ')
        IDENTITY['fresh_until'] = (now + timedelta(minutes=30)).strftime(
            '%Y-%m-%dT%H:%M:%SZ')
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.store = repair_fixtures.TempTaskStore(
            temporary.name, repair_fixtures._record())
        self.policy_path = worker_policy_fixture.install(self)

    def _store(self, view=None, error=None):
        return _ViewStore(self.store, view=view, error=error)

    def _dispatch(self, *, view=None, error=None, auto=False, receipt=None):
        captured = []

        def recorder(**request):
            return {'task_id': request['repair_task_id'],
                    'pm_assignment': {'acceptance': list(
                        request['developer']['acceptance'])}}

        def delegate(args, store):
            captured.append(args)
            return 0

        registration = SimpleNamespace(root='/registered/synthetic-d6')
        kwargs = {
            'store': self._store(view=view, error=error),
            'task_id': repair_fixtures.TASK,
            'executor_task': repair_fixtures.EXECUTOR,
            'pr_number': repair_fixtures.PR,
            'current_head': lambda _task, _executor: repair_fixtures.HEAD,
            'repair_task_recorder': recorder,
            'delegate_callable': delegate,
            'auto': auto,
        }
        if receipt is None:
            kwargs['github_get'] = lambda _path: [repair_fixtures._comment()]
        else:
            kwargs['remote_test_receipt'] = receipt
        with mock.patch.object(review_repair.worker_dispatch, 'evaluate',
                               return_value=SimpleNamespace(allowed=True)), \
                mock.patch.object(review_repair, '_registered_d6',
                                  return_value=(registration, None)), \
                mock.patch.object(review_repair.worker_availability,
                                  'route_pause_code', return_value=None), \
                mock.patch.object(cli, '_scope_advice_items', return_value=[]):
            if auto:
                with mock.patch.object(lineage_counts, 'chain_key',
                                       return_value='synthetic-chain'), \
                        mock.patch.object(lineage_counts, 'acquire_chain_lock',
                                          return_value=lambda: None), \
                        mock.patch.object(lineage_counts, 'chain_review_repairs',
                                          return_value=0), \
                        mock.patch.object(lineage_counts, 'lineage_counts',
                                          return_value={
                                              'review_repairs': 0,
                                              'review_heads': {},
                                              'test_fails': 0}), \
                        mock.patch.object(lineage_counts, 'chain_debug_used',
                                          return_value=(0, None)):
                    review_repair.repair_review(**kwargs)
            else:
                review_repair.repair_review(**kwargs)
        self.assertEqual(len(captured), 1)
        return captured[0]

    def _receipt(self):
        task = self.store.get(repair_fixtures.TASK)
        receipt = {
            'task_id': task['task_id'], 'run_id': task['run_id'],
            'executor_task': repair_fixtures.EXECUTOR, 'result': 'FAIL',
            'source_sha': repair_fixtures.HEAD,
            'modules': ['test_synthetic_repair'],
            'failure_excerpt': 'synthetic failing test output',
        }
        receipt['receipt_digest'] = hashlib.sha256(
            task_store._json_bytes(dict(receipt))).hexdigest()
        return receipt

    def test_one_gate_read_pins_each_status_and_its_observation(self):
        cases = (('PASS', _observed('OK'), False),
                 ('FAIL', _observed('FAIL'), True),
                 ('UNKNOWN', _no_observation(), False))
        for status, expected, failed in cases:
            with self.subTest(status=status):
                gate_failed, basis = review_repair._repair_quota_gate(
                    self._store(view=_view(status)), WORKER, 'agy')
                self.assertEqual(gate_failed, failed)
                self.assertEqual(basis, expected)

    def test_gate_passes_the_store_itself_and_reads_that_view_once(self):
        # v93 F1: the quota check receives the store object, never a proxy whose
        # __eq__ makes an assert_called_once_with pass for a different argument.
        store = self._store(view=_view('PASS'))
        with mock.patch.object(
                review_repair.worker_availability, 'fresh_quota_fail',
                wraps=review_repair.worker_availability.fresh_quota_fail) as gate:
            failed, basis = review_repair._repair_quota_gate(store, WORKER, 'agy')
        self.assertFalse(failed)
        self.assertEqual(basis, _observed('OK'))
        gate.assert_called_once_with(store, WORKER)
        self.assertIs(gate.call_args.args[0], store)
        self.assertNotIn('get_worker_observations', vars(store))

    def test_gate_read_failure_is_not_replaced_by_a_later_successful_read(self):
        store = _SequentialViewStore(
            self.store,
            [LLMToolError('WORKER_AVAILABILITY_INVALID'), _view('PASS')])
        _failed, basis = review_repair._repair_quota_gate(store, WORKER, 'agy')
        self.assertEqual(store.reads, 1)
        self.assertEqual(basis, _unknown())

    def test_gate_read_success_is_not_overwritten_by_a_later_failed_read(self):
        store = _SequentialViewStore(
            self.store,
            [_view('PASS'), LLMToolError('WORKER_AVAILABILITY_INVALID')])
        _failed, basis = review_repair._repair_quota_gate(store, WORKER, 'agy')
        self.assertEqual(store.reads, 1)
        self.assertEqual(basis, _observed('OK'))

    def test_a_concurrent_unrelated_read_cannot_change_the_captured_basis(self):
        # F1: the gate must not expose its capture by replacing the store reader.
        store = _ConcurrentReadStore(_view('PASS'))
        result = []

        def gate():
            result.append(review_repair._repair_quota_gate(store, WORKER, 'agy'))

        reader = threading.Thread(target=gate)
        reader.start()
        try:
            self.assertTrue(store.first_read.wait(5))
            self.assertEqual(store.get_worker_observations(), _view('PASS'))
        finally:
            store.unrelated_read.set()
            reader.join(5)
        self.assertFalse(reader.is_alive())
        self.assertEqual(result, [(False, _observed('OK'))])
        self.assertEqual(store.reads, 2)

    def test_overlapping_checks_keep_their_own_view_and_leave_the_store(self):
        store = _OverlapStore({'FAIL': _view('FAIL'), 'PASS': _view('PASS')})
        class_attributes = dict(vars(_OverlapStore))
        result = {}

        def gate(name):
            result[name] = review_repair._repair_quota_gate(store, WORKER, 'agy')

        readers = [threading.Thread(target=gate, args=(name,), name=name)
                   for name in ('FAIL', 'PASS')]
        for reader in readers:
            reader.start()
        for reader in readers:
            reader.join(5)
        self.assertFalse(any(reader.is_alive() for reader in readers))
        self.assertEqual(result['FAIL'], (True, _observed('FAIL')))
        self.assertEqual(result['PASS'], (False, _observed('OK')))
        self.assertEqual(store.reads, 2)
        self.assertEqual(set(vars(store)), {'_views', '_barrier', 'reads', '_lock'})
        self.assertNotIn('get_worker_observations', vars(store))
        self.assertEqual(dict(vars(_OverlapStore)), class_attributes)
        self.assertIsNot(wa._fresh_availability,
                         review_repair._captured_fresh_availability)

    def test_review_repair_dispatch_records_ok(self):
        args = self._dispatch(view=_view('PASS'))
        self.assertEqual(args.quota_basis, _observed('OK'))

    def test_review_repair_dispatch_records_no_observation(self):
        args = self._dispatch(view=_view('UNKNOWN'))
        self.assertEqual(args.quota_basis, _no_observation())

    def test_review_repair_dispatch_records_fail_from_the_view(self):
        original = review_repair.worker_availability.fresh_quota_fail

        def read_but_allow(store, worker):
            # The gate's own reader keeps this check's one view.
            original(store, worker)
            return False

        with mock.patch.object(review_repair.worker_availability,
                               'fresh_quota_fail', side_effect=read_but_allow):
            args = self._dispatch(view=_view('FAIL'))
        self.assertEqual(args.quota_basis, _observed('FAIL'))

    def test_remote_test_repair_dispatch_records_the_basis(self):
        args = self._dispatch(view=_view('PASS'), receipt=self._receipt())
        self.assertEqual(args.quota_basis, _observed('OK'))

    def test_automatic_review_repair_dispatch_records_the_basis(self):
        args = self._dispatch(view=_view('PASS'), auto=True)
        self.assertEqual(args.quota_basis, _observed('OK'))

    def test_failed_quota_read_records_the_fixed_unknown(self):
        args = self._dispatch(
            error=LLMToolError('WORKER_AVAILABILITY_INVALID'))
        self.assertEqual(args.quota_basis, _unknown())

    def test_repair_without_a_captured_gate_read_stays_unknown(self):
        # The same rule as main (#3092): no gate read is a fixed UNKNOWN.
        with mock.patch.object(review_repair, '_registered_d6',
                               return_value=(SimpleNamespace(root='/registered/d6'), None)), \
                mock.patch.object(cli, '_scope_advice_items', return_value=[]):
            args = review_repair._delegate_repair(
                task={'task_id': repair_fixtures.TASK,
                      'pm_assignment': {'acceptance': ['synthetic acceptance']}},
                developer=self.store.get(repair_fixtures.TASK)['developer'],
                packet={'task': repair_fixtures.TASK},
                executor_task=repair_fixtures.EXECUTOR,
                store=self.store,
                delegate=lambda args, store: args)
        self.assertEqual(args.quota_basis, None)
        self.assertEqual(cli._dispatch_quota_basis(args, 'agy'), _unknown())


if __name__ == '__main__':
    unittest.main()
