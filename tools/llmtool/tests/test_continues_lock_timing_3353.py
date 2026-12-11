"""#3353 timing: the continues lock record names the holder's part and part seconds.

Every timing value comes from a stand-in clock; nothing is pinned by real time.
"""
import io
import json
import os
import re
import tempfile
import unittest
from argparse import Namespace
from pathlib import Path
from unittest.mock import patch

from llmtool import (lineage_counts, task_store as task_store_module,
                     task_submission_cli as cli)
from llmtool.errors import LLMToolError
from llmtool.task_store import CONTINUES_LOCK_NAME, TaskStore

RESPONSE = json.dumps({
    'schema_version': 1, 'summary': 'Bounded continuation test.',
    'developer_assignment': {'route': 'claude', 'risk': 'LOW',
                             'goal': 'Continue the earlier Task.',
                             'acceptance': ['Repair counts carry over the chain.']}})
TIMED_FIELDS = {'holder', 'started_at', 'part', 'parts'}
REFUSAL_FIELDS = {'continues_code', 'continues_holder', 'continues_held_seconds',
                  'continues_part', 'continues_parts'}


def tid(number):
    return f'{number:032x}'


def stand_in_clock(*readings):
    """Return each reading once, in order; a further call fails loudly."""
    values = list(readings)

    def clock():
        return values.pop(0)
    return patch.object(task_store_module, '_continues_part_clock', side_effect=clock)


class ContinuesLockTimingTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.store = TaskStore(Path(temp.name).resolve() / 'tasks')
        self.lock_path = self.store.root / CONTINUES_LOCK_NAME

    def raw(self):
        return self.lock_path.read_text(encoding='utf-8')

    def record_pm(self, continues=None, task_id=None):
        args = Namespace(stdin_json=True, pm_session_id=None, pm_runtime=None,
                         pm_cwd=None, continues=continues)
        return cli.run_task_record_pm(
            args, store=self.store, return_record=True, task_id=task_id,
            input_stream=io.StringIO(json.dumps({
                'request': 'Continue the earlier bounded Task.', 'response': RESPONSE})))

    def busy_refusal(self):
        with patch.object(task_store_module, 'LINEAGE_LOCK_TIMEOUT_SECONDS', 0):
            with self.assertRaises(LLMToolError) as caught:
                with lineage_counts.continues_lock(self.store):
                    self.fail('the continues lock was taken twice')
        return caught.exception

    def test_the_held_record_names_the_part_in_progress_and_finished_seconds(self):
        predecessor = self.record_pm()['task_id']
        holder = tid(0x31)
        listing, after_check = [], {}
        real_ids, real_check = self.store.task_ids, lineage_counts.check_continues

        def task_ids():
            text = self.raw() if self.lock_path.exists() else ''
            if text:
                listing.append(json.loads(text))
            return real_ids()

        def check(store, task_id, predecessor_id):
            real_check(store, task_id, predecessor_id)
            after_check['raw'] = self.raw()

        with stand_in_clock(100.0, 101.5, 102.0, 105.0, 105.25), \
             patch.object(self.store, 'task_ids', side_effect=task_ids), \
             patch.object(lineage_counts, 'check_continues', side_effect=check):
            saved = self.record_pm(continues=predecessor, task_id=holder)
        self.assertEqual(saved['continues'], predecessor)
        # While the store is listed, listing is the part in progress.
        self.assertEqual(listing[0]['part'], 'list_store')
        self.assertEqual(listing[0]['parts'], {})
        # Before the create: every check part is finished with stand-in seconds.
        value = json.loads(after_check['raw'])
        self.assertEqual(set(value), TIMED_FIELDS)
        self.assertEqual(value['holder'], holder)
        self.assertEqual(value['part'], 'create')
        self.assertEqual(value['parts'], {'list_store': 1.5, 'read_predecessor': 0.5,
                                          'scan_successors': 3.0, 'walk_chain': 0.25})
        # Nothing but the holder's Task ID, part names and seconds is added.
        self.assertNotIn(predecessor, after_check['raw'])
        self.assertEqual(self.raw(), '')   # cleared with the lock

    def test_a_refused_waiter_reports_the_parts_beside_the_holder(self):
        holder = tid(0x32)
        with stand_in_clock(10.0, 12.0, 12.5):
            with self.store.continues_lock(holder=holder):
                for part in ('list_store', 'read_predecessor', 'scan_successors'):
                    self.store.continues_lock_part(part)
                error = self.busy_refusal()
        self.assertEqual(error.continues_code, 'CONTINUES_LOCK_UNAVAILABLE')
        self.assertEqual(error.continues_holder, holder)
        self.assertIs(type(error.continues_held_seconds), int)
        self.assertEqual(error.continues_part, 'scan_successors')
        self.assertEqual(error.continues_parts,
                         {'list_store': 2.0, 'read_predecessor': 0.5})
        self.assertEqual(
            str(error),
            f'CONTINUES_LOCK_UNAVAILABLE holder={holder} '
            f'held_seconds={error.continues_held_seconds} part=scan_successors '
            'parts=list_store:2.000,read_predecessor:0.500')
        # Only the holder, held seconds, part names and seconds are added.
        self.assertEqual({name for name in vars(error) if name.startswith('continues')},
                         REFUSAL_FIELDS)

    def test_a_two_field_record_reads_as_before(self):
        holder, started_at = tid(0x33), 1700000000.25
        directory = self.store._dirfd()
        lock_fd = self.store._lock_sidecar(
            directory, CONTINUES_LOCK_NAME, exclusive=True,
            code='TASK_CONTINUES_LOCK', timeout=1)
        try:
            TaskStore._write_continues_lock_metadata(lock_fd, holder, started_at)
            self.assertEqual(set(json.loads(self.raw())), {'holder', 'started_at'})
            self.assertEqual(TaskStore._continues_lock_metadata_at(directory),
                             (holder, started_at))
            self.assertEqual(TaskStore._continues_lock_record_at(directory),
                             (holder, started_at, None, None))
            error = self.busy_refusal()
            self.assertEqual(error.continues_holder, holder)
            self.assertFalse(hasattr(error, 'continues_part'))
            self.assertFalse(hasattr(error, 'continues_parts'))
            self.assertRegex(str(error), '^' + re.escape(
                f'CONTINUES_LOCK_UNAVAILABLE holder={holder} held_seconds=') + r'\d+$')
            # Over the two-field size limit it is still doubt, as before.
            padded = json.dumps({'holder': holder, 'started_at': started_at}) + ' ' * 300
            os.lseek(lock_fd, 0, os.SEEK_SET)
            os.ftruncate(lock_fd, 0)
            os.write(lock_fd, padded.encode('utf-8'))
            self.assertEqual(TaskStore._continues_lock_metadata_at(directory),
                             ('pending', None))
        finally:
            self.store._unlock_sidecar(lock_fd)
            os.close(directory)


if __name__ == '__main__':
    unittest.main()
