"""#4006: task drive stops on a recorded failed review before its repair."""

import unittest

from llmtool import task_drive

_TREE = 'd' * 64
_HEAD = 'a' * 40


class _Store:
    def __init__(self, record):
        self._record = record

    def get(self, _task_id):
        return self._record

    def update(self, _task_id, **fields):
        self._record = dict(self._record, **fields)
        return self._record


def _security_record():
    return {
        'task_id': 'task-1',
        'published_pr': {'pr': 7, 'head_sha': _HEAD},
        'review_dispatch_claim': [{
            'state': 'COMPLETED', 'review_kind': 'security', 'version': 91,
            'pr': 7, 'head_sha': _HEAD,
            'review_result': {'verdict': 'FAIL'}}],
        'review_repair_claims': [],
        'completion_events': [],
    }


class ReviewStopDriveTests(unittest.TestCase):
    def drive(self, results, calls, **kwargs):
        def advance(**call_kwargs):
            calls.append(call_kwargs)
            if not results:
                self.fail('drive called advance again after a failed review')
            return results.pop(0)

        return task_drive.drive(task_id='task-1', advance_call=advance,
                                code_tree_read=lambda: _TREE, **kwargs)

    def assert_review_stop(self, result, word, step='RECORD_REVIEW_RESULT',
                           steps=1):
        self.assertEqual(result['step'], step)
        self.assertIn(task_drive.REVIEW_FAILED_STOPPED, result['codes'])
        self.assertEqual(result['steps'], steps)
        self.assertEqual(result['next'], task_drive.REVIEW_FAILED_NEXT)
        self.assertEqual(result['result']['reason'], task_drive.REVIEW_FAILED_STOPPED)
        self.assertEqual(result['result']['next_step'], task_drive.REVIEW_FAILED_NEXT)
        self.assertEqual(result['result']['next_action'], task_drive.REVIEW_FAILED_NEXT)
        self.assertIn(word, result['result']['message'])
        self.assertIn('failed', result['result']['message'])
        self.assertIn('repair', result['result']['message'])

    def test_formal_failed_review_stops_before_dispatching_repair(self):
        calls = []
        failed = {'task_id': 'task-1', 'step': 'RECORD_REVIEW_RESULT',
                  'result': {'state': 'REVIEW_FAIL', 'review_kind': 'formal',
                             'version': 2},
                  'codes': []}
        repair = {'task_id': 'task-1', 'step': 'REPAIR_REVIEW', 'codes': []}

        result = self.drive([failed, repair], calls)

        self.assertEqual(len(calls), 1)
        self.assert_review_stop(result, 'REVIEW_FAIL')

    def test_security_failed_review_stops_before_calling_advance(self):
        calls = []

        def advance(**_kwargs):
            calls.append(_kwargs)
            self.fail('drive called advance before the recorded security review '
                      'could be judged')

        result = task_drive.drive(
            task_id='task-1', advance_call=advance,
            store=_Store(_security_record()),
            code_tree_read=lambda: _TREE)

        self.assertEqual(calls, [])
        self.assert_review_stop(result, 'REVIEW_FAIL', steps=0)

    def test_first_security_stop_is_recorded_on_the_task(self):
        store = _Store(_security_record())
        task_drive.drive(
            task_id='task-1',
            advance_call=lambda **_kwargs: self.fail(
                'the first drive advanced past the recorded security review'),
            store=store,
            code_tree_read=lambda: _TREE)

        stops = store.get('task-1')[task_drive.REVIEW_FAILED_STOPS_FIELD]
        self.assertEqual(stops, [{'head_sha': _HEAD, 'review_kind': 'security',
                                  'version': 91}])

    def test_starting_drive_again_after_security_stop_dispatches_the_repair(self):
        calls = []
        store = _Store(_security_record())
        first = task_drive.drive(
            task_id='task-1',
            advance_call=lambda **_kwargs: self.fail(
                'the first drive advanced past the recorded security review'),
            store=store,
            code_tree_read=lambda: _TREE)
        self.assert_review_stop(first, 'REVIEW_FAIL', steps=0)

        # The PM starts the drive again. The recorded stop lets it go on to the
        # advance call that records the review and dispatches the repair.
        second = self.drive(
            [{'task_id': 'task-1', 'step': 'REPAIR_REVIEW', 'codes': []},
             {'task_id': 'task-1', 'step': 'CLOSED', 'codes': []}],
            calls, store=store)

        self.assertEqual(second['step'], 'CLOSED')
        self.assertEqual(len(calls), 2)
        self.assertNotIn(task_drive.REVIEW_FAILED_STOPPED, second['codes'])

    def test_starting_drive_again_dispatches_the_repair(self):
        state = {'calls': 0}

        def advance(**_kwargs):
            state['calls'] += 1
            if state['calls'] == 1:
                return {'task_id': 'task-1', 'step': 'RECORD_REVIEW_RESULT',
                        'result': {'state': 'REVIEW_FAIL', 'review_kind': 'formal',
                                   'version': 2}, 'codes': []}
            if state['calls'] == 2:
                return {'task_id': 'task-1', 'step': 'REPAIR_REVIEW', 'codes': []}
            return {'task_id': 'task-1', 'step': 'CLOSED', 'codes': []}

        first = task_drive.drive(task_id='task-1', advance_call=advance,
                                 code_tree_read=lambda: _TREE)
        self.assertEqual(first['step'], 'RECORD_REVIEW_RESULT')
        self.assertEqual(state['calls'], 1)

        second = task_drive.drive(task_id='task-1', advance_call=advance,
                                  code_tree_read=lambda: _TREE)
        self.assertEqual(second['step'], 'CLOSED')
        self.assertEqual(state['calls'], 3)

    def test_passed_review_goes_on_as_before(self):
        calls = []
        results = [
            {'task_id': 'task-1', 'step': 'RECORD_REVIEW_RESULT',
             'result': {'state': 'REVIEW_PASS', 'review_kind': 'formal',
                        'version': 2}, 'codes': []},
            {'task_id': 'task-1', 'step': 'RUN_TASK_COMPLETE', 'codes': []},
            {'task_id': 'task-1', 'step': 'CLOSED', 'codes': []},
        ]

        result = self.drive(results, calls)

        self.assertEqual(result['step'], 'CLOSED')
        self.assertEqual(len(calls), 3)
        self.assertNotIn(task_drive.REVIEW_FAILED_STOPPED, result['codes'])

    def test_repair_after_a_failed_test_goes_on_as_before(self):
        calls = []
        results = [
            {'task_id': 'task-1', 'step': 'RUN_REMOTE_TEST',
             'result': {'result': 'FAIL'}, 'codes': []},
            {'task_id': 'task-1', 'step': 'REPAIR_REVIEW', 'codes': []},
            {'task_id': 'task-1', 'step': 'WAITING_REPAIR',
             'codes': ['WAITING_REPAIR']},
            {'task_id': 'task-1', 'step': 'CLOSED', 'codes': []},
        ]

        def quota_ok():
            return {
                'core': {'remaining': 5000, 'reset': 1700000100},
                'graphql': {'remaining': 5000, 'reset': 1700000200},
            }

        result = self.drive(results, calls, quota_read=quota_ok,
                            sleep=lambda _seconds: None)

        self.assertEqual(result['step'], 'CLOSED')
        self.assertEqual(len(calls), 4)
        self.assertNotIn(task_drive.REVIEW_FAILED_STOPPED, result['codes'])


if __name__ == '__main__':
    unittest.main()
