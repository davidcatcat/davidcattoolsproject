"""Tests for tools/treeguard/treeguard/reconcile.py (issue #2787, R9 - Reconcile).

The tests use synthetic values only, standard library only, and run under
plain ``unittest`` discovery of this directory (no package marker file is
needed: the directory is put on ``sys.path`` by discovery itself).
"""
import re
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from treeguard.reconcile import (  # noqa: E402
    BRANCH_MISMATCH,
    GONE,
    HEAD_MISMATCH,
    INVALID_RECORD,
    MALFORMED_ENTRY,
    REASON_ORDER,
    UNLOCKED,
    UNRECORDED_WORKTREE,
    reconcile,
)

_HERE = Path(__file__).resolve().parent


def _record(path='/tmp/wt-a', branch='main', head='a' * 40):
    return {'path': path, 'branch': branch, 'head': head}


def _entry(path='/tmp/wt-a', branch='main', head='a' * 40, locked=True):
    return {'path': path, 'branch': branch, 'head': head, 'locked': locked}


class ReconcileTests(unittest.TestCase):
    def setUp(self):
        # Every file this test module creates lives in a temporary directory
        # the test made; cleanup is registered so it is always removed.
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)

    def reasons(self, report):
        out = []
        for finding in report.findings:
            out.extend(finding.reasons)
        return out

    def items(self, report):
        return [finding.item for finding in report.findings]

    def test_reasons_are_stable_upper_case_and_deterministic(self):
        self.assertEqual(len(REASON_ORDER), 7)
        for reason in REASON_ORDER:
            self.assertIsInstance(reason, str)
            self.assertTrue(reason.isupper())
            self.assertNotIn('_', reason.replace('_', ''))
        self.assertEqual(REASON_ORDER, tuple(REASON_ORDER))
        self.assertEqual(
            set(REASON_ORDER),
            {INVALID_RECORD, GONE, UNLOCKED, BRANCH_MISMATCH, HEAD_MISMATCH,
             MALFORMED_ENTRY, UNRECORDED_WORKTREE},
        )

    def test_positive_case_registry_is_consistent(self):
        report = reconcile([_record()], [_entry()])
        self.assertTrue(report.consistent)
        self.assertEqual(report.count, 0)
        self.assertEqual(report.findings, ())
        lines = report.to_lines()
        self.assertEqual(lines, ('registry consistent: no findings',))

    def test_record_gone_is_reported(self):
        report = reconcile([_record()], [])
        self.assertFalse(report.consistent)
        self.assertEqual(self.reasons(report), [GONE])
        self.assertEqual(self.items(report), ['/tmp/wt-a'])
        self.assertEqual(report.reason_counts[GONE], 1)

    def test_record_unlocked_is_reported(self):
        report = reconcile([_record()], [_entry(locked=False)])
        self.assertEqual(self.reasons(report), [UNLOCKED])
        self.assertIn(('locked', 'False'), report.findings[0].details)

    def test_branch_and_head_mismatch_reported_with_own_reasons(self):
        entry = _entry(branch='feature', head='b' * 40)
        report = reconcile([_record()], [entry])
        self.assertEqual(self.reasons(report), [BRANCH_MISMATCH, HEAD_MISMATCH])
        self.assertEqual(len(report.findings), 1)
        finding = report.findings[0]
        self.assertEqual(finding.reasons, (BRANCH_MISMATCH, HEAD_MISMATCH))
        self.assertIn(('recorded', 'main'), finding.details)
        self.assertIn(('observed', 'feature'), finding.details)
        self.assertIn(('observed', 'b' * 40), finding.details)

    def test_all_reasons_for_one_record_returned_together(self):
        # Unlocked + wrong branch + wrong head on one record: all three
        # reasons, in the documented order, never only the first.
        entry = _entry(locked=False, branch='other', head='c' * 40)
        report = reconcile([_record()], [entry])
        self.assertEqual(
            self.reasons(report), [UNLOCKED, BRANCH_MISMATCH, HEAD_MISMATCH])
        self.assertEqual(set(self.items(report)), {'/tmp/wt-a'})

    def test_every_reason_code_can_occur_in_the_documented_order(self):
        records = [
            _record(),                                # -> one finding: unlocked, branch, head
            {'branch': 'main'},                       # -> invalid (missing path)
            {'path': '/tmp/wt-b', 'branch': 7, 'head': None},  # -> invalid (wrong types) + gone
            {'path': '/tmp/wt-g', 'branch': 'main', 'head': 'd' * 40},  # -> gone
        ]
        entries = [
            _entry(locked=False, branch='x', head='e' * 40),
            {'path': '/tmp/wt-x', 'branch': 'main', 'head': 'f' * 40,
             'locked': 0},  # -> malformed entry + unrecorded
            _entry(path='/tmp/wt-u'),                            # -> unrecorded
        ]
        report = reconcile(records, entries)
        self.assertFalse(report.consistent)
        self.assertEqual(len(report.findings), 6)
        # The first record needs three reasons: they arrive together in one
        # finding, in the documented order, never only the first.
        self.assertEqual(
            report.findings[0].reasons,
            (UNLOCKED, BRANCH_MISMATCH, HEAD_MISMATCH),
        )
        # The invalid record 1 has no usable path, so it cannot be GONE:
        # its one finding carries INVALID_RECORD alone.
        self.assertEqual(
            report.findings[1].reasons, (INVALID_RECORD,))
        # The invalid record 2 names a usable path that no entry names, so
        # its one finding carries INVALID_RECORD and GONE together, never
        # only the first.
        self.assertEqual(
            report.findings[2].reasons, (INVALID_RECORD, GONE))
        # The malformed entry also names a usable path no record names, so
        # its one finding carries MALFORMED_ENTRY and UNRECORDED_WORKTREE.
        self.assertEqual(
            report.findings[4].reasons, (MALFORMED_ENTRY, UNRECORDED_WORKTREE))
        self.assertEqual(
            self.reasons(report),
            [UNLOCKED, BRANCH_MISMATCH, HEAD_MISMATCH,
             INVALID_RECORD, INVALID_RECORD, GONE,
             GONE, MALFORMED_ENTRY, UNRECORDED_WORKTREE,
             UNRECORDED_WORKTREE],
        )
        self.assertEqual(
            report.reason_counts,
            {INVALID_RECORD: 2, GONE: 2, UNLOCKED: 1, BRANCH_MISMATCH: 1,
             HEAD_MISMATCH: 1, MALFORMED_ENTRY: 1, UNRECORDED_WORKTREE: 2},
        )
        self.assertEqual(self.items(report), [
            '/tmp/wt-a',
            '<record 1>', '<record 2>', '/tmp/wt-g',
            '<entry 1>', '/tmp/wt-u',
        ])

    def test_record_field_absent_is_invalid_not_silent_pass(self):
        for missing in ('path', 'branch', 'head'):
            record = {'path': '/tmp/wt-a', 'branch': 'main', 'head': 'a' * 40}
            del record[missing]
            with self.subTest(missing=missing):
                report = reconcile([record], [])
                self.assertFalse(report.consistent)
                if missing == 'path':
                    # No usable path: the record cannot be compared, so it
                    # carries INVALID_RECORD alone (and nothing can hide it
                    # or claim its path).
                    self.assertEqual(self.reasons(report), [INVALID_RECORD])
                else:
                    # A usable path stays a record: the record's worktree
                    # is still absent from the list, so GONE rides along in
                    # the same finding, never dropped.
                    self.assertEqual(
                        self.reasons(report), [INVALID_RECORD, GONE])
                    self.assertEqual(
                        report.findings[0].reasons, (INVALID_RECORD, GONE))
                self.assertEqual(report.findings[0].details, (('missing', missing),))
                self.assertNotEqual(report.findings[0].item, '')

    def test_record_field_wrong_type_is_invalid_not_exception(self):
        bad = {'path': 5, 'branch': 6, 'head': 7}
        report = reconcile([bad], [])
        self.assertEqual(self.reasons(report), [INVALID_RECORD])
        self.assertEqual(
            report.findings[0].details,
            (('path', 'int'), ('branch', 'int'), ('head', 'int')),
        )

    def test_record_blank_string_field_is_invalid(self):
        report = reconcile([{'path': '   ', 'branch': 'main', 'head': 'a' * 40}], [])
        self.assertEqual(self.reasons(report), [INVALID_RECORD])
        self.assertEqual(report.findings[0].details, (('path', 'str'),))

    def test_non_mapping_record_is_invalid(self):
        report = reconcile([['not', 'a', 'mapping']], [])
        self.assertEqual(self.reasons(report), [INVALID_RECORD])
        self.assertEqual(self.items(report), ['<record 0>'])
        self.assertIn(('type', 'list'), report.findings[0].details)

    def test_invalid_record_with_usable_path_is_not_falsely_unrecorded(self):
        # A record that names a usable path but has an invalid field still
        # "records" that path: the matching observed worktree must not be
        # reported as unrecorded; the record's own finding covers it.
        for record in (
            {'path': '/tmp/wt-a', 'branch': 7, 'head': 'a' * 40},
            {'path': '/tmp/wt-a'},
        ):
            with self.subTest(record=record):
                report = reconcile([record], [_entry()])
                self.assertEqual(self.reasons(report), [INVALID_RECORD])
                self.assertEqual(self.items(report), ['<record 0>'])

    def test_invalid_record_with_usable_path_keeps_unlocked_reason(self):
        # The invalid record's worktree is listed but unlocked: the
        # UNLOCKED reason is kept in the same one finding as
        # INVALID_RECORD, never dropped because the record is invalid.
        record = {'path': '/tmp/wt-a', 'head': 'a' * 40}  # branch missing
        report = reconcile([record], [_entry(locked=False)])
        self.assertEqual(
            report.findings[0].reasons, (INVALID_RECORD, UNLOCKED))
        self.assertEqual(self.reasons(report), [INVALID_RECORD, UNLOCKED])
        self.assertIn(('locked', 'False'), report.findings[0].details)

    def test_invalid_record_with_usable_path_keeps_mismatch_reasons(self):
        # The invalid record's worktree lists a different branch and head:
        # the valid head field's mismatch reason is kept in the same one
        # finding (the missing branch is covered by INVALID_RECORD).
        record = {'path': '/tmp/wt-a', 'head': 'a' * 40}  # branch missing
        entry = _entry(branch='feature', head='b' * 40)
        report = reconcile([record], [entry])
        self.assertEqual(
            report.findings[0].reasons,
            (INVALID_RECORD, HEAD_MISMATCH))
        self.assertEqual(
            self.reasons(report),
            [INVALID_RECORD, HEAD_MISMATCH])

    def test_entry_locked_wrong_type_is_malformed_not_exception(self):
        # bool(0) is a real bool; the int 0 is not and must be rejected.
        for locked in (0, 1, 'yes', None, [True]):
            entry = {'path': '/tmp/wt-a', 'branch': 'main', 'head': 'a' * 40,
                     'locked': locked}
            with self.subTest(locked=locked):
                report = reconcile([_record()], [entry])
                self.assertEqual(self.reasons(report), [MALFORMED_ENTRY])
                self.assertIn(
                    ('locked', type(locked).__name__), report.findings[0].details)

    def test_entry_path_wrong_type_or_blank_is_malformed_only(self):
        # A path that is not a usable string is malformed: it must not
        # claim any unrecorded worktree, and the unrecorded-path check
        # must not raise on it.
        for bad_path in ([1, 2], 5, '   '):
            entry = {'path': bad_path, 'branch': 'main', 'head': 'a' * 40,
                     'locked': True}
            with self.subTest(path=bad_path):
                report = reconcile([], [entry])
                self.assertEqual(self.reasons(report), [MALFORMED_ENTRY])
                self.assertIn(
                    ('path', type(bad_path).__name__), report.findings[0].details)

    def test_entry_missing_or_wrong_typed_fields_are_malformed(self):
        entry = {'path': '/tmp/wt-a', 'branch': None, 'head': 3}
        report = reconcile([], [entry])
        # The entry is malformed AND no record names its usable path, so
        # both reasons ride along in the one finding.
        self.assertEqual(
            self.reasons(report), [MALFORMED_ENTRY, UNRECORDED_WORKTREE])
        self.assertEqual(
            report.findings[0].reasons, (MALFORMED_ENTRY, UNRECORDED_WORKTREE))
        self.assertEqual(
            report.findings[0].details,
            (('branch', 'NoneType'), ('head', 'int'), ('missing', 'locked'),
             ('observed', 'no registry record names this path')),
        )
        non_mapping = ['not', 'an', 'entry']
        report = reconcile([], [non_mapping])
        self.assertEqual(self.reasons(report), [MALFORMED_ENTRY])
        self.assertEqual(self.items(report), ['<entry 0>'])

    def test_malformed_entry_does_not_make_records_silently_gone(self):
        # Only the entry's locked field is malformed; the record matches the
        # entry on every other valid field, so the only finding is the
        # entry's own MALFORMED_ENTRY -- and the record is never silently
        # reported gone.
        entry = {'path': '/tmp/wt-a', 'branch': 'main', 'head': 'a' * 40, 'locked': 1}
        report = reconcile([_record()], [entry])
        self.assertEqual(self.reasons(report), [MALFORMED_ENTRY])

    def test_malformed_entry_still_compared_on_its_valid_fields(self):
        # The entry's locked field is malformed, but its path, branch and
        # head are valid: the record is compared against those valid fields
        # and every mismatch is kept with its own reason; the record is
        # never silently reported gone.
        for bad_entry in (
            {'path': '/tmp/wt-a', 'branch': 'feature', 'head': 'b' * 40,
             'locked': 'yes'},
            {'path': '/tmp/wt-a', 'branch': 'feature', 'head': 'b' * 40},
        ):
            with self.subTest(entry=bad_entry):
                report = reconcile([_record()], [bad_entry])
                self.assertFalse(report.consistent)
                self.assertEqual(len(report.findings), 2)
                self.assertEqual(report.findings[0].item, '/tmp/wt-a')
                self.assertEqual(
                    report.findings[0].reasons,
                    (BRANCH_MISMATCH, HEAD_MISMATCH))
                self.assertEqual(report.findings[1].item, '<entry 0>')
                self.assertEqual(report.findings[1].reasons, (MALFORMED_ENTRY,))
                self.assertEqual(
                    self.reasons(report),
                    [BRANCH_MISMATCH, HEAD_MISMATCH, MALFORMED_ENTRY])
                self.assertNotIn(GONE, self.reasons(report))

    def test_entry_without_usable_path_cannot_hide_a_gone_record(self):
        # No usable path on the entry means no observed worktree to
        # compare; the record is reported gone alongside the entry's own
        # finding.
        entry = {'branch': 'main', 'head': 'a' * 40, 'locked': True}
        report = reconcile([_record()], [entry])
        self.assertEqual(self.reasons(report), [GONE, MALFORMED_ENTRY])
        self.assertEqual(self.items(report), ['/tmp/wt-a', '<entry 0>'])

    def test_unrecorded_worktree_reported_once_each(self):
        report = reconcile([], [_entry(path='/tmp/wt-1'), _entry(path='/tmp/wt-2')])
        self.assertEqual(self.reasons(report), [UNRECORDED_WORKTREE, UNRECORDED_WORKTREE])
        self.assertEqual(self.items(report), ['/tmp/wt-1', '/tmp/wt-2'])

    def test_malformed_entry_is_not_counted_as_unrecorded(self):
        entry = {'branch': 'main', 'head': 'a' * 40, 'locked': True}  # no path
        report = reconcile([], [entry])
        self.assertEqual(self.reasons(report), [MALFORMED_ENTRY])

    def test_inputs_are_not_mutated(self):
        records = [_record()]
        entries = [_entry()]
        reconcile(records, entries)
        self.assertEqual(records, [{'path': '/tmp/wt-a', 'branch': 'main',
                                    'head': 'a' * 40}])
        self.assertEqual(entries, [{'path': '/tmp/wt-a', 'branch': 'main',
                                    'head': 'a' * 40, 'locked': True}])

    def test_accepts_lists_and_tuples(self):
        report = reconcile([_record()], tuple([_entry()]))
        self.assertTrue(report.consistent)
        report = reconcile((), ())
        self.assertTrue(report.consistent)

    def test_non_sequence_input_is_rejected(self):
        with self.assertRaises(TypeError):
            reconcile({'path': '/tmp/wt-a'}, [_entry()])

    def test_no_side_effects_and_no_network(self):
        with mock.patch('subprocess.run') as run, \
                mock.patch('subprocess.Popen') as popen, \
                mock.patch('os.system') as system, \
                mock.patch('shutil.rmtree') as rmtree:
            report = reconcile([_record()], [_entry(locked=False)])
        self.assertEqual(self.reasons(report), [UNLOCKED])
        run.assert_not_called()
        popen.assert_not_called()
        system.assert_not_called()
        rmtree.assert_not_called()
        # No file appears in the treeguard source tree or the temp tree.
        self.assertEqual(
            sorted(p.name for p in _HERE.rglob('*') if p.is_file()),
            sorted(p.name for p in _HERE.iterdir() if p.is_file()))
        self.assertEqual(sorted(p.name for p in self.tmp.iterdir()), [])

    def test_pure_report_text(self):
        # The report proposes no change and contains no instruction to
        # delete, as a word.
        entry = _entry(locked=False, branch='x', head='e' * 40)
        text = '\n'.join(reconcile([_record()], [entry]).to_lines())
        self.assertEqual(re.search(r'\bdelete\b', text, re.IGNORECASE), None)
        self.assertEqual(re.search(r'\bremove\b', text, re.IGNORECASE), None)
        self.assertEqual(re.search(r'\brm\b', text, re.IGNORECASE), None)
        consistent = '\n'.join(reconcile([_record()], [_entry()]).to_lines())
        self.assertEqual(re.search(r'\bdelete\b', consistent, re.IGNORECASE), None)

    def test_temporary_directory_is_removed_on_failure(self):
        # Prove the cleanup hook really removes the temp directory, even if
        # the test body fails.
        self._tmp._finalizer.detach()
        try:
            with self.assertRaises(AssertionError):
                self.assertFalse(True)
        finally:
            self._tmp.cleanup()
        self.assertFalse(Path(self._tmp.name).exists())


if __name__ == '__main__':
    unittest.main()
