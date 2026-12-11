"""Issue #3364: the fixed reason reported for a kept worktree.

The tests are hermetic: plain fact mappings go to the pure reason function and
the pure decision, so no D6, Git worktree, process or network is used.  No
password-, API-key-, token- or other credential-shaped string is used.
"""

import itertools
from pathlib import Path
import sys
import unittest

_LLMTOOL_ROOT = Path(__file__).resolve().parent.parent
if str(_LLMTOOL_ROOT) not in sys.path:
    sys.path.insert(0, str(_LLMTOOL_ROOT))

from llmtool import task_end_worktrees as tew
from llmtool.worktree_end_decision import (
    DELETE, FACTS, KEEP, SAVE_THEN_DELETE, decide)


WORKTREE_NAME = 'wt-dev'
WORKTREE_ROOT = '/tasks/wt-dev'


def _facts(**overrides):
    values = {'all_tasks_ended': True, 'process_in_use': False,
              'keep_as_evidence': False, 'unique_commits': False,
              'unsaved_changes': False}
    values.update(overrides)
    return values


def _main_decision(values):
    """The keep-or-remove decision exactly as it was on main."""
    if (not values['all_tasks_ended'] or values['process_in_use'] or
            values['keep_as_evidence'] or values['unique_commits']):
        return KEEP
    return SAVE_THEN_DELETE if values['unsaved_changes'] else DELETE


class UnsavedChangesReasonTests(unittest.TestCase):
    def test_unsaved_changes_have_their_own_reason(self):
        reason = tew._keep_reason(_facts(unsaved_changes=True))
        self.assertEqual(reason, tew.REASON_UNSAVED_CHANGES)
        self.assertNotEqual(reason, tew.REASON_FACT_UNKNOWN)


class UnknownFactReasonTests(unittest.TestCase):
    def test_each_unknown_fact_is_reported_by_its_fixed_name(self):
        for fact in FACTS:
            with self.subTest(fact=fact):
                reason = tew._keep_reason(_facts(**{fact: None}))
                self.assertEqual(
                    reason, tew.REASON_FACT_UNKNOWN + ':' + fact)


class DecisionUnchangedTests(unittest.TestCase):
    def test_every_combination_of_facts_decides_as_on_main(self):
        for bits in itertools.product((False, True), repeat=len(FACTS)):
            values = dict(zip(FACTS, bits))
            with self.subTest(facts=values):
                self.assertEqual(decide(values), _main_decision(values))


class ReasonContentTests(unittest.TestCase):
    def test_no_worktree_detail_appears_in_a_reason(self):
        reasons = {tew._keep_reason(_facts(unsaved_changes=True))}
        for fact in FACTS:
            reasons.add(tew._keep_reason(_facts(**{fact: None})))
        for reason in reasons:
            for detail in (WORKTREE_NAME, WORKTREE_ROOT,
                           WORKTREE_NAME + '.patch'):
                self.assertNotIn(detail, reason)
            self.assertNotIn('/', reason)
            self.assertNotIn('\\', reason)
            self.assertNotIn(' ', reason)


if __name__ == '__main__':
    unittest.main()
