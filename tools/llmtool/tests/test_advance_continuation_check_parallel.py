"""#4116 follow-up: the continuation check is cheap enough for parallel advances.

Advances of unrelated Tasks on a store of many Tasks all get through their
checks at once: every check holds the continues lock at the same time, so no
check waits on another. A continuation that record-pm records while a check
reads cannot land during that read; it is seen by the next check. Outcomes are
pinned, never a time margin. All values are synthetic; no git, GitHub or
provider call is made.
"""

import contextlib
import copy
import threading
import unittest
from unittest.mock import Mock, patch

from llmtool import lineage_counts, task_advance
from llmtool import task_store as task_store_module

import test_task_advance as advance_fixture


def setUpModule():
    advance_fixture.setUpModule()


def tearDownModule():
    advance_fixture.tearDownModule()


HEAD = advance_fixture.HEAD
CODE = task_advance.TASK_ADVANCE_CONTINUED
UNCHECKED = task_advance.TASK_ADVANCE_CONTINUATION_UNCHECKED
PARALLEL = 6
FILLERS = 3000


def tid(number):
    return f'{number:032x}'


class _ManyStore:
    """A thread-safe in-memory store of many Tasks; the advanced Tasks are full."""

    def __init__(self, advanced):
        self.lock = threading.Lock()
        self.records = {}
        for number in range(1, FILLERS + 1):
            filler = {'task_id': tid(10_000 + number)}
            if number % 2 == 0:   # unrelated chains of two Tasks
                filler['continues'] = tid(10_000 + number - 1)
            self.records[filler['task_id']] = filler
        for task_id in advanced:
            self.records[task_id] = advance_fixture.base_record(task_id=task_id)
        self.writes = []

    def get(self, task_id):
        with self.lock:
            return copy.deepcopy(self.records[task_id])

    def task_ids(self):
        with self.lock:
            return list(self.records)

    def add(self, value):
        with self.lock:
            self.records[value['task_id']] = value

    def record_published_pr(self, *args):
        with self.lock:
            self.writes.append(('record_published_pr', args))

    def compare_and_update(self, task_id, **kwargs):
        with self.lock:
            self.writes.append(('compare_and_update', task_id))
            self.records[task_id].update(
                {key: value for key, value in kwargs.items() if key != 'expected'})
            return copy.deepcopy(self.records[task_id])


@contextlib.contextmanager
def advance_patches():
    """Reach the publish push, the first outside action, with its guard."""
    binding = {'root': '/repo/task', 'common_dir': '/repo/.git',
               'branch': 'feat/test', 'task_id': 'executor',
               'result_head': HEAD, 'recorded_result_head': HEAD,
               'dirty': False, 'state': 'CLEAN'}

    def publish_task(_record, _d6, _executor, *, git_runner=None, **_kwargs):
        git_runner('/repo/task', ['push', 'origin', 'HEAD:refs/heads/feat'])
        return {'pr': 17, 'head': HEAD}

    with patch.object(task_advance, '_publish_task', publish_task), \
         patch.object(task_advance, '_d6_snapshot', return_value=binding), \
         patch.object(task_advance, '_find_published_pr', return_value=None), \
         patch.object(task_advance, '_review_outcomes', return_value=[]), \
         patch.object(task_advance.task_submission_cli,
                      '_continuation_repair_members', return_value=[]):
        yield


def run_advance(store, task_id, outside):
    return task_advance.advance(task_id=task_id, store=store,
                                publish_git_runner=outside,
                                publish_gh_runner=outside)


class ParallelContinuationCheckTests(unittest.TestCase):
    def test_parallel_checks_of_unrelated_tasks_all_pass_together(self):
        advanced = [tid(number) for number in range(1, PARALLEL + 1)]
        store = _ManyStore(advanced)
        real_lock = lineage_counts.continues_read_lock
        # Every check waits inside the continues lock until all of them are
        # inside it: they pass only if no check waits on another.
        together = threading.Barrier(PARALLEL)
        entered = threading.local()

        @contextlib.contextmanager
        def all_inside(lock_store):
            with real_lock(lock_store):
                if not getattr(entered, 'done', False):
                    entered.done = True
                    together.wait(timeout=60)
                yield

        pushed, results = [], {}
        pushed_lock = threading.Lock()

        def outside(root, args, *_rest, **_kwargs):
            with pushed_lock:
                pushed.append(threading.current_thread().name)
            return Mock(returncode=0, stdout='', stderr='')

        def worker(task_id):
            results[task_id] = run_advance(store, task_id, outside)

        threads = [threading.Thread(target=worker, args=(task_id,), name=task_id,
                                    daemon=True) for task_id in advanced]
        with advance_patches(), \
             patch.object(lineage_counts, 'continues_read_lock', all_inside):
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(timeout=120)
        self.assertFalse(any(thread.is_alive() for thread in threads))
        self.assertFalse(together.broken)
        self.assertEqual(sorted(pushed), sorted(advanced))
        for task_id in advanced:
            codes = results[task_id].get('codes', [])
            self.assertNotIn(CODE, codes)
            self.assertNotIn(UNCHECKED, codes)


class ContinuationDuringCheckTests(unittest.TestCase):
    def test_a_continuation_cannot_land_during_a_check_and_refuses_the_next(self):
        task_id, successor = tid(1), tid(2)
        store = _ManyStore([task_id])
        real_lock = lineage_counts.continues_read_lock
        writer_outcomes = []

        def record_pm_during_check():
            # record-pm holds the continues lock exclusive across its check and
            # create; while the check holds the lock shared it cannot be taken.
            try:
                with lineage_counts.continues_lock(store):
                    store.add({'task_id': successor, 'continues': task_id})
                writer_outcomes.append('recorded')
            except Exception:
                writer_outcomes.append('busy')

        @contextlib.contextmanager
        def write_attempt_inside(lock_store):
            with real_lock(lock_store):
                if not writer_outcomes:
                    writer = threading.Thread(target=record_pm_during_check,
                                              daemon=True)
                    writer.start()
                    writer.join(timeout=30)
                yield

        outside = Mock(return_value=Mock(returncode=0, stdout='', stderr=''))
        with advance_patches(), \
             patch.object(task_store_module, 'LINEAGE_LOCK_TIMEOUT_SECONDS', 0.05), \
             patch.object(lineage_counts, 'continues_read_lock', write_attempt_inside):
            first = run_advance(store, task_id, outside)
        # The write could not land during the check, so the check answered from
        # the store it read and the action ran.
        self.assertEqual(writer_outcomes, ['busy'])
        self.assertNotIn(successor, store.records)
        self.assertNotIn(CODE, first.get('codes', []))
        outside.assert_called()
        # Recorded after the check, the continuation refuses the next advance.
        with lineage_counts.continues_lock(store):
            store.add({'task_id': successor, 'continues': task_id})
        later_outside = Mock()
        with advance_patches():
            second = run_advance(store, task_id, later_outside)
        self.assertEqual((second['step'], second['codes'], second['result']),
                         ('REFUSED', [CODE], {'continued_task_id': successor}))
        later_outside.assert_not_called()


if __name__ == '__main__':
    unittest.main()
