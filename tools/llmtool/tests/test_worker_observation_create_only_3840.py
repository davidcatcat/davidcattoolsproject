"""#3840: the worker observation write has a create-only mode (no caller yet)."""
import hashlib
import tempfile
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from llmtool.errors import LLMToolError
from llmtool.task_store import TaskStore

import review_trust_fixture
import worker_policy_fixture


def setUpModule():
    review_trust_fixture.start_module()


def tearDownModule():
    review_trust_fixture.stop_module()


def stamp(value):
    return value.astimezone(timezone.utc).replace(microsecond=0).strftime(
        '%Y-%m-%dT%H:%M:%SZ')


class WorkerObservationCreateOnlyTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve() / 'tasks'
        self.policy_path = worker_policy_fixture.install(self)
        self.store = TaskStore(self.root)

    def sidecar(self):
        return self.root / '.worker-availability.json'

    def write(self, *, worker='codex-developer', layer='quota', status='FAIL',
              evidence=b'bounded local evidence', store=None, **options):
        now = datetime.now(timezone.utc).replace(microsecond=0)
        return (store or self.store).record_worker_observation(
            worker_key=worker, layer=layer, status=status,
            observed_at=stamp(now - timedelta(seconds=1)),
            fresh_until=stamp(now + timedelta(hours=1)),
            source='LOCAL_OBSERVATION',
            evidence_sha256=hashlib.sha256(evidence).hexdigest(), **options)

    def test_create_only_on_absent_entry_is_stored(self):
        before = self.store.get_worker_observations()['codex-developer']['quota']
        self.assertEqual(before['status'], 'UNKNOWN')
        self.assertIsNone(before['observed_at'])

        saved = self.write(create_only=True)
        self.assertEqual(saved['codex-developer']['quota']['status'], 'FAIL')
        reopened = TaskStore(self.root).get_worker_observations()
        entry = reopened['codex-developer']['quota']
        self.assertEqual(entry['status'], 'FAIL')
        self.assertEqual(entry['evidence_sha256'],
                         hashlib.sha256(b'bounded local evidence').hexdigest())
        # Other worker/layer entries stay absent.
        self.assertEqual(reopened['codex-developer']['runtime']['status'], 'UNKNOWN')

    def test_create_only_beside_other_entries_is_stored(self):
        self.write(worker='codex-developer', layer='runtime', status='PASS')
        saved = self.write(create_only=True)
        self.assertEqual(saved['codex-developer']['quota']['status'], 'FAIL')
        self.assertEqual(saved['codex-developer']['runtime']['status'], 'PASS')

    def test_create_only_on_present_entry_is_refused_and_unchanged(self):
        self.write(status='PASS', evidence=b'first evidence')
        bytes_before = self.sidecar().read_bytes()
        view_before = self.store.get_worker_observations()['codex-developer']['quota']

        with self.assertRaises(LLMToolError) as caught:
            self.write(status='FAIL', evidence=b'second evidence', create_only=True)
        self.assertEqual(str(caught.exception), 'WORKER_AVAILABILITY_CHANGED')
        self.assertEqual(self.sidecar().read_bytes(), bytes_before)
        after = self.store.get_worker_observations()['codex-developer']['quota']
        self.assertEqual(after, view_before)
        self.assertEqual(after['status'], 'PASS')

    def test_create_only_on_expired_present_entry_is_refused(self):
        # An expired entry reads UNKNOWN but is still present in the store.
        now = datetime.now(timezone.utc).replace(microsecond=0)
        self.store.record_worker_observation(
            worker_key='codex-developer', layer='quota', status='PASS',
            observed_at=stamp(now - timedelta(days=2)),
            fresh_until=stamp(now - timedelta(days=1)),
            source='LOCAL_OBSERVATION',
            evidence_sha256=hashlib.sha256(b'old evidence').hexdigest())
        bytes_before = self.sidecar().read_bytes()
        with self.assertRaises(LLMToolError) as caught:
            self.write(create_only=True)
        self.assertEqual(str(caught.exception), 'WORKER_AVAILABILITY_CHANGED')
        self.assertEqual(self.sidecar().read_bytes(), bytes_before)

    def test_racing_create_only_writes_store_exactly_one(self):
        barrier = threading.Barrier(2)
        real_read = TaskStore._read_worker_availability_at

        def slow_read(store, directory):
            # Widen the window between the read and the write; the lock must
            # still serialise the two writers.
            record = real_read(store, directory)
            time.sleep(0.05)
            return record

        def attempt(index):
            store = TaskStore(self.root)
            barrier.wait(timeout=10)
            try:
                self.write(store=store, status='PASS' if index else 'FAIL',
                           evidence=('racer %d' % index).encode(), create_only=True)
            except LLMToolError as exc:
                return ('REFUSED', str(exc))
            return ('STORED', index)

        with patch.object(TaskStore, '_read_worker_availability_at', slow_read):
            with ThreadPoolExecutor(max_workers=2) as executor:
                results = list(executor.map(attempt, range(2)))

        stored = [item for item in results if item[0] == 'STORED']
        refused = [item for item in results if item[0] == 'REFUSED']
        self.assertEqual(len(stored), 1)
        self.assertEqual(refused, [('REFUSED', 'WORKER_AVAILABILITY_CHANGED')])
        winner = stored[0][1]
        entry = TaskStore(self.root).get_worker_observations()['codex-developer']['quota']
        self.assertEqual(entry['status'], 'PASS' if winner else 'FAIL')
        self.assertEqual(entry['evidence_sha256'],
                         hashlib.sha256(('racer %d' % winner).encode()).hexdigest())

    def test_create_only_with_expected_is_refused(self):
        # Absent entry: refused before any file is created.
        with self.assertRaises(LLMToolError) as caught:
            self.write(create_only=True, expected={'status': 'UNKNOWN'})
        self.assertEqual(caught.exception.task_store_error_code,
                         'WORKER_AVAILABILITY_INVALID')
        self.assertFalse(self.sidecar().exists())

        # Present entry with a matching expected value: still refused, unchanged.
        self.write(status='PASS')
        current = self.store.get_worker_observations()['codex-developer']['quota']
        bytes_before = self.sidecar().read_bytes()
        with self.assertRaises(LLMToolError) as caught:
            self.write(status='FAIL', create_only=True, expected=dict(current))
        self.assertEqual(caught.exception.task_store_error_code,
                         'WORKER_AVAILABILITY_INVALID')
        self.assertEqual(self.sidecar().read_bytes(), bytes_before)

    def test_create_only_must_be_a_bool(self):
        for value in (1, 'yes', None):
            with self.subTest(value=value):
                with self.assertRaises(LLMToolError) as caught:
                    self.write(create_only=value)
                self.assertEqual(caught.exception.task_store_error_code,
                                 'WORKER_AVAILABILITY_INVALID')
        self.assertFalse(self.sidecar().exists())

    def test_default_mode_is_unchanged(self):
        # Without create-only, a present entry is replaced as before.
        self.write(status='PASS')
        saved = self.write(status='FAIL', evidence=b'replacement evidence')
        self.assertEqual(saved['codex-developer']['quota']['status'], 'FAIL')
        # An expected value on an absent entry is still refused.
        bytes_before = self.sidecar().read_bytes()
        with self.assertRaises(LLMToolError) as caught:
            self.write(worker='opencode-developer', expected={'status': 'UNKNOWN'})
        self.assertEqual(str(caught.exception), 'WORKER_AVAILABILITY_CHANGED')
        self.assertEqual(self.sidecar().read_bytes(), bytes_before)


if __name__ == '__main__':
    unittest.main()
