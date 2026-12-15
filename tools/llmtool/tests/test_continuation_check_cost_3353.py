"""Continuation check cost: reads of one Task's check do not grow with unrelated Tasks.

On a real TaskStore the continuation check of `task advance` and record-pm's
check of a continues link read the records of the Task's own chain, plus only
records that the links summary beside the store does not cover. Reads are
counted, never timed. The answers are pinned against the full read of every
record, as before. All values are synthetic; no git, GitHub or provider call is
made.
"""

import contextlib
import hashlib
import io
import json
import tempfile
import threading
import unittest
from argparse import Namespace
from pathlib import Path
from unittest.mock import patch

from llmtool import lineage_counts, task_advance
from llmtool import task_store as task_store_module
from llmtool import task_submission_cli as cli
from llmtool.task_store import TaskStore, new_id

import review_trust_fixture

PM = 'pm-continuation-cost'
SUMMARY = task_store_module.CONTINUES_SUMMARY_NAME
RESPONSE = json.dumps({
    'schema_version': 1, 'summary': 'Bounded continuation cost test.',
    'developer_assignment': {'route': 'claude', 'risk': 'LOW',
                             'goal': 'Continue the earlier Task.',
                             'acceptance': ['The check reads only its chain.']}})


def setUpModule():
    review_trust_fixture.start_module()


def tearDownModule():
    review_trust_fixture.stop_module()


class CostCase(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.store = TaskStore(Path(temp.name).resolve() / 'tasks')

    def task(self, continues=None, task_id=None):
        request = 'Bounded continuation cost test Task.'
        record = cli._record(task_id or new_id(), new_id(), PM, 'pm-profile', request,
                             state='PM_RESPONDED', provider_type='openai-compatible',
                             model='pm-model', backend='NO_NATIVE_SESSION_ID_EXPOSED',
                             request_sha=hashlib.sha256(request.encode()).hexdigest())
        record.update(pm_route_binding={'type': 'openai-compatible', 'model': 'pm-model',
                                        'base_url': None}, response='PM reply.')
        if continues is not None:
            record['continues'] = continues
        self.store.create(record)
        return record['task_id']

    def unrelated(self, count):
        for number in range(count):
            # Unrelated chains of two Tasks, as in a store of many Tasks.
            first = self.task()
            if number % 2:
                self.task(continues=first)

    @contextlib.contextmanager
    def counted_reads(self):
        """Yield the list of Task IDs whose record file is read."""
        real, reads = TaskStore._read_raw_at, []

        def read(store, directory, task_id):
            reads.append(task_id)
            return real(store, directory, task_id)
        with patch.object(TaskStore, '_read_raw_at', read):
            yield reads

    def check(self, task_id):
        with lineage_counts.continues_read_lock(self.store):
            return task_advance._newest_live_continuation(self.store, task_id)

    def full_read_answer(self, task_id):
        """The answer of the full read of every record (the check before this change)."""
        with patch.object(lineage_counts, '_indexed_store', return_value=False):
            return task_advance._newest_live_continuation(self.store, task_id)


class AdvanceCheckCostTests(CostCase):
    def test_reads_of_a_warm_check_do_not_grow_with_unrelated_tasks(self):
        first = self.task()
        second = self.task(continues=first)
        counts = []
        for added in (10, 60):
            self.unrelated(added)
            # The first check after new Tasks reads them once into the summary.
            self.assertEqual(self.check(first), (second, True))
            with self.counted_reads() as reads:
                self.assertEqual(self.check(first), (second, True))
            counts.append(sorted(reads))
        self.assertEqual(counts, [sorted([first, second])] * 2)

    def test_answers_match_the_full_read(self):
        a = self.task()
        b = self.task(continues=a)
        c = self.task(continues=b)
        self.unrelated(4)
        cases = {'chain names the newest': (a, (c, True)),
                 'newest is not continued': (c, (None, False))}
        fork = self.task()
        self.task(continues=fork)
        self.task(continues=fork)
        cases['fork names no Task'] = (fork, (None, True))
        abandoned_root = self.task()
        abandoned = self.task(continues=abandoned_root)
        live = self.task(continues=abandoned)
        self.store.abandon(abandoned, pm_session_id=PM, reason='Synthetic abandonment.')
        cases['live Task below an abandoned one'] = (abandoned_root, (live, True))
        only_root = self.task()
        only = self.task(continues=only_root)
        self.store.abandon(only, pm_session_id=PM, reason='Synthetic abandonment.')
        cases['abandoned only'] = (only_root, (None, False))
        # A loop: each Task's link names the other (the store checks link shape only).
        loop_first, loop_second = new_id(), new_id()
        self.task(continues=loop_second, task_id=loop_first)
        self.task(continues=loop_first, task_id=loop_second)
        cases['loop names no Task'] = (loop_first, (None, True))
        for name, (task_id, expected) in cases.items():
            with self.subTest(name):
                self.assertEqual(self.check(task_id), expected)
                self.assertEqual(self.full_read_answer(task_id), expected)

    def test_a_record_pm_continuation_is_seen_by_the_next_check(self):
        first = self.task()
        self.unrelated(6)
        self.assertEqual(self.check(first), (None, False))   # summary now covers the store
        args = Namespace(stdin_json=True, pm_session_id=None, pm_runtime=None,
                         pm_cwd=None, continues=first)
        successor = cli.run_task_record_pm(
            args, store=self.store, return_record=True,
            input_stream=io.StringIO(json.dumps({
                'request': 'Continue the earlier bounded Task.',
                'response': RESPONSE})))['task_id']
        self.assertEqual(self.check(first), (successor, True))

    def test_a_record_the_summary_does_not_cover_and_cannot_be_read_is_unchecked(self):
        first = self.task()
        self.assertEqual(self.check(first), (None, False))
        other = self.task()
        (self.store.root / (other + '.json')).write_bytes(b'not json')
        with self.assertRaises(lineage_counts.ContinuationCheckUnmade):
            self.check(first)


class SummaryTrustTests(CostCase):
    def summary_path(self):
        return self.store.root / SUMMARY

    def test_a_missing_or_untrusted_summary_is_rebuilt_from_every_record(self):
        first = self.task()
        second = self.task(continues=first)
        self.unrelated(6)
        self.assertEqual(self.check(first), (second, True))
        stored = self.store.task_ids()
        valid = self.summary_path().read_bytes()
        value = json.loads(valid)
        tampered = dict(value, tasks=dict(value['tasks']))
        tampered['tasks'][second] = [None] + tampered['tasks'][second][1:]
        cases = {'missing': None, 'not json': b'not json',
                 'digest does not bind it': task_store_module._json_bytes(tampered)}
        for name, raw in cases.items():
            with self.subTest(name):
                if raw is None:
                    self.summary_path().unlink()
                else:
                    self.summary_path().write_bytes(raw)
                with self.counted_reads() as reads:
                    self.assertEqual(self.check(first), (second, True))
                # Every record is read once to rebuild, plus the chain itself.
                self.assertEqual(sorted(set(reads)), sorted(stored))
                self.assertEqual(json.loads(self.summary_path().read_bytes()), value)
                with self.counted_reads() as reads:
                    self.assertEqual(self.check(first), (second, True))
                self.assertEqual(sorted(reads), sorted([first, second]))

    def test_an_entry_whose_file_changed_is_read_again(self):
        first = self.task()
        second = self.task(continues=first)
        self.assertEqual(self.check(first), (second, True))
        value = json.loads(self.summary_path().read_bytes())
        # A stale entry: no link, for a file identity that is no longer the record's.
        entry = value['tasks'][second]
        value['tasks'][second] = [None, entry[1], entry[2] + 1, *entry[3:]]
        value['summary_sha256'] = TaskStore._continues_summary_digest(value['tasks'])
        self.summary_path().write_bytes(task_store_module._json_bytes(value))
        with self.counted_reads() as reads:
            self.assertEqual(self.check(first), (second, True))
        self.assertEqual(reads.count(second), 2)   # once for the summary, once as chain


class SummaryWriterTests(CostCase):
    """Security review v93 F1: only a continues lock holder writes the summary."""

    def store_state(self):
        """Every entry of the store directory with its bytes and file identity."""
        state = {}
        for path in sorted(self.store.root.iterdir()):
            info = path.stat()
            state[path.name] = (path.read_bytes(), info.st_ino, info.st_mtime_ns,
                                info.st_ctime_ns)
        return state

    def test_a_plan_run_on_a_store_with_no_summary_leaves_the_store_as_it_was(self):
        first = self.task()
        second = self.task(continues=first)
        self.unrelated(4)
        before = self.store_state()
        self.assertNotIn(SUMMARY, before)
        planned = task_advance.plan_advance(task_id=first, store=self.store)
        self.assertEqual((planned['codes'], planned['result']),
                         ([task_advance.TASK_ADVANCE_CONTINUED],
                          {'continued_task_id': second}))
        self.assertEqual(self.store_state(), before)

    def test_an_unlocked_check_answers_and_never_replaces_a_stale_summary(self):
        first = self.task()
        self.assertEqual(self.check(first), (None, False))
        second = self.task(continues=first)   # the summary does not cover it
        before = self.store_state()
        with self.counted_reads() as reads:
            self.assertEqual(task_advance._newest_live_continuation(self.store, first),
                             (second, True))
        # Only the uncovered record, then the chain, is read; nothing is written.
        self.assertEqual(sorted(reads), sorted([first, second, second]))
        self.assertEqual(self.store_state(), before)

    def test_the_advance_check_keeps_the_summary_only_when_the_lock_is_free(self):
        first = self.task()
        self.unrelated(4)
        with self.held_elsewhere():
            with lineage_counts.continues_summary_hold(self.store) as held:
                self.assertFalse(held)
                self.assertEqual(task_advance._newest_live_continuation(
                    self.store, first), (None, False))
            self.assertFalse(self.summary_exists())
        with lineage_counts.continues_summary_hold(self.store) as held:
            self.assertTrue(held)
            self.assertEqual(task_advance._newest_live_continuation(self.store, first),
                             (None, False))
        self.assertTrue(self.summary_exists())
        with self.counted_reads() as reads, \
                lineage_counts.continues_summary_hold(self.store):
            task_advance._newest_live_continuation(self.store, first)
        self.assertEqual(reads, [first])

    def summary_exists(self):
        return (self.store.root / SUMMARY).exists()

    @contextlib.contextmanager
    def held_elsewhere(self):
        """record-pm's exclusive continues lock, held by another thread."""
        taken, release = threading.Event(), threading.Event()

        def hold():
            with TaskStore(self.store.root).continues_lock():
                taken.set()
                release.wait(timeout=60)
        holder = threading.Thread(target=hold, daemon=True)
        holder.start()
        self.assertTrue(taken.wait(timeout=60))
        try:
            yield
        finally:
            release.set()
            holder.join(timeout=60)


class RecordPmCheckCostTests(CostCase):
    def test_check_continues_reads_do_not_grow_and_mark_every_part(self):
        counts = []
        for added in (10, 60):
            self.unrelated(added)
            predecessor = self.task()
            with self.store.continues_lock():
                lineage_counts.check_continues(self.store, new_id(), predecessor)
            parts = []
            with self.counted_reads() as reads, \
                    patch.object(TaskStore, 'continues_lock_part',
                                 lambda _store, part: parts.append(part)), \
                    self.store.continues_lock():
                self.assertIsNone(lineage_counts.check_continues(
                    self.store, new_id(), predecessor))
            counts.append(reads == [predecessor])
            self.assertEqual(tuple(parts), task_store_module.CONTINUES_LOCK_PARTS)
        self.assertEqual(counts, [True, True])

    def test_a_successor_is_still_refused_from_the_summary(self):
        predecessor = self.task()
        successor = self.task(continues=predecessor)
        self.unrelated(6)
        for _ in range(2):   # cold, then from the summary
            with self.store.continues_lock(), self.assertRaises(Exception) as caught:
                lineage_counts.check_continues(self.store, new_id(), predecessor)
            self.assertEqual(caught.exception.continues_code,
                             'CONTINUES_PREDECESSOR_HAS_SUCCESSOR')
            self.assertEqual(caught.exception.continues_successor, successor)


if __name__ == '__main__':
    unittest.main()
