"""#3353: holder metadata for the store-wide continues lock."""
import io
import json
import os
import tempfile
import time
import unittest
from argparse import Namespace
from pathlib import Path
from unittest.mock import patch

from llmtool import (lineage_counts, task_store as task_store_module,
                     task_submission_cli as cli)
from llmtool.errors import LLMToolError
from llmtool.task_store import (CONTINUES_LOCK_HOLDER_PENDING, CONTINUES_LOCK_NAME,
                                TaskStore)

RESPONSE = json.dumps({
    'schema_version': 1, 'summary': 'Bounded continuation test.',
    'developer_assignment': {'route': 'claude', 'risk': 'LOW',
                             'goal': 'Continue the earlier Task.',
                             'acceptance': ['Repair counts carry over the chain.']}})


def tid(number):
    return f'{number:032x}'


class ContinuesLockMetadataTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.store = TaskStore(Path(temp.name).resolve() / 'tasks')
        self.lock_path = self.store.root / CONTINUES_LOCK_NAME

    def metadata(self):
        return json.loads(self.lock_path.read_text(encoding='utf-8'))

    def record_pm(self, continues=None, task_id=None):
        args = Namespace(stdin_json=True, pm_session_id=None, pm_runtime=None,
                         pm_cwd=None, continues=continues)
        return cli.run_task_record_pm(
            args, store=self.store, return_record=True, task_id=task_id,
            input_stream=io.StringIO(json.dumps({
                'request': 'Continue the earlier bounded Task.', 'response': RESPONSE})))

    def test_metadata_is_written_and_cleared_with_the_lock(self):
        holder = tid(1)
        with self.store.continues_lock(holder=holder):
            value = self.metadata()
            self.assertEqual(value['holder'], holder)
            self.assertIsInstance(value['started_at'], float)
        self.assertEqual(self.lock_path.read_text(encoding='utf-8'), '')

    def test_a_lock_without_a_holder_is_pending(self):
        with self.store.continues_lock():
            self.assertEqual(self.metadata()['holder'], CONTINUES_LOCK_HOLDER_PENDING)
        self.assertEqual(self.lock_path.read_text(encoding='utf-8'), '')

    def test_metadata_is_cleared_after_an_error_under_the_lock(self):
        with self.assertRaises(RuntimeError):
            with self.store.continues_lock(holder=tid(2)):
                self.assertNotEqual(self.lock_path.read_text(encoding='utf-8'), '')
                raise RuntimeError('the body failed')
        self.assertEqual(self.lock_path.read_text(encoding='utf-8'), '')
        with self.store.continues_lock(holder=tid(3)):
            self.assertEqual(self.metadata()['holder'], tid(3))

    def test_stale_metadata_never_blocks_a_later_lock(self):
        self.store._ensure_root()
        self.lock_path.write_text(json.dumps({
            'holder': tid(4), 'started_at': time.time() - 60}), encoding='utf-8')
        self.lock_path.chmod(0o600)
        with self.store.continues_lock(holder=tid(5)):
            self.assertEqual(self.metadata()['holder'], tid(5))
        self.assertEqual(self.lock_path.read_text(encoding='utf-8'), '')

    def test_a_refusal_reports_the_holder_and_held_seconds(self):
        holder = tid(6)
        with patch.object(task_store_module, 'LINEAGE_LOCK_TIMEOUT_SECONDS', 0.2):
            with self.store.continues_lock(holder=holder):
                time.sleep(1.05)
                with self.assertRaises(LLMToolError) as caught:
                    with lineage_counts.continues_lock(self.store):
                        self.fail('the continues lock was taken twice')
        error = caught.exception
        self.assertEqual(error.continues_code, 'CONTINUES_LOCK_UNAVAILABLE')
        self.assertEqual(error.continues_holder, holder)
        self.assertGreaterEqual(error.continues_held_seconds, 1)
        self.assertEqual(
            str(error),
            f'CONTINUES_LOCK_UNAVAILABLE holder={holder} '
            f'held_seconds={error.continues_held_seconds}')

    def test_a_holder_without_metadata_reports_pending(self):
        directory = self.store._dirfd()
        lock_fd = self.store._lock_sidecar(
            directory, CONTINUES_LOCK_NAME, exclusive=True,
            code='TASK_CONTINUES_LOCK', timeout=1)
        try:
            with patch.object(task_store_module, 'LINEAGE_LOCK_TIMEOUT_SECONDS', 0.2):
                with self.assertRaises(LLMToolError) as caught:
                    with lineage_counts.continues_lock(self.store):
                        self.fail('the continues lock was taken twice')
            error = caught.exception
            self.assertEqual(error.continues_holder, CONTINUES_LOCK_HOLDER_PENDING)
            self.assertEqual(error.continues_held_seconds, 0)
            self.assertIn('holder=pending held_seconds=0', str(error))
        finally:
            self.store._unlock_sidecar(lock_fd)
            os.close(directory)

    def test_record_pm_names_the_new_task_and_clears_the_metadata(self):
        predecessor = self.record_pm()['task_id']
        holder = tid(7)
        seen = {}
        real = lineage_counts.check_continues

        def check(store, task_id, predecessor_id):
            real(store, task_id, predecessor_id)
            seen.update(self.metadata())

        with patch.object(lineage_counts, 'check_continues', side_effect=check):
            saved = self.record_pm(continues=predecessor, task_id=holder)
        self.assertEqual(saved['task_id'], holder)
        self.assertEqual(seen['holder'], holder)
        self.assertEqual(self.lock_path.read_text(encoding='utf-8'), '')

    def test_record_pm_clears_the_metadata_when_the_create_fails(self):
        predecessor = self.record_pm()['task_id']
        with patch.object(self.store, 'create', side_effect=OSError('disk')):
            with self.assertRaises(LLMToolError):
                self.record_pm(continues=predecessor)
        self.assertEqual(self.lock_path.read_text(encoding='utf-8'), '')
        with self.store.continues_lock(holder=tid(8)):
            self.assertEqual(self.metadata()['holder'], tid(8))


if __name__ == '__main__':
    unittest.main()
