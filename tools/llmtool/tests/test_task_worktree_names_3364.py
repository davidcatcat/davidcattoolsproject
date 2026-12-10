"""Issue 3364: worktree names stored in a finished Task's record.

The module under test is pure: ``worktree_names(record)`` reads the stored
record and names the worktrees the Task left behind, each with its kind. A
missing part names no worktree; a malformed part names none of its
worktrees and flags the answer incomplete, while the certain names are
still given. The tests use only plain record shapes and worktree names;
they contain no password-, API-key-, token- or other credential-shaped
strings and need no mocking.
"""

import sys
import unittest
from pathlib import Path

_LLMTOOL_ROOT = Path(__file__).resolve().parent.parent
if str(_LLMTOOL_ROOT) not in sys.path:
    sys.path.insert(0, str(_LLMTOOL_ROOT))

from llmtool import task_worktree_names as twn
from llmtool.task_worktree_names import (WorktreeName, WorktreeNaming,
                                         worktree_names)


class FullRecordTests(unittest.TestCase):
    def test_record_with_all_three_kinds_names_every_worktree_once(self):
        record = {
            'completion': {'executor_task_id': 'worktrees-dev-1'},
            'review_dispatch_claim': [
                {'reviewer_task': 'worktrees-review-2',
                 'review_kind': 'security'},
                {'reviewer_task': 'worktrees-review-3',
                 'review_kind': 'formal'},
            ],
            'high_debug': [
                {'d6': 'worktrees-d6-4'},
                {'d6': 'worktrees-d6-5'},
            ],
        }
        naming = worktree_names(record)
        self.assertIsInstance(naming, WorktreeNaming)
        self.assertEqual(
            naming.entries,
            (WorktreeName(twn.DEVELOPER, 'worktrees-dev-1'),
             WorktreeName(twn.REVIEWER, 'worktrees-review-2'),
             WorktreeName(twn.REVIEWER, 'worktrees-review-3'),
             WorktreeName(twn.AI_DEBUG, 'worktrees-d6-4'),
             WorktreeName(twn.AI_DEBUG, 'worktrees-d6-5')))
        self.assertFalse(naming.naming_incomplete)
        # Every worktree is named once, with its kind.
        self.assertEqual(len(naming.entries), 5)
        self.assertEqual(len({entry.name for entry in naming.entries}), 5)
        for entry in naming.entries:
            self.assertIn(entry.kind, twn.KINDS)
        self.assertEqual(naming.names(twn.DEVELOPER), ('worktrees-dev-1',))
        self.assertEqual(naming.names(twn.REVIEWER),
                         ('worktrees-review-2', 'worktrees-review-3'))
        self.assertEqual(naming.names(twn.AI_DEBUG),
                         ('worktrees-d6-4', 'worktrees-d6-5'))
        self.assertEqual(naming.names(),
                         ('worktrees-dev-1', 'worktrees-review-2',
                          'worktrees-review-3', 'worktrees-d6-4',
                          'worktrees-d6-5'))

    def test_each_part_is_named_from_its_own_field(self):
        record = {
            'completion': {'executor_task_id': 'worktrees-dev-1'},
            'review_dispatch_claim': [{'reviewer_task': 'worktrees-review-2'}],
            'high_debug': [{'d6': 'worktrees-d6-4'}],
        }
        self.assertEqual(
            worktree_names(record).entries,
            (WorktreeName('developer', 'worktrees-dev-1'),
             WorktreeName('reviewer', 'worktrees-review-2'),
             WorktreeName('ai_debug', 'worktrees-d6-4')))


class MissingPartTests(unittest.TestCase):
    def test_record_without_any_parts_names_no_worktree(self):
        naming = worktree_names({})
        self.assertEqual(naming.entries, ())
        self.assertFalse(naming.naming_incomplete)
        self.assertEqual(naming.names(), ())

    def test_record_without_one_part_still_names_the_others(self):
        record = {
            'completion': {'executor_task_id': 'worktrees-dev-1'},
            'high_debug': [{'d6': 'worktrees-d6-4'}],
        }
        naming = worktree_names(record)
        self.assertEqual(naming.entries,
                         (WorktreeName(twn.DEVELOPER, 'worktrees-dev-1'),
                          WorktreeName(twn.AI_DEBUG, 'worktrees-d6-4')))
        self.assertFalse(naming.naming_incomplete)

    def test_empty_lists_name_no_worktree(self):
        record = {'review_dispatch_claim': [], 'high_debug': []}
        naming = worktree_names(record)
        self.assertEqual(naming.entries, ())
        self.assertFalse(naming.naming_incomplete)


class MalformedPartTests(unittest.TestCase):
    def assertIncomplete(self, record, certain):
        naming = worktree_names(record)
        self.assertTrue(naming.naming_incomplete)
        self.assertEqual(naming.entries, tuple(
            WorktreeName(kind, name) for kind, name in certain))
        return naming

    def test_malformed_completion_part_is_not_guessed(self):
        for bad in (None, 42, 'worktrees-dev-1', ['executor_task_id'],
                    {'executor_task_id': ''}, {'executor_task_id': None},
                    {'executor_task_id': 42},
                    {'executor_task_id': 'has whitespace'}, {}):
            naming = self.assertIncomplete(
                {'completion': bad}, ())
            self.assertEqual(naming.names(), ())

    def test_malformed_completion_part_keeps_the_certain_others(self):
        record = {
            'completion': {'executor_task_id': ''},
            'review_dispatch_claim': [{'reviewer_task': 'worktrees-review-2'}],
            'high_debug': [{'d6': 'worktrees-d6-4'}],
        }
        self.assertIncomplete(
            record,
            ((twn.REVIEWER, 'worktrees-review-2'),
             (twn.AI_DEBUG, 'worktrees-d6-4')))

    def test_malformed_claim_part_gives_no_guess_but_keeps_the_certain(self):
        # The part itself is not a list: no reviewer worktree is guessed,
        # the names that are certain are still given.
        record = {
            'completion': {'executor_task_id': 'worktrees-dev-1'},
            'review_dispatch_claim': 'worktrees-review-2',
            'high_debug': [{'d6': 'worktrees-d6-4'}],
        }
        self.assertIncomplete(
            record,
            ((twn.DEVELOPER, 'worktrees-dev-1'),
             (twn.AI_DEBUG, 'worktrees-d6-4')))

    def test_malformed_claim_entry_does_not_guess_its_worktree(self):
        for bad in (None, 42, 'worktrees-review-2', {'other': 'x'},
                    {'reviewer_task': ''}, {'reviewer_task': None},
                    {'reviewer_task': 42}):
            record = {
                'review_dispatch_claim': [{'reviewer_task': 'worktrees-review-2'},
                                          bad],
            }
            self.assertIncomplete(
                record, ((twn.REVIEWER, 'worktrees-review-2'),))

    def test_malformed_debug_part_gives_no_guess_but_keeps_the_certain(self):
        for bad in (None, 'high debug', 'worktrees-d6-4'):
            record = {
                'completion': {'executor_task_id': 'worktrees-dev-1'},
                'high_debug': bad,
            }
            self.assertIncomplete(
                record, ((twn.DEVELOPER, 'worktrees-dev-1'),))

    def test_malformed_debug_entry_does_not_guess_its_worktree(self):
        for bad in ({}, {'d6': ' '}, {'d6': 42}, 'worktrees-d6-5'):
            record = {
                'high_debug': [{'d6': 'worktrees-d6-4'}, bad],
            }
            self.assertIncomplete(
                record, ((twn.AI_DEBUG, 'worktrees-d6-4'),))

    def test_malformed_part_with_no_well_formed_entries_names_nothing(self):
        record = {'completion': {'executor_task_id': ''},
                  'review_dispatch_claim': [{}],
                  'high_debug': {'d6': 'worktrees-d6-4'}}
        self.assertIncomplete(record, ())


class RecordShapeTests(unittest.TestCase):
    def test_record_must_be_an_object(self):
        for bad in (None, 'record', ['executor_task_id'], 42):
            naming = worktree_names(bad)
            self.assertEqual(naming.entries, ())
            self.assertFalse(naming.naming_incomplete)

    def test_names_unknown_kind_is_empty(self):
        naming = worktree_names(
            {'completion': {'executor_task_id': 'worktrees-dev-1'}})
        self.assertEqual(naming.names('no-such-kind'), ())

    def test_duplicate_names_are_each_named(self):
        record = {
            'review_dispatch_claim': [
                {'reviewer_task': 'worktrees-review-2'},
                {'reviewer_task': 'worktrees-review-2'},
            ],
        }
        naming = worktree_names(record)
        self.assertEqual(naming.names(twn.REVIEWER),
                         ('worktrees-review-2', 'worktrees-review-2'))
        self.assertFalse(naming.naming_incomplete)


if __name__ == '__main__':
    unittest.main()
