"""Tests for the TreeGuard worktree holder check (Issue #2787, P1).

The test module is discoverable with ``unittest discover -s
tools/treeguard/tests`` and needs neither a package marker file nor lsof.
Synthetic lsof field output is written here and the process runner is
replaced, so no real lsof is started.  Every file the tests create lives in
a temporary directory made and removed by the test.
"""

import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

_MODULE_ROOT = Path(__file__).resolve().parents[1]
if str(_MODULE_ROOT) not in sys.path:
    sys.path.insert(0, str(_MODULE_ROOT))

from treeguard import holders  # noqa: E402


def _field_output(groups):
    """Build lsof ``-F pfn`` output from (pid, [(kind, path), ...]) groups."""

    lines = []
    for pid, uses in groups:
        lines.append('p%d' % pid)
        for kind, path in uses:
            lines.append('f%s' % kind)
            lines.append('n%s' % path)
    return '\n'.join(lines) + '\n'


class HolderTests(unittest.TestCase):
    def setUp(self):
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        self.base = Path(temporary.name)
        self.root = self.base / 'worktree'
        self.root.mkdir()
        self.lsof = self.base / 'lsof'
        self.lsof.write_text('synthetic fake lsof, never executed\n', encoding='utf-8')
        self.lsof.chmod(0o700)

    def _check(self, stdout='', returncode=0, paths=None, runner=None):
        if paths is None:
            paths = (str(self.lsof),)
        calls = []

        def default_runner(argv, timeout):
            calls.append((argv, timeout))
            return subprocess.CompletedProcess(argv, returncode, stdout, '')

        if runner is None:
            runner = default_runner
        with patch.object(holders, 'LSOF_PATHS', paths), \
                patch.object(holders, '_run_process', runner):
            answer = holders.find_worktree_holders(str(self.root))
        return answer, calls

    def assert_unknown(self, answer, reason):
        self.assertIsInstance(answer, holders.HolderAnswer)
        self.assertEqual(answer.state, holders.STATE_UNKNOWN)
        self.assertEqual(answer.reason, reason)
        self.assertEqual(answer.pids, ())

    def test_no_lsof_at_fixed_paths_is_unknown(self):
        answer, calls = self._check(paths=(str(self.base / 'missing'),))
        self.assert_unknown(answer, holders.REASON_LSOF_NOT_FOUND)
        self.assertEqual(calls, [])

    def test_path_is_not_searched(self):
        bindir = self.base / 'bin'
        bindir.mkdir()
        fake = bindir / 'lsof'
        fake.write_text('synthetic fake lsof, never executed\n', encoding='utf-8')
        fake.chmod(0o700)
        with patch.dict(os.environ, {'PATH': str(bindir)}):
            answer, calls = self._check(paths=())
        self.assert_unknown(answer, holders.REASON_LSOF_NOT_FOUND)
        self.assertEqual(calls, [])

    def test_non_executable_file_and_directory_are_not_lsof(self):
        plain = self.base / 'plain-lsof'
        plain.write_text('synthetic\n', encoding='utf-8')
        plain.chmod(0o600)
        directory = self.base / 'lsof-directory'
        directory.mkdir()
        answer, calls = self._check(paths=(str(plain), str(directory)))
        self.assert_unknown(answer, holders.REASON_LSOF_NOT_FOUND)
        self.assertEqual(calls, [])

    def test_regular_file_without_execute_access_is_not_lsof(self):
        candidate = self.base / 'execute-bit-lsof'
        candidate.write_text('synthetic fake lsof, never executed\n', encoding='utf-8')
        candidate.chmod(0o100)
        with patch.object(holders.os, 'access', return_value=False):
            answer, calls = self._check(paths=(str(candidate),))
        self.assert_unknown(answer, holders.REASON_LSOF_NOT_FOUND)
        self.assertEqual(calls, [])

    def test_fixed_arguments_fixed_timeout_and_no_shell(self):
        stdout = _field_output([(7, [('cwd', str(self.base / 'elsewhere'))])])
        calls = []

        def fake_run(argv, **kwargs):
            calls.append((argv, kwargs))
            return subprocess.CompletedProcess(argv, 0, stdout, '')

        with patch.object(holders, 'LSOF_PATHS', (str(self.lsof),)), \
                patch.object(holders.subprocess, 'run', fake_run):
            answer = holders.find_worktree_holders(str(self.root))

        self.assertIsInstance(answer, holders.HolderAnswer)
        self.assertEqual(answer.state, holders.STATE_NONE)
        self.assertEqual(len(calls), 1)
        argv, kwargs = calls[0]
        self.assertEqual(argv, [
            str(self.lsof), '-n', '-P', '-w', '-F', 'pfn',
            '-u', str(os.getuid()),
        ])
        self.assertIs(kwargs['shell'], False)
        self.assertEqual(kwargs['timeout'], holders.LSOF_TIMEOUT_SECONDS)
        self.assertIs(kwargs['check'], False)

    def test_timeout_is_unknown(self):
        def runner(argv, timeout):
            raise subprocess.TimeoutExpired(argv, timeout)

        answer, _ = self._check(runner=runner)
        self.assert_unknown(answer, holders.REASON_LSOF_TIMEOUT)

    def test_start_failure_is_unknown(self):
        def runner(argv, timeout):
            raise OSError('synthetic start failure')

        answer, _ = self._check(runner=runner)
        self.assert_unknown(answer, holders.REASON_LSOF_START_FAILED)

    def test_nonzero_exit_without_output_is_unknown(self):
        answer, _ = self._check(stdout='', returncode=1)
        self.assert_unknown(answer, holders.REASON_LSOF_EXIT_NONZERO)

    def test_nonzero_exit_with_parseable_output_is_unknown(self):
        stdout = _field_output([
            (7, [('cwd', str(self.base / 'elsewhere'))]),
        ])
        answer, _ = self._check(stdout=stdout, returncode=1)
        self.assert_unknown(answer, holders.REASON_LSOF_EXIT_NONZERO)

    def test_nonzero_exit_with_holders_is_unknown(self):
        stdout = _field_output([(7, [('cwd', str(self.root))])])
        answer, _ = self._check(stdout=stdout, returncode=2)
        self.assert_unknown(answer, holders.REASON_LSOF_EXIT_NONZERO)

    def test_empty_output_is_unknown(self):
        answer, _ = self._check(stdout='', returncode=0)
        self.assert_unknown(answer, holders.REASON_LSOF_NO_OUTPUT)

    def test_truncated_output_is_unknown(self):
        complete = _field_output([
            (7, [('cwd', str(self.base / 'elsewhere'))]),
        ])
        for label, text in (
                ('missing final newline', complete.rstrip('\n')),
                ('name field cut short', 'p7\nf3\nn/pa'),
                ('descriptor without name', 'p7\nf3\n')):
            with self.subTest(label=label):
                answer, _ = self._check(stdout=text)
                self.assert_unknown(answer, holders.REASON_LSOF_UNPARSEABLE)

    def test_undecodable_output_is_unknown(self):
        answer, _ = self._check(stdout=b'p7\nf3\nn/\xff\n')
        self.assert_unknown(answer, holders.REASON_LSOF_UNPARSEABLE)

    def test_parser_rejects_output_without_final_newline(self):
        with self.assertRaises(ValueError):
            holders.parse_lsof_field_output('p1\nf3\nn/path')

    def test_unreadable_output_is_unknown(self):
        for label, text in (
                ('unknown field', 'z123\n'),
                ('bad process id', 'pnotanumber\n'),
                ('name without descriptor', 'p12\nn/path\n'),
                ('descriptor without name', 'p12\nf3\n'),
                ('process without use', 'p12\n'),
                ('trailing process record', 'p1\nf3\nn/outside\np2\n'),
                ('blank line', 'p12\n\nf3\nn/path\n')):
            with self.subTest(label=label):
                answer, _ = self._check(stdout=text)
                self.assert_unknown(answer, holders.REASON_LSOF_UNPARSEABLE)

    def test_parser_returns_process_kind_and_path(self):
        text = _field_output([
            (101, [
                ('cwd', str(self.root)),
                ('rtd', str(self.root / 'sub')),
            ]),
            (202, [
                ('txt', str(self.root / 'module.py')),
                ('mem', str(self.root / 'shared.dat')),
                ('4', str(self.root / 'open.log')),
            ]),
        ])
        entries = holders.parse_lsof_field_output(text)
        self.assertEqual(entries, (
            holders.LsofEntry(101, 'cwd', str(self.root)),
            holders.LsofEntry(101, 'rtd', str(self.root / 'sub')),
            holders.LsofEntry(202, 'txt', str(self.root / 'module.py')),
            holders.LsofEntry(202, 'mem', str(self.root / 'shared.dat')),
            holders.LsofEntry(202, '4', str(self.root / 'open.log')),
        ))

    def test_root_and_paths_inside_are_holders(self):
        stdout = _field_output([
            (10, [('cwd', str(self.root) + os.sep)]),
            (20, [('txt', str(self.root / 'sub' / 'file.py'))]),
        ])
        answer, _ = self._check(stdout=stdout)
        self.assertIsInstance(answer, holders.HolderAnswer)
        self.assertEqual(answer.state, holders.STATE_HOLDERS)
        self.assertEqual(answer.pids, (10, 20))
        self.assertIsNone(answer.reason)

    def test_prefix_sibling_is_not_inside(self):
        stdout = _field_output([
            (30, [('txt', str(self.root) + '-sibling')]),
            (31, [('txt', str(self.root) + 'x')]),
        ])
        answer, _ = self._check(stdout=stdout)
        self.assertIsInstance(answer, holders.HolderAnswer)
        self.assertEqual(answer.state, holders.STATE_NONE)
        self.assertEqual(answer.pids, ())
        self.assertIsNone(answer.reason)

    def test_entry_symlink_inside_counts_without_following_it(self):
        outside = self.base / 'outside.txt'
        outside.write_text('synthetic\n', encoding='utf-8')
        link = self.root / 'inside-link'
        link.symlink_to(outside)
        stdout = _field_output([(41, [('txt', str(link))])])
        answer, _ = self._check(stdout=stdout)
        self.assertEqual(answer.state, holders.STATE_HOLDERS)
        self.assertEqual(answer.pids, (41,))

    def test_entry_symlink_outside_does_not_count(self):
        alias = self.base / 'root-alias'
        alias.symlink_to(self.root, target_is_directory=True)
        stdout = _field_output([(42, [('cwd', str(alias))])])
        answer, _ = self._check(stdout=stdout)
        self.assertEqual(answer.state, holders.STATE_NONE)
        self.assertEqual(answer.pids, ())

    def test_holder_pids_are_sorted_and_unique(self):
        stdout = _field_output([
            (9, [('cwd', str(self.root))]),
            (3, [('txt', str(self.root / 'a'))]),
            (9, [('txt', str(self.root / 'b'))]),
        ])
        answer, _ = self._check(stdout=stdout)
        self.assertEqual(answer.state, holders.STATE_HOLDERS)
        self.assertEqual(answer.pids, (3, 9))


if __name__ == '__main__':
    unittest.main()
