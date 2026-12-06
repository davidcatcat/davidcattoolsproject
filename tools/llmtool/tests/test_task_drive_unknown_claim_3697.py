"""#3697 part A: task drive stops on an UNKNOWN repair claim instead of polling."""

import unittest

from llmtool import task_drive

_TREE = 'd' * 64
# Synthetic 32-hex repair Task id; no real Task or credential is named.
_REPAIR_TASK = '789ba36f' * 4


class UnknownRepairClaimDriveTests(unittest.TestCase):
    def quota_ok(self):
        return {
            'core': {'remaining': 5000, 'reset': 1700000100},
            'graphql': {'remaining': 5000, 'reset': 1700000200},
        }

    def drive(self, results, calls, pauses, **kwargs):
        def advance(**call_kwargs):
            calls.append(call_kwargs)
            if not results:
                self.fail('drive polled a step it should have stopped on')
            return results.pop(0)

        return task_drive.drive(task_id='t', advance_call=advance,
                                code_tree_read=lambda: _TREE,
                                quota_read=self.quota_ok, sleep=pauses.append,
                                **kwargs)

    def assert_names_recovery(self, result, repair_task_id):
        command = result['next']
        self.assertIn('task repair', command)
        self.assertIn('--recover-claim', command)
        self.assertIn(repair_task_id, command)
        self.assertEqual(result['result']['next_command'], command)
        self.assertEqual(result['result']['next_action'], command)

    def test_unknown_ec2_repair_claim_stops_with_code_and_recovery(self):
        calls, pauses = [], []
        result = self.drive([
            {'task_id': 't', 'step': 'WAITING_REPAIR',
             'codes': ['DELEGATE_HOLD_REFUSED'],
             'result': {'claim': {'state': 'UNKNOWN',
                                  'repair_task_id': _REPAIR_TASK,
                                  'next_action': 'task delegate'}}},
        ], calls, pauses, max_steps=30, poll_seconds=1)

        self.assertEqual(len(calls), 1)
        self.assertEqual(pauses, [])
        self.assertEqual(result['step'], 'WAITING_REPAIR')
        self.assertIn(task_drive.REPAIR_CLAIM_UNKNOWN, result['codes'])
        self.assertIn('DELEGATE_HOLD_REFUSED', result['codes'])
        self.assert_names_recovery(result, _REPAIR_TASK)

    def test_unknown_repair_claim_at_top_level_also_stops(self):
        calls, pauses = [], []
        result = self.drive([
            {'task_id': 't', 'step': 'WAITING_REPAIR', 'codes': [],
             'claim': {'state': 'UNKNOWN', 'task_id': _REPAIR_TASK}},
        ], calls, pauses, max_steps=30, poll_seconds=1)

        self.assertEqual(len(calls), 1)
        self.assertEqual(pauses, [])
        self.assertIn(task_drive.REPAIR_CLAIM_UNKNOWN, result['codes'])
        self.assert_names_recovery(result, _REPAIR_TASK)

    def test_claimed_repair_claim_is_still_polled_as_before(self):
        calls, pauses = [], []
        result = self.drive([
            {'task_id': 't', 'step': 'WAITING_REPAIR', 'codes': [],
             'result': {'claim': {'state': 'CLAIMED',
                                  'repair_task_id': _REPAIR_TASK}}},
            {'task_id': 't', 'step': 'CLOSED', 'codes': []},
        ], calls, pauses, max_steps=8, poll_seconds=2)

        self.assertEqual(len(calls), 2)
        self.assertEqual(pauses, [2])
        self.assertEqual(result['step'], 'CLOSED')
        self.assertNotIn(task_drive.REPAIR_CLAIM_UNKNOWN, result['codes'])


if __name__ == '__main__':
    unittest.main()
