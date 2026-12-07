"""Tests for tools/treeguard/treeguard/ignored_guard.py (#2787 B1).

``evaluate`` is a pure function: these tests exercise it only with plain
data (lists of path strings and operation names). They read no files,
touch no environment, start no processes and use no network. The only
importable location of the module is derived from this file, never from
the cwd or HOME.
"""

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from treeguard import ignored_guard
from treeguard.ignored_guard import (
    BackupReport,
    Decision,
    REASON_BACKUP_ALLOWED,
    REASON_BACKUP_ALLOWED_EXCLUDED,
    REASON_DISCARD_ALLOWED,
    REASON_DISCARD_REJECTED,
    REASON_INVALID_INPUT,
    REASON_RETIRE_ALLOWED,
    REASON_RETIRE_REJECTED,
    VALID_OPERATIONS,
    evaluate,
)

EMPTY = []
TWO = ['scratch/a.log', 'scratch/b.tmp']


def answer_text(answer):
    """Return one string holding every field of the answer, paths included."""
    report = answer['report']
    decision = answer['decision']
    parts = [answer, report, decision]
    if report is not None:
        parts.append(report.ignored_file_count)
        parts.append(report.excluded_from_backup)
    if decision is not None:
        parts.append(decision.allowed)
        parts.append(decision.reason)
    return '\n'.join(str(part) for part in parts)


class NoIgnoredFilesTest(unittest.TestCase):
    """With no ignored files every operation is allowed, count is zero."""

    def test_backup_only_is_allowed(self):
        answer = evaluate(EMPTY, 'backup only')
        self.assertIsInstance(answer['report'], BackupReport)
        self.assertEqual(answer['report'].ignored_file_count, 0)
        self.assertFalse(answer['report'].excluded_from_backup)
        self.assertTrue(answer['decision'].allowed)
        self.assertEqual(answer['decision'].reason, REASON_BACKUP_ALLOWED)

    def test_retire_is_allowed(self):
        answer = evaluate(EMPTY, 'retire')
        self.assertEqual(answer['report'].ignored_file_count, 0)
        self.assertFalse(answer['report'].excluded_from_backup)
        self.assertTrue(answer['decision'].allowed)
        self.assertEqual(answer['decision'].reason, REASON_RETIRE_ALLOWED)

    def test_discard_is_allowed(self):
        answer = evaluate(EMPTY, 'discard')
        self.assertEqual(answer['report'].ignored_file_count, 0)
        self.assertFalse(answer['report'].excluded_from_backup)
        self.assertTrue(answer['decision'].allowed)
        self.assertEqual(answer['decision'].reason, REASON_DISCARD_ALLOWED)

    def test_each_documented_operation_is_allowed(self):
        for operation in VALID_OPERATIONS:
            with self.subTest(operation=operation):
                answer = evaluate(EMPTY, operation)
                self.assertTrue(answer['decision'].allowed, operation)
                self.assertEqual(answer['report'].ignored_file_count, 0)


class IgnoredFilesPresentTest(unittest.TestCase):
    """With ignored files the report counts and excludes them."""

    def test_backup_only_is_allowed_and_states_the_exclusion(self):
        answer = evaluate(TWO, 'backup only')
        self.assertEqual(answer['report'].ignored_file_count, 2)
        self.assertTrue(answer['report'].excluded_from_backup)
        self.assertTrue(answer['decision'].allowed)
        self.assertEqual(answer['decision'].reason,
                         REASON_BACKUP_ALLOWED_EXCLUDED)

    def test_retire_is_refused_with_its_own_reason(self):
        answer = evaluate(TWO, 'retire')
        self.assertEqual(answer['report'].ignored_file_count, 2)
        self.assertTrue(answer['report'].excluded_from_backup)
        self.assertFalse(answer['decision'].allowed)
        self.assertEqual(answer['decision'].reason, REASON_RETIRE_REJECTED)

    def test_discard_is_refused_with_its_own_reason(self):
        answer = evaluate(TWO, 'discard')
        self.assertEqual(answer['report'].ignored_file_count, 2)
        self.assertTrue(answer['report'].excluded_from_backup)
        self.assertFalse(answer['decision'].allowed)
        self.assertEqual(answer['decision'].reason, REASON_DISCARD_REJECTED)

    def test_backup_exclusion_matches_the_count(self):
        for count in (0, 1, 3):
            with self.subTest(count=count):
                files = ['f%d.dat' % i for i in range(count)]
                answer = evaluate(files, 'backup only')
                self.assertEqual(answer['report'].ignored_file_count, count)
                self.assertEqual(answer['report'].excluded_from_backup,
                                 count > 0)
                self.assertTrue(answer['decision'].allowed)

    def test_single_file_changes_nothing(self):
        answer = evaluate(['scratch/one.bin'], 'retire')
        self.assertEqual(answer['report'].ignored_file_count, 1)
        self.assertFalse(answer['decision'].allowed)
        self.assertEqual(answer['decision'].reason, REASON_RETIRE_REJECTED)


class InvalidInputTest(unittest.TestCase):
    """Invalid facts give one fixed reason and never raise."""

    def test_unknown_operation_name_is_invalid(self):
        for operation in ('', 'Backup Only', 'BACKUP ONLY', 'back up',
                          'remove', 'retire now', None, 7, ('retire',)):
            with self.subTest(operation=operation):
                answer = evaluate(EMPTY, operation)
                self._assert_invalid(answer)

    def test_non_list_input_is_invalid(self):
        for files in (None, 'scratch/a.log', 3, {'a': 1}, ('scratch/a.log',)):
            with self.subTest(files=files):
                answer = evaluate(files, 'retire')
                self._assert_invalid(answer)

    def test_non_string_entry_is_invalid(self):
        for entry in (None, 3, 4.5, b'scratch/a.log', ['scratch/a.log']):
            with self.subTest(entry=entry):
                answer = evaluate(['scratch/a.log', entry], 'discard')
                self._assert_invalid(answer)

    def test_absolute_path_is_invalid(self):
        for path in ('/abs/a.log', '\\abs\\a.log', 'C:\\abs\\a.log',
                     'D:/abs/a.log'):
            with self.subTest(path=path):
                answer = evaluate([path], 'retire')
                self._assert_invalid(answer)

    def test_parent_step_path_is_invalid(self):
        bs = chr(92)  # the backslash character (never written as an escape)
        for path in ('../up.log', 'a/../up.log', 'a/..' + bs + 'up.log',
                     '..', bs):
            with self.subTest(path=path):
                answer = evaluate([path], 'discard')
                self._assert_invalid(answer)

    def test_dots_that_are_not_parent_steps_are_valid(self):
        for path in ('.../a.log', '..a.log', 'a.log..', 'a/.../b.log'):
            with self.subTest(path=path):
                answer = evaluate([path], 'retire')
                self.assertIsInstance(answer['report'], BackupReport)
                self.assertEqual(answer['report'].ignored_file_count, 1)
                self.assertFalse(answer['decision'].allowed)

    def test_empty_entry_is_invalid(self):
        answer = evaluate([''], 'backup only')
        self._assert_invalid(answer)

    def _assert_invalid(self, answer):
        self.assertIsInstance(answer, dict)
        self.assertIsNone(answer['report'])
        self.assertIsInstance(answer['decision'], Decision)
        self.assertFalse(answer['decision'].allowed)
        self.assertEqual(answer['decision'].reason, REASON_INVALID_INPUT)


class NoPathLeakTest(unittest.TestCase):
    """No input path ever appears in the report or a reason."""

    def test_no_input_path_appears_in_the_answer(self):
        valid_cases = (
            (['scratch/a.log'], 'backup only'),
            (TWO, 'backup only'),
            (TWO, 'retire'),
            (TWO, 'discard'),
        )
        cases = (
            (['scratch/a.log', 'tmp/..\\x'], 'backup only'),
            (['scratch/a.log', 'tmp/..\\x'], 'retire'),
            (['scratch/a.log', 'tmp/..\\x'], 'discard'),
            ([], 'retire'),
            (['weird name/..\\abs.log', '\xc3\xa9/..\x00.bin'], 'discard'),
        )
        for files, operation in valid_cases + cases:
            with self.subTest(files=files, operation=operation):
                text = answer_text(evaluate(files, operation))
                for path in files:
                    self.assertNotIn(path, text)

    def test_reasons_carry_no_path(self):
        reasons = (REASON_INVALID_INPUT, REASON_BACKUP_ALLOWED,
                   REASON_BACKUP_ALLOWED_EXCLUDED, REASON_RETIRE_ALLOWED,
                   REASON_RETIRE_REJECTED, REASON_DISCARD_ALLOWED,
                   REASON_DISCARD_REJECTED)
        for reason in reasons:
            with self.subTest(reason=reason):
                self.assertIsInstance(reason, str)
                self.assertNotIn('scratch', reason)
                self.assertNotIn('/abs/', reason)

    def test_operation_set_is_documented(self):
        self.assertEqual(set(VALID_OPERATIONS),
                         {'backup only', 'retire', 'discard'})

    def test_module_documentation_covers_contract(self):
        doc = ignored_guard.__doc__
        self.assertIn('backup only', doc)
        self.assertIn('retire', doc)
        self.assertIn('discard', doc)
        self.assertIn('ignored_file_count', doc)
        self.assertIn('excluded_from_backup', doc)
        for reason in (REASON_INVALID_INPUT, REASON_BACKUP_ALLOWED,
                       REASON_BACKUP_ALLOWED_EXCLUDED, REASON_RETIRE_ALLOWED,
                       REASON_RETIRE_REJECTED, REASON_DISCARD_ALLOWED,
                       REASON_DISCARD_REJECTED):
            self.assertIn(reason, doc)


if __name__ == '__main__':
    unittest.main()
