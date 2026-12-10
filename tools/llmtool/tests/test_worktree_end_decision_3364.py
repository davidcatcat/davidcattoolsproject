"""Issue #3364: the pure end-of-Task worktree decision (delete, save
first then delete, keep) pinned from plain facts about one worktree.

Every input to ``decide`` is a plain boolean mapping built inside these
tests; no worktree, git, process or file state is touched. The pins are
exactly the contract: delete when every Task has ended and nothing is
against the worktree, save-then-delete when unsaved changes are the
only thing against it, keep while a Task or a process still uses it,
when it is evidence, when its commits exist nowhere else, and on any
missing, unknown or malformed fact.
"""

import unittest

from llmtool import worktree_end_decision
from llmtool.worktree_end_decision import (DELETE, FACTS, KEEP,
                                           SAVE_THEN_DELETE, decide)


def _facts(**overrides):
    """Facts for a worktree with nothing against it once Tasks end."""
    facts = {
        'all_tasks_ended': True,
        'process_in_use': False,
        'keep_as_evidence': False,
        'unique_commits': False,
        'unsaved_changes': False,
    }
    facts.update(overrides)
    return facts


class DeleteDecisionTest(unittest.TestCase):
    def test_ended_and_clear_worktree_is_deleted(self):
        self.assertEqual(decide(_facts()), DELETE)

    def test_unsaved_changes_alone_are_saved_first_then_deleted(self):
        self.assertEqual(decide(_facts(unsaved_changes=True)),
                         SAVE_THEN_DELETE)


class KeepDecisionTest(unittest.TestCase):
    def test_worktree_is_kept_while_a_task_still_uses_it(self):
        self.assertEqual(decide(_facts(all_tasks_ended=False)), KEEP)

    def test_worktree_is_kept_while_a_process_is_using_it(self):
        self.assertEqual(decide(_facts(process_in_use=True)), KEEP)

    def test_worktree_is_kept_as_evidence(self):
        self.assertEqual(decide(_facts(keep_as_evidence=True)), KEEP)

    def test_worktree_is_kept_when_its_commits_exist_nowhere_else(self):
        self.assertEqual(decide(_facts(unique_commits=True)), KEEP)

    def test_evidence_is_kept_even_with_unsaved_changes(self):
        self.assertEqual(decide(_facts(keep_as_evidence=True,
                                       unsaved_changes=True)), KEEP)


class MalformedFactsKeepTest(unittest.TestCase):
    def test_every_missing_fact_is_kept(self):
        for key in FACTS:
            facts = _facts()
            del facts[key]
            self.assertEqual(decide(facts), KEEP, key)

    def test_every_unknown_fact_value_is_kept(self):
        for key in FACTS:
            self.assertEqual(decide(_facts(**{key: None})), KEEP, key)

    def test_every_malformed_fact_value_is_kept(self):
        for key in FACTS:
            for bad in ('yes', 1, 0, [True], {}):
                self.assertEqual(decide(_facts(**{key: bad})), KEEP,
                                 (key, bad))

    def test_unknown_extra_fact_is_kept(self):
        self.assertEqual(decide(_facts(some_other_fact=True)), KEEP)

    def test_non_mapping_facts_are_kept(self):
        for bad in (None, 7, 'all_tasks_ended', [True] * 5, (False,) * 5):
            self.assertEqual(decide(bad), KEEP, bad)


class ContractSurfaceTest(unittest.TestCase):
    def test_the_three_decision_values(self):
        self.assertEqual(worktree_end_decision.DECISIONS,
                         frozenset((KEEP, DELETE, SAVE_THEN_DELETE)))

    def test_the_five_facts(self):
        self.assertEqual(tuple(FACTS),
                         ('all_tasks_ended', 'process_in_use',
                          'keep_as_evidence', 'unique_commits',
                          'unsaved_changes'))


if __name__ == '__main__':
    unittest.main()
