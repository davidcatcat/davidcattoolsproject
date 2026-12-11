"""#4045: task drive ends on the call that recorded a review FAIL.

A review FAIL is judged finding by finding before a repair is spent on it, so
the drive stops on the advance call that recorded a FAIL (security or formal),
names it, and makes no further call; the PM then starts the repair with
``task repair``.

Every id and head is a placeholder. The security case runs the real advance
against a temporary Task store with GitHub reads, the Reviewer dispatch and the
review repair injected. The formal case injects the advance answers.
"""

import tempfile
import unittest
from pathlib import Path

from llmtool import task_advance, task_drive, task_store
import worker_policy_fixture

try:
    from tests.test_advance_records_security_fix_3842 import (  # noqa: F401
        HEAD, PR, TASK, _AdvanceStore, _github_get, _reviewer_events,
        _seed, _snapshots, setUpModule, tearDownModule)
except ImportError:
    from test_advance_records_security_fix_3842 import (  # noqa: F401
        HEAD, PR, TASK, _AdvanceStore, _github_get, _reviewer_events,
        _seed, _snapshots, setUpModule, tearDownModule)


def _no_pause(_seconds):
    raise AssertionError('the drive must not poll after a recorded FAIL')


def _no_quota_read():
    raise AssertionError('the drive must not read quota after a recorded FAIL')


def _drive(advance_call, **adapters):
    return task_drive.drive(
        task_id=TASK, max_steps=5, poll_seconds=0, advance_call=advance_call,
        quota_read=_no_quota_read, sleep=_no_pause,
        code_tree_read=lambda: 'tree-placeholder', **adapters)


class DriveStopsOnRecordedReviewFailTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.policy_path = worker_policy_fixture.install(self)
        self.real = task_store.TaskStore(Path(self.temp.name).resolve() / 'tasks')
        self.store = _AdvanceStore(self.real)

    def test_drive_ends_on_the_call_that_recorded_a_security_fail(self):
        _seed(self.real)
        calls, repairs, dispatched = [], [], []

        def advance(**kwargs):
            calls.append(kwargs)
            return task_advance.advance(**kwargs)

        with _snapshots():
            result = _drive(
                advance, store=self.store, pr_number=PR, github_get=_github_get,
                dispatch_review_call=lambda **kw: dispatched.append(kw),
                repair_review_call=lambda **kw: repairs.append(kw))
        self.assertEqual(len(calls), 1)
        self.assertEqual(result['step'], 'RECORD_REVIEW_RESULT', result)
        self.assertEqual(result['steps'], 1)
        self.assertEqual(result['codes'], [])
        self.assertEqual(result['next'], task_drive.REVIEW_FAIL_RECORDED_NEXT)
        events = _reviewer_events(self.real)
        self.assertEqual(len(events), 1)
        named = result['review_fail']
        self.assertEqual(named['kind'], 'security')
        self.assertEqual(named['state'], 'REVIEW_FAIL')
        self.assertEqual(named['event_id'], events[0]['event_id'])
        self.assertEqual(named['version'], 91)
        self.assertEqual(repairs, [])
        self.assertEqual(dispatched, [])

    def test_drive_ends_on_the_call_that_recorded_a_formal_fail(self):
        recorded = {'state': 'REVIEW_FAIL', 'event_id': 'e' * 32, 'created': True,
                    'comment_id': 7, 'head': HEAD, 'version': 1}
        answers = [
            {'task_id': TASK, 'step': 'RECORD_REVIEW_RESULT', 'result': recorded,
             'next': 'RECORD_REVIEW_RESULT', 'codes': []},
            # On main the drive went on to this call, which started the repair.
            {'task_id': TASK, 'step': 'REPAIR_REVIEW',
             'result': {'attempt': 1, 'repair_task_id': 'repair-placeholder'},
             'next': 'REPAIR_REVIEW', 'codes': []},
        ]
        calls = []

        def advance(**kwargs):
            calls.append(kwargs)
            return answers[len(calls) - 1]

        result = _drive(advance, pr_number=PR)
        self.assertEqual(len(calls), 1)
        self.assertEqual(result['step'], 'RECORD_REVIEW_RESULT', result)
        self.assertEqual(result['steps'], 1)
        self.assertEqual(result['result'], recorded)
        self.assertEqual(result['next'], task_drive.REVIEW_FAIL_RECORDED_NEXT)
        self.assertEqual(result['review_fail'],
                         {'kind': 'formal', 'state': 'REVIEW_FAIL', 'event_id': 'e' * 32,
                          'created': True, 'head': HEAD, 'version': 1})


if __name__ == '__main__':
    unittest.main()
