"""#3697 part B: an UNKNOWN repair claim replay names the recovery command.

Synthetic Task, executor, PR and 32-hex repair Task id only; no credential,
real Task or private data is named.
"""

import unittest

from llmtool import review_repair, task_drive

_TREE = 'd' * 64
_TASK = 'a' * 32
_EXECUTOR = 'executor-d6'
_PR = 42
_REPAIR = '1' * 32
_QUOTA = {
    'core': {'remaining': 5000, 'reset': 1700000100},
    'graphql': {'remaining': 5000, 'reset': 1700000200},
}


def _claim(state):
    return {'state': state, 'repair_task_id': _REPAIR,
            'executor_task': _EXECUTOR, 'pr': _PR, 'attempt': 1,
            'family': f'pr-{_PR}'}


def _expected_recovery(task_id=_TASK, repair_task_id=_REPAIR):
    return (f'llmtool task repair {task_id} --executor-task {_EXECUTOR} '
            f'--pr {_PR} --recover-claim {repair_task_id}')


class _Store:
    """Read-only fake: the replay only reads the root Task and repair Task."""

    def __init__(self, record, repair_task):
        self._record = record
        self._repair_task = repair_task

    def get(self, task_id):
        if task_id == _TASK:
            return self._record
        if task_id == _REPAIR:
            return self._repair_task
        raise KeyError(task_id)


def _replay(state, *, developer=None):
    claim = _claim(state)
    store = _Store({'task_id': _TASK, 'review_repair_claims': [claim]},
                   {'task_id': _REPAIR, 'developer': developer})
    return review_repair._replay_claimed_test_repair(
        store=store, task_id=_TASK, existing=claim, developer={},
        packet={'version': 1}, executor_task=_EXECUTOR, profile='agy',
        dispatch_adapter=lambda **request: None, delegate_callable=None,
        packet_version=1)


def _drive_recovery(claim, task_id=_TASK):
    return task_drive.drive(
        task_id=task_id,
        advance_call=lambda **kwargs: {
            'task_id': task_id, 'step': 'WAITING_REPAIR', 'codes': [],
            'result': {'claim': claim}},
        code_tree_read=lambda: _TREE, quota_read=lambda: _QUOTA,
        sleep=lambda _seconds: None, max_steps=1, poll_seconds=1)['next']


class ReplayRecoveryNextActionTests(unittest.TestCase):
    def test_unknown_replay_names_recovery_not_delegate(self):
        result = _replay('UNKNOWN')
        self.assertEqual(result['next_action'], _expected_recovery())
        self.assertNotIn('task delegate', result['next_action'])

    def test_unknown_replay_matches_task_drive_recovery(self):
        claim = _claim('UNKNOWN')
        result = _replay('UNKNOWN')
        self.assertEqual(result['next_action'], _drive_recovery(claim))

    def test_dispatched_replay_keeps_review_dispatch(self):
        result = _replay('DISPATCHED')
        self.assertEqual(result['next_action'], 'review-dispatch --version 2')

    def test_claimed_replay_with_recorded_developer_keeps_delegate(self):
        result = _replay('CLAIMED', developer={'provider_profile': 'agy'})
        self.assertEqual(result['next_action'], f'task delegate {_REPAIR}')


if __name__ == '__main__':
    unittest.main()
