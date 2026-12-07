"""Tests for the R9 - Reconcile porcelain parser (issue #2787).

Discipline followed here (acceptance A5 of #2787, comment
c7458044565):

* every file or directory a test creates is under a temporary
  directory the test made and removes (``tempfile``);
* nothing is created in the source tree or in the home directory;
* neither this module nor the module under test contains a switch
  that changes interpreter bytecode writing.

The input follows ``git worktree list --porcelain -z``: fields are
NUL-separated, each record is terminated by an empty NUL-terminated
field (so records are separated by ``\\0\\0`` and the final record ends
with ``\\0\\0``), and every synthetic input below is valid for that
format.
"""

import os
import subprocess
import sys
import tempfile
import types
import unittest
import unittest.mock
from pathlib import Path

_TESTS_DIR = Path(__file__).resolve().parent
_WORKTREE_LIST_PATH = _TESTS_DIR.parent / 'treeguard' / 'worktree_list.py'

# Load the module under test via compile + exec rather than import so
# importing it never creates __pycache__ in the source tree (A5).
worktree_list = types.ModuleType('treeguard.worktree_list')
worktree_list.__file__ = str(_WORKTREE_LIST_PATH)
sys.modules['treeguard.worktree_list'] = worktree_list
exec(
    compile(_WORKTREE_LIST_PATH.read_text(encoding='utf-8'),
            str(_WORKTREE_LIST_PATH), 'exec'),
    worktree_list.__dict__,
)

AttributeBeforeWorktree = worktree_list.AttributeBeforeWorktree
DuplicatedAttribute = worktree_list.DuplicatedAttribute
EmptyPath = worktree_list.EmptyPath
IncompleteEntry = worktree_list.IncompleteEntry
InvalidHEAD = worktree_list.InvalidHEAD
MalformedPorcelain = worktree_list.MalformedPorcelain
UnknownAttribute = worktree_list.UnknownAttribute
WorktreeEntry = worktree_list.WorktreeEntry
parse_worktree_list = worktree_list.parse_worktree_list

SHA = 'a' * 40
SHA2 = 'b' * 40
SHA64 = 'c' * 64


def nul(*lines):
    """Join porcelain lines with NUL and terminate with an empty record."""
    return '\0'.join(lines) + '\0\0'


def expect_refusal(self, text, exc_type, reason):
    with self.assertRaises(exc_type) as caught:
        parse_worktree_list(text)
    self.assertEqual(caught.exception.reason, reason)
    self.assertEqual(caught.exception.REASON, reason)


class ParseWorktreeListTests(unittest.TestCase):
    def setUp(self):
        # Temp directory owned by the tests; removed in tearDown.  The
        # parser needs no files, but the rule is that anything a test
        # creates lives here.
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.home = Path(self._tmp.name) / 'home'
        self.home.mkdir()

    # -- accepted shapes -------------------------------------------------

    def test_main_worktree_on_branch(self):
        text = nul(
            'worktree /w/main',
            'HEAD %s' % SHA,
            'branch refs/heads/main',
        )
        (entry,) = parse_worktree_list(text)
        self.assertIsInstance(entry, WorktreeEntry)
        self.assertEqual(entry.path, '/w/main')
        self.assertEqual(entry.head, SHA)
        self.assertEqual(entry.branch, 'refs/heads/main')
        self.assertFalse(entry.detached)
        self.assertFalse(entry.bare)
        self.assertFalse(entry.locked)
        self.assertIsNone(entry.lock_reason)
        self.assertFalse(entry.prunable)
        self.assertIsNone(entry.prunable_reason)

    def test_linked_worktree_on_branch(self):
        # In real porcelain -z output, records are separated by an
        # empty NUL-terminated field (``\0\0``).
        text = nul(
            'worktree /w/main',
            'HEAD %s' % SHA,
            'branch refs/heads/main',
            '',
            'worktree /w/feature',
            'HEAD %s' % SHA2,
            'branch refs/heads/feature',
        )
        main, linked = parse_worktree_list(text)
        self.assertEqual(main.path, '/w/main')
        self.assertEqual(linked.path, '/w/feature')
        self.assertEqual(linked.head, SHA2)
        self.assertEqual(linked.branch, 'refs/heads/feature')

    def test_input_order_is_preserved(self):
        lines = []
        for i in range(5):
            if i > 0:
                lines.append('')
            lines.extend([
                'worktree /w/t%d' % i,
                'HEAD %s' % ('%040x' % i),
                'branch refs/heads/t%d' % i,
            ])
        entries = parse_worktree_list(nul(*lines))
        self.assertEqual(len(entries), 5)
        self.assertEqual(
            [e.path for e in entries],
            ['/w/t%d' % i for i in range(5)])

    def test_detached_worktree(self):
        text = nul(
            'worktree /w/main',
            'HEAD %s' % SHA,
            'branch refs/heads/main',
            '',
            'worktree /w/detached',
            'HEAD %s' % SHA2,
            'detached',
        )
        main, detached = parse_worktree_list(text)
        self.assertIsNone(detached.branch)
        self.assertTrue(detached.detached)
        self.assertEqual(detached.head, SHA2)
        self.assertFalse(main.detached)
        self.assertEqual(main.branch, 'refs/heads/main')

    def test_bare_worktree_without_head(self):
        # ``git worktree list`` prints a bare repository as just
        # ``worktree <path>`` + ``bare`` (no HEAD, no branch).
        text = nul(
            'worktree /w/bare.git',
            'bare',
            '',
            'worktree /w/main',
            'HEAD %s' % SHA,
            'branch refs/heads/main',
        )
        bare, main = parse_worktree_list(text)
        self.assertTrue(bare.bare)
        self.assertIsNone(bare.head)
        self.assertIsNone(bare.branch)
        self.assertFalse(bare.detached)
        self.assertFalse(main.bare)
        self.assertEqual(main.path, '/w/main')

    def test_locked_with_reason(self):
        text = nul(
            'worktree /w/locked',
            'HEAD %s' % SHA,
            'branch refs/heads/main',
            'locked keep for migration',
        )
        (entry,) = parse_worktree_list(text)
        self.assertTrue(entry.locked)
        self.assertEqual(entry.lock_reason, 'keep for migration')
        self.assertFalse(entry.prunable)
        self.assertIsNone(entry.prunable_reason)

    def test_locked_without_reason(self):
        text = nul(
            'worktree /w/locked',
            'HEAD %s' % SHA,
            'branch refs/heads/main',
            'locked',
        )
        (entry,) = parse_worktree_list(text)
        self.assertTrue(entry.locked)
        self.assertIsNone(entry.lock_reason)

    def test_prunable_with_and_without_reason(self):
        text = nul(
            'worktree /w/p1',
            'HEAD %s' % SHA,
            'branch refs/heads/one',
            'prunable gitdir missing',
            '',
            'worktree /w/p2',
            'HEAD %s' % SHA2,
            'branch refs/heads/two',
            'prunable',
        )
        first, second = parse_worktree_list(text)
        self.assertTrue(first.prunable)
        self.assertEqual(first.prunable_reason, 'gitdir missing')
        self.assertTrue(second.prunable)
        self.assertIsNone(second.prunable_reason)

    def test_locked_and_prunable_reasons_stay_separate(self):
        text = nul(
            'worktree /w/both',
            'HEAD %s' % SHA,
            'branch refs/heads/main',
            'locked pinned',
            'prunable stale gitdir',
        )
        (entry,) = parse_worktree_list(text)
        self.assertTrue(entry.locked)
        self.assertEqual(entry.lock_reason, 'pinned')
        self.assertTrue(entry.prunable)
        self.assertEqual(entry.prunable_reason, 'stale gitdir')

    def test_embedded_newlines_in_path_and_reasons(self):
        text = nul(
            'worktree /w/dir\nwith\nnewlines',
            'HEAD %s' % SHA,
            'branch refs/heads/main',
            'locked line one\nline two',
            'prunable stale\ngitdir',
        )
        (entry,) = parse_worktree_list(text)
        self.assertEqual(entry.path, '/w/dir\nwith\nnewlines')
        self.assertTrue(entry.locked)
        self.assertEqual(entry.lock_reason, 'line one\nline two')
        self.assertTrue(entry.prunable)
        self.assertEqual(entry.prunable_reason, 'stale\ngitdir')

    def test_full_sha_head_is_accepted(self):
        text = nul(
            'worktree /w/main',
            'HEAD %s' % SHA64,
            'branch refs/heads/main',
        )
        (entry,) = parse_worktree_list(text)
        self.assertEqual(entry.head, SHA64)

    def test_empty_input_yields_no_entries(self):
        self.assertEqual(parse_worktree_list(''), [])

    def test_branch_value_may_contain_colons(self):
        text = nul(
            'worktree /w/main',
            'HEAD %s' % SHA,
            'branch refs/heads/fix: odd',
        )
        (entry,) = parse_worktree_list(text)
        self.assertEqual(entry.branch, 'refs/heads/fix: odd')

    # -- refusal cases ---------------------------------------------------

    def test_attribute_before_worktree_line(self):
        expect_refusal(
            self,
            nul('HEAD %s' % SHA, 'worktree /w/main', 'branch refs/heads/m'),
            AttributeBeforeWorktree, 'ATTRIBUTE_BEFORE_WORKTREE')
        expect_refusal(
            self,
            nul('branch refs/heads/m', 'worktree /w/main', 'HEAD %s' % SHA),
            AttributeBeforeWorktree, 'ATTRIBUTE_BEFORE_WORKTREE')

    def test_unknown_attribute(self):
        expect_refusal(
            self,
            nul('worktree /w/main', 'HEAD %s' % SHA,
                'branch refs/heads/m', 'stale'),
            UnknownAttribute, 'UNKNOWN_ATTRIBUTE')

    def test_duplicated_attribute(self):
        # A duplicated attribute is the *same* attribute appearing
        # twice within one entry (the contract's DUPLICATED_ATTRIBUTE
        # case); two different attributes are not a duplicate.
        expect_refusal(
            self,
            nul('worktree /w/main', 'HEAD %s' % SHA, 'HEAD %s' % SHA,
                'branch refs/heads/m'),
            DuplicatedAttribute, 'DUPLICATED_ATTRIBUTE')
        expect_refusal(
            self,
            nul('worktree /w/main', 'HEAD %s' % SHA,
                'branch refs/heads/m', 'bare', 'bare'),
            DuplicatedAttribute, 'DUPLICATED_ATTRIBUTE')
        expect_refusal(
            self,
            nul('worktree /w/main', 'HEAD %s' % SHA,
                'branch refs/heads/m', 'branch refs/heads/other'),
            DuplicatedAttribute, 'DUPLICATED_ATTRIBUTE')

    def test_worktree_without_record_separator_is_refused(self):
        # A new ``worktree`` field without the empty record separator
        # (``\0\0``) is a duplicated attribute inside the open entry.
        text = nul(
            'worktree /w/main',
            'HEAD %s' % SHA,
            'branch refs/heads/main',
            'worktree /w/other',
            'HEAD %s' % SHA2,
            'detached',
        )
        expect_refusal(self, text, DuplicatedAttribute,
                       'DUPLICATED_ATTRIBUTE')

    def test_empty_path(self):
        expect_refusal(self, nul('worktree ', 'HEAD %s' % SHA,
                                 'branch refs/heads/m'),
                       EmptyPath, 'EMPTY_PATH')
        expect_refusal(
            self,
            nul('worktree /w/main', 'HEAD %s' % SHA, 'branch '),
            EmptyPath, 'EMPTY_PATH')

    def test_invalid_head_values(self):
        for bad in ('a' * 39,            # too short
                    'A' * 40,            # upper-case
                    'g' + 'a' * 39,      # not hexadecimal
                    'a' * 65,            # wrong length
                    '%s ' % SHA,         # trailing junk
                    ''):                # missing value
            expect_refusal(
                self,
                nul('worktree /w/main', 'HEAD %s' % bad,
                    'branch refs/heads/m'),
                InvalidHEAD, 'INVALID_HEAD',
            )

    def test_incomplete_non_bare_entries_are_refused(self):
        for text in (
                nul('worktree /w/main'),
                nul('worktree /w/main', 'HEAD %s' % SHA),
                nul('worktree /w/main', 'branch refs/heads/m'),
                nul('worktree /w/main', 'detached'),
                nul('worktree /w/main', 'HEAD %s' % SHA,
                    'branch refs/heads/m', '', 'worktree /w/other')):
            expect_refusal(self, text, IncompleteEntry, 'INCOMPLETE_ENTRY')

    def test_contradictory_entry_states_are_refused(self):
        for text in (
                nul('worktree /w/main', 'HEAD %s' % SHA,
                    'branch refs/heads/m', 'detached'),
                nul('worktree /w/main', 'HEAD %s' % SHA,
                    'detached', 'branch refs/heads/m'),
                nul('worktree /w/bare.git', 'HEAD %s' % SHA,
                    'branch refs/heads/main', 'bare'),
                nul('worktree /w/bare.git', 'bare',
                    'HEAD %s' % SHA, 'branch refs/heads/main'),
                nul('worktree /w/bare.git', 'HEAD %s' % SHA,
                    'detached', 'bare'),
                nul('worktree /w/bare.git', 'HEAD %s' % SHA, 'bare'),
                nul('worktree /w/bare.git', 'branch refs/heads/main', 'bare'),
                nul('worktree /w/bare.git', 'detached', 'bare'),
                nul('worktree /w/main', 'HEAD %s' % SHA,
                    'branch refs/heads/main', '',
                    'worktree /w/bad', 'HEAD %s' % SHA2,
                    'branch refs/heads/other', 'detached')):
            expect_refusal(self, text, MalformedPorcelain,
                           'MALFORMED_PORCELAIN')

    def test_unterminated_final_entry(self):
        expect_refusal(
            self,
            'worktree /w/main\0HEAD %s\0branch refs/heads/m' % SHA,
            IncompleteEntry, 'INCOMPLETE_ENTRY')
        expect_refusal(
            self,
            'worktree /w/main\0HEAD %s\0branch refs/heads/m\0' % SHA,
            IncompleteEntry, 'INCOMPLETE_ENTRY')

    def test_separate_reason_attribute_is_refused(self):
        expect_refusal(
            self,
            nul('worktree /w/main', 'HEAD %s' % SHA,
                'branch refs/heads/m', 'locked', 'reason: orphan'),
            MalformedPorcelain, 'MALFORMED_PORCELAIN')
        expect_refusal(
            self,
            nul('worktree /w/main', 'HEAD %s' % SHA,
                'branch refs/heads/m', 'locked', 'reason orphan'),
            UnknownAttribute, 'UNKNOWN_ATTRIBUTE')

    def test_line_without_attribute_value_separators(self):
        # 'not-a-line' is neither ``attribute`` nor
        # ``attribute value``: the generic refusal applies.
        expect_refusal(
            self,
            nul('worktree /w/main', 'HEAD %s' % SHA,
                'branch refs/heads/m', 'not-a-line'),
            MalformedPorcelain, 'MALFORMED_PORCELAIN')

    def test_boolean_attributes_refuse_values(self):
        for line in ('detached junk', 'detached '):
            expect_refusal(
                self,
                nul('worktree /w/main', 'HEAD %s' % SHA, line),
                MalformedPorcelain, 'MALFORMED_PORCELAIN')
        for line in ('bare junk', 'bare '):
            expect_refusal(
                self,
                nul('worktree /w/main', 'HEAD %s' % SHA,
                    'branch refs/heads/m', line),
                MalformedPorcelain, 'MALFORMED_PORCELAIN')

    def test_refusals_leave_no_partial_entries(self):
        for text in (
                nul('HEAD %s' % SHA, 'worktree /w/main'),
                nul('worktree /w/main', 'HEAD %s' % SHA,
                    'HEAD %s' % SHA),
                nul('worktree /w/main', 'HEAD %s' % SHA,
                    'branch refs/heads/main', '', 'worktree /w/other')):
            with self.assertRaises(MalformedPorcelain):
                parse_worktree_list(text)

    # -- purity ----------------------------------------------------------

    def test_input_must_be_str(self):
        with self.assertRaises(TypeError):
            parse_worktree_list(b'worktree /w/main\0')

    def test_parsing_runs_no_git(self):
        def _refuse(*args, **kwargs):  # pragma: no cover - must not run
            raise AssertionError('Git was executed during parsing')

        original = subprocess.run
        self.addCleanup(setattr, subprocess, 'run', original)
        subprocess.run = _refuse
        entries = parse_worktree_list(
            nul('worktree /w/main', 'HEAD %s' % SHA,
                'branch refs/heads/main'))
        self.assertEqual(len(entries), 1)

    def test_parsing_ignores_the_environment(self):
        before = parse_worktree_list(
            nul('worktree /w/main', 'HEAD %s' % SHA,
                'branch refs/heads/main'))
        with unittest.mock.patch.dict(
                os.environ,
                {'HOME': str(self.home), 'GIT_DIR': '/nonexistent'}):
            after = parse_worktree_list(
                nul('worktree /w/main', 'HEAD %s' % SHA,
                    'branch refs/heads/main'))
        self.assertEqual(before, after)

    def test_environment_patch_restores_absent_and_present_keys(self):
        env = {'EXISTING': 'orig'}
        with unittest.mock.patch.dict(
                env, {'EXISTING': 'changed', 'ABSENT': 'added'}):
            self.assertEqual(env['EXISTING'], 'changed')
            self.assertEqual(env['ABSENT'], 'added')
        self.assertEqual(env, {'EXISTING': 'orig'})

        with self.assertRaises(RuntimeError):
            with unittest.mock.patch.dict(
                    env, {'EXISTING': 'changed', 'ABSENT': 'added'}):
                raise RuntimeError('boom')
        self.assertEqual(env, {'EXISTING': 'orig'})


class DisciplineTests(unittest.TestCase):
    """A5 discipline: temp-dir ownership and no bytecode-writing switch."""

    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.home = Path(self._tmp.name) / 'home'
        self.home.mkdir()
        self.tree_root = (Path(__file__).resolve().parent.parent)

    def snapshot(self, root):
        """Read-only listing of a directory tree (no files created)."""
        names = set()
        for dirpath, _dirnames, filenames in os.walk(root):
            base = Path(dirpath)
            for name in filenames:
                names.add((base / name).relative_to(root))
        return names

    def test_source_tree_and_home_are_untouched(self):
        tree_before = self.snapshot(self.tree_root)
        home_before = {name.name for name in os.scandir(self.home)}
        parse_worktree_list(nul('worktree /w/main', 'HEAD %s' % SHA,
                                'branch refs/heads/main'))
        self.assertEqual(self.snapshot(self.tree_root), tree_before)
        self.assertEqual({name.name for name in os.scandir(self.home)},
                         home_before)

    def test_no_bytecode_writing_switch_in_either_module(self):
        # The checks are assembled from parts so the test source itself
        # never contains a complete switch.
        switches = (
            'dont_' + 'write_' + 'byte' + 'code',
            'py_' + 'compile',
            'source_to_' + 'code',
            'write_' + 'byte' + 'code',
        )
        for module in (worktree_list, sys.modules[__name__]):
            source = Path(module.__file__).read_bytes().decode('utf-8')
            for switch in switches:
                self.assertNotIn(switch, source)


if __name__ == '__main__':
    unittest.main()
