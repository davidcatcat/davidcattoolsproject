"""#3898: a superseded split child ends even when it was left OPEN."""

import unittest

from llmtool import repair_policy


def _child(name, state, replaces=None):
    task = {'id': name, 'kind': 'child', 'state': state}
    if replaces is not None:
        task['replaces'] = replaces
    return task


class RootOutcomeReplacedTests(unittest.TestCase):
    def test_a_split_closes_when_a_closed_task_took_over_the_open_child(self):
        # The newer child closed and its replaces names the child left OPEN.
        self.assertEqual(repair_policy.root_outcome(
            [_child('a', 'CLOSED'), _child('b', 'OPEN'),
             _child('c', 'CLOSED', replaces=['b'])]), 'CLOSED')

    def test_a_split_stays_open_while_no_task_took_over_the_open_child(self):
        self.assertEqual(repair_policy.root_outcome(
            [_child('a', 'CLOSED'), _child('b', 'OPEN')]), 'OPEN')

    def test_a_split_stays_open_while_only_a_non_closed_task_took_over_the_open_child(self):
        # Every task is terminal, but the takeover is DROPPED, not CLOSED.
        self.assertEqual(repair_policy.root_outcome(
            [_child('a', 'CLOSED'), _child('b', 'OPEN'),
             _child('c', 'DROPPED', replaces=['b'])]), 'OPEN')

    def test_a_dropped_or_stopped_child_not_taken_over_still_fails_the_split(self):
        for state in ('DROPPED', 'STOPPED'):
            with self.subTest(state=state):
                self.assertEqual(repair_policy.root_outcome(
                    [_child('a', 'CLOSED'), _child('b', state)]), 'FAILED')


if __name__ == '__main__':
    unittest.main()
