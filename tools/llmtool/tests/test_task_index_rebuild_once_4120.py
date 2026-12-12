"""#4120: one stale-index rebuild at a time; waiters reuse the written index.

The tests count TaskStore reads to pin the rebuild sharing. They do not depend on
elapsed time: a scripted rebuild lock scores the interleaving of two calls.
"""
import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
from llmtool import task_index


def _record(task_id, **fields):
    """A synthetic index-shaped record (no real Task data, no credential values)."""
    base = {'task_id': task_id, 'created_at': '2026-11-14T00:00:00Z',
            'pm_session_id': None}
    base.update(fields)
    return base


class _Store:
    def __init__(self, root, records):
        self.root = root
        self.records = records
        self.gets = []

    def get(self, task_id):
        self.gets.append(task_id)
        return dict(self.records[task_id])

    def task_ids(self):
        return sorted(self.records)


class _ScriptedLock:
    def __init__(self):
        self.released = False

    def release(self):
        self.released = True


class _ScriptedLocks:
    """A stand-in for _acquire_rebuild_lock that can score an interleaving."""

    def __init__(self):
        self.calls = 0
        self.on_second = None

    def __call__(self, store):
        self.calls += 1
        if self.calls == 2 and self.on_second is not None:
            self.on_second()
        return _ScriptedLock()


class RebuildOnceTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.state = Path(temp.name).resolve() / 'state'
        self.root = self.state / 'tasks'
        self.root.mkdir(parents=True)
        os.chmod(self.state, 0o700)
        os.chmod(self.root, 0o700)
        self.ids = ['1' * 32, '2' * 32, '3' * 32]
        self.records = {
            task_id: _record(task_id,
                             created_at='2026-11-%02dT00:00:00Z' % (index + 1),
                             pm_session_id='pm-one' if index % 2 else None)
            for index, task_id in enumerate(self.ids)}
        for task_id in self.ids:
            (self.root / (task_id + '.json')).write_text('{}')
        self.store = _Store(self.root, self.records)

    def expected_rows(self):
        return [(task_id, self.records[task_id]['created_at'],
                 self.records[task_id]['pm_session_id'])
                for task_id in self.store.task_ids()]

    def test_side_by_side_calls_rebuild_stale_index_once_and_reuse_it(self):
        # A valid index for the current records, now stale for another package
        # content, like the index a merge leaves behind.
        seed = task_index.TaskStatusIndex(self.store)
        seed.scan(self.ids)
        seed.flush()
        self.store.gets.clear()
        locks = _ScriptedLocks()
        with patch.object(task_index, '_acquire_rebuild_lock', locks), \
                patch.object(task_index, 'validator_fingerprint',
                             return_value='0' * 64):
            first = task_index.TaskStatusIndex(self.store)
            rows_first, unreadable_first = first.scan(self.ids)
            self.assertEqual(sorted(self.store.gets), self.ids)
            self.store.gets.clear()
            # The second call starts while the first still holds the rebuild lock.
            locks.on_second = first.flush
            second = task_index.TaskStatusIndex(self.store)
            self.assertEqual(self.store.gets, [])
            rows_second, unreadable_second = second.scan(self.ids)
            second.flush()
        self.assertEqual(self.store.gets, [])
        self.assertEqual(rows_second, rows_first)
        self.assertEqual(rows_second, self.expected_rows())
        self.assertEqual(unreadable_second, unreadable_first)
        self.assertEqual(unreadable_second, 0)
        self.assertEqual(locks.calls, 2)

    def test_waiting_call_scans_when_rebuild_ends_without_writing(self):
        locks = _ScriptedLocks()
        with patch.object(task_index, '_acquire_rebuild_lock', locks):
            first = task_index.TaskStatusIndex(self.store)
            first.scan(self.ids)
            self.store.gets.clear()
            # The rebuild ends without writing the index, releasing its lock.
            locks.on_second = first.discard
            second = task_index.TaskStatusIndex(self.store)
            self.assertEqual(self.store.gets, [])
            rows, unreadable = second.scan(self.ids)
            second.flush()
        self.assertEqual(sorted(self.store.gets), self.ids)
        self.assertEqual(rows, self.expected_rows())
        self.assertEqual(unreadable, 0)

    def test_stalled_rebuild_lock_wait_is_bounded_and_scans(self):
        # A rebuilder stays alive holding the lock, so the bound passes. The
        # bound is replaced, never slept through.
        nonblocking = task_index.fcntl.LOCK_EX | task_index.fcntl.LOCK_NB
        operations = []

        def busy(_descriptor, operation):
            operations.append(operation)
            raise BlockingIOError

        with patch.object(task_index, '_REBUILD_LOCK_TIMEOUT_SECONDS', 0.0), \
                patch.object(task_index.fcntl, 'flock', busy):
            self.assertIsNone(task_index._acquire_rebuild_lock(self.state))
            index = task_index.TaskStatusIndex(self.store)
            self.assertIsNone(index._lock)
            rows, unreadable = index.scan(self.ids)
            index.flush()
        # Only non-blocking attempts: the call never waits without end.
        self.assertEqual(operations, [nonblocking, nonblocking])
        self.assertEqual(sorted(self.store.gets), self.ids)
        self.assertEqual(rows, self.expected_rows())
        self.assertEqual(unreadable, 0)

    def test_stale_entry_is_never_used_right_after_a_rebuild(self):
        locks = _ScriptedLocks()
        changed = self.ids[0]
        with patch.object(task_index, '_acquire_rebuild_lock', locks):
            first = task_index.TaskStatusIndex(self.store)
            first.scan(self.ids)
            self.store.gets.clear()

            def finish_rebuild_then_change():
                first.flush()
                self.records[changed] = _record(
                    changed, created_at='2026-12-01T00:00:00Z',
                    pm_session_id='pm-two')
                (self.root / (changed + '.json')).write_text('{"changed":true}')

            # The waiter reloads an index whose entry for `changed` is now stale.
            locks.on_second = finish_rebuild_then_change
            second = task_index.TaskStatusIndex(self.store)
            self.assertEqual(self.store.gets, [])
            rows, unreadable = second.scan(self.ids)
            second.flush()
        self.assertEqual(self.store.gets, [changed])
        self.assertEqual(unreadable, 0)
        self.assertEqual(rows, self.expected_rows())
        self.assertEqual(rows[0][1], '2026-12-01T00:00:00Z')

    def test_unusable_or_unlocked_index_location_scans_every_record(self):
        with patch.object(task_index, '_acquire_rebuild_lock', return_value=None):
            index = task_index.TaskStatusIndex(self.store)
            self.assertTrue(index.enabled)
            rows, unreadable = index.scan(self.ids)
            index.flush()
        self.assertEqual(rows, self.expected_rows())
        self.assertEqual(unreadable, 0)
        self.assertEqual(sorted(self.store.gets), self.ids)

        # A location the index may not use: every call reads the store itself.
        os.chmod(self.state, 0o777)
        try:
            self.store.gets.clear()
            disabled = task_index.TaskStatusIndex(self.store)
            self.assertFalse(disabled.enabled)
            rows, unreadable = disabled.scan(self.ids)
        finally:
            os.chmod(self.state, 0o700)
        self.assertEqual(rows, self.expected_rows())
        self.assertEqual(unreadable, 0)
        self.assertEqual(sorted(self.store.gets), self.ids)


if __name__ == '__main__':
    unittest.main()
