"""#3210 C-3210c: Python sources of a PR head merged onto main, read privately."""

import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from llmtool import merge_tree_sources, task_completion, task_completion_part3
from llmtool.errors import LLMToolError
from llmtool.merge_tree_sources import (
    MergeConflict, MergedSources, read_merged_python_sources)

GIT = '/usr/bin/git'
GIT_ENV = {
    'PATH': '/usr/bin:/bin', 'LC_ALL': 'C', 'GIT_CONFIG_NOSYSTEM': '1',
    'GIT_CONFIG_GLOBAL': '/dev/null', 'GIT_TERMINAL_PROMPT': '0',
    'GIT_AUTHOR_NAME': 'Test Author', 'GIT_AUTHOR_EMAIL': 'author@example.invalid',
    'GIT_COMMITTER_NAME': 'Test Author', 'GIT_COMMITTER_EMAIL': 'author@example.invalid',
    'GIT_AUTHOR_DATE': '2026-01-01T00:00:00Z', 'GIT_COMMITTER_DATE': '2026-01-01T00:00:00Z',
}
PKG = 'tools/llmtool/llmtool/'
A_LINES = ['VALUE_%02d = %d' % (number, number) for number in range(1, 21)]
BASE_FILES = {
    PKG + 'a.py': '\n'.join(A_LINES) + '\n',
    PKG + 'b.py': 'B = 1\n',
    PKG + 'c.py': 'C = 1\n',
    PKG + '__init__.py': '',
    'tools/llmtool/tests/__init__.py': '',
    'tools/llmtool/README.md': 'notes\n',
    'tools/llmtool/data.txt': 'data\n',
    'scripts/outside.py': 'OUTSIDE = 1\n',
    'tools/other/x.py': 'OTHER = 1\n',
    'tools/llmtool_extra/y.py': 'EXTRA = 1\n',
}


def _a_text(first=None, last=None):
    lines = list(A_LINES)
    if first is not None:
        lines[0] = first
    if last is not None:
        lines[-1] = last
    return '\n'.join(lines) + '\n'


class MergeTreeSourcesTests(unittest.TestCase):
    def setUp(self):
        self.base = Path(tempfile.mkdtemp(prefix='merge-tree-sources-test-')).resolve()
        self.addCleanup(shutil.rmtree, str(self.base), True)
        self.root = self.base / 'repo'
        self.root.mkdir()
        self._git('init', '-q')
        self._git('symbolic-ref', 'HEAD', 'refs/heads/main')
        self._commit(BASE_FILES)
        self.base_sha = self._git('rev-parse', 'HEAD')

    def _git(self, *args):
        result = subprocess.run([GIT, *args], cwd=str(self.root), env=GIT_ENV,
                                stdin=subprocess.DEVNULL, capture_output=True, check=True)
        return result.stdout.decode('utf-8').strip()

    def _commit(self, files):
        for relative, content in files.items():
            path = self.root / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(content if isinstance(content, bytes) else content.encode('utf-8'))
        self._git('add', '-A')
        self._git('commit', '-q', '-m', 'test commit')
        return self._git('rev-parse', 'HEAD')

    def _diverge(self, main_files, head_files):
        """Return (main tip, PR head) built from the base commit."""
        self._git('checkout', '-q', '-b', 'pr', self.base_sha)
        head_sha = self._commit(head_files)
        self._git('checkout', '-q', 'main')
        main_sha = self._commit(main_files)
        return main_sha, head_sha

    def _clean_pair(self, extra_head=None):
        head = {
            PKG + 'a.py': _a_text(last='VALUE_20 = 200'),
            PKG + 'b.py': 'B = 2\n',
            PKG + 'd.py': 'D = 1\n',
            'tools/llmtool/README.md': 'changed notes\n',
            'scripts/outside.py': 'OUTSIDE = 2\n',
            **(extra_head or {}),
        }
        main = {
            PKG + 'a.py': _a_text(first='VALUE_01 = 100'),
            PKG + 'c.py': "C = 'café'\n",
            PKG + 'e.py': 'E = 1\n',
        }
        return self._diverge(main, head)

    def _snapshot(self):
        state = {}
        for path in sorted(self.root.rglob('*')):
            relative = str(path.relative_to(self.root))
            if path.is_symlink():
                state[relative] = ('link', os.readlink(str(path)))
            elif path.is_file():
                state[relative] = ('file', path.read_bytes())
            else:
                state[relative] = ('dir', None)
        return state

    def _refused(self, code, main_sha, head_sha):
        with self.assertRaises(LLMToolError) as raised:
            read_merged_python_sources(str(self.root), main_sha, head_sha)
        self.assertEqual(raised.exception.completion_code, code)

    def test_clean_merge_returns_merged_text_of_both_sides(self):
        main_sha, head_sha = self._clean_pair()
        result = read_merged_python_sources(str(self.root), main_sha, head_sha)
        self.assertIsInstance(result, MergedSources)
        self.assertEqual(dict(result.sources), {
            PKG + 'a.py': _a_text(first='VALUE_01 = 100', last='VALUE_20 = 200'),
            PKG + 'b.py': 'B = 2\n',
            PKG + 'c.py': "C = 'café'\n",
            PKG + 'd.py': 'D = 1\n',
            PKG + 'e.py': 'E = 1\n',
            PKG + '__init__.py': '',
            'tools/llmtool/tests/__init__.py': '',
        })

    def test_non_python_and_outside_files_are_left_out(self):
        main_sha, head_sha = self._clean_pair()
        paths = set(read_merged_python_sources(str(self.root), main_sha, head_sha).sources)
        for left_out in ('tools/llmtool/README.md', 'tools/llmtool/data.txt',
                         'scripts/outside.py', 'tools/other/x.py',
                         'tools/llmtool_extra/y.py'):
            with self.subTest(path=left_out):
                self.assertNotIn(left_out, paths)

    def test_files_come_from_the_merged_tree_not_a_checkout(self):
        main_sha, head_sha = self._clean_pair()
        result = read_merged_python_sources(str(self.root), main_sha, head_sha)
        # The worktree is at main: the head-only file exists only in the tree.
        self.assertFalse((self.root / PKG / 'd.py').exists())
        self.assertIn(PKG + 'd.py', result.sources)
        (self.root / PKG / 'b.py').write_text('B = 99\n', encoding='utf-8')
        again = read_merged_python_sources(str(self.root), main_sha, head_sha)
        self.assertEqual(again.sources[PKG + 'b.py'], 'B = 2\n')

    def test_output_order_is_deterministic(self):
        main_sha, head_sha = self._clean_pair()
        first = read_merged_python_sources(str(self.root), main_sha, head_sha)
        second = read_merged_python_sources(str(self.root), main_sha, head_sha)
        self.assertEqual(list(first.sources), sorted(first.sources))
        self.assertEqual(list(first.sources), list(second.sources))
        self.assertEqual(first, second)

    def test_conflict_returns_conflict_paths(self):
        main_sha, head_sha = self._diverge(
            {PKG + 'a.py': _a_text(first='VALUE_01 = 100'),
             PKG + 'b.py': 'B = 3\n', 'scripts/outside.py': 'OUTSIDE = 3\n'},
            {PKG + 'a.py': _a_text(first='VALUE_01 = 111'),
             PKG + 'b.py': 'B = 2\n', 'scripts/outside.py': 'OUTSIDE = 2\n'})
        result = read_merged_python_sources(str(self.root), main_sha, head_sha)
        self.assertIsInstance(result, MergeConflict)
        # Conflict paths are sorted as plain strings, so 'scripts/' precedes 'tools/'.
        self.assertEqual(result.paths, ('scripts/outside.py', PKG + 'a.py', PKG + 'b.py'))

    def test_size_limits_are_refused(self):
        main_sha, head_sha = self._clean_pair()
        before = self._snapshot()
        limits = {'MAX_FILE_BYTES': 8, 'MAX_TOTAL_BYTES': 40, 'MAX_FILES': 3}
        for name, value in limits.items():
            with self.subTest(limit=name):
                with patch.object(merge_tree_sources, name, value):
                    self._refused(merge_tree_sources.LIMIT_EXCEEDED, main_sha, head_sha)
        self.assertEqual(self._snapshot(), before)
        # Control: the real limits admit the same input.
        self.assertIsInstance(
            read_merged_python_sources(str(self.root), main_sha, head_sha), MergedSources)

    def test_limits_are_named_positive_constants(self):
        for name in ('MAX_FILES', 'MAX_FILE_BYTES', 'MAX_TOTAL_BYTES'):
            with self.subTest(limit=name):
                self.assertGreater(getattr(merge_tree_sources, name), 0)
        self.assertLessEqual(merge_tree_sources.MAX_FILE_BYTES,
                             merge_tree_sources.MAX_TOTAL_BYTES)

    def test_limits_admit_the_size_of_the_real_tree(self):
        # Measured at the reviewed HEAD: 1,062 files, 20,700,971 bytes, largest 699,393.
        self.assertGreaterEqual(merge_tree_sources.MAX_FILES, 2 * 1062)
        self.assertGreaterEqual(merge_tree_sources.MAX_FILE_BYTES, 2 * 699393)
        self.assertGreaterEqual(merge_tree_sources.MAX_TOTAL_BYTES, 2 * 20700971)

    def test_a_repository_sized_tree_is_read_completely(self):
        count, per_file = 1100, 20 * 1024
        files = {PKG + 'bulk_%04d.py' % number:
                 'DATA_%04d = "%s"\n' % (number, 'x' * per_file)
                 for number in range(count)}
        files[PKG + 'big.py'] = 'BIG = "%s"\n' % ('y' * 700000)
        main_sha, head_sha = self._clean_pair(files)
        total = sum(len(text.encode('utf-8')) for text in files.values())
        self.assertGreater(total, 20 * 1024 * 1024)
        result = read_merged_python_sources(str(self.root), main_sha, head_sha)
        self.assertIsInstance(result, MergedSources)
        for path, text in files.items():
            self.assertEqual(result.sources[path], text)
        self.assertEqual(list(result.sources), sorted(result.sources))

    def test_non_utf8_python_file_is_refused(self):
        main_sha, head_sha = self._clean_pair({PKG + 'bad.py': b'\xff\xfe\x00 not text\n'})
        self._refused(merge_tree_sources.SOURCE_INVALID, main_sha, head_sha)

    def test_symlink_named_as_python_file_is_refused(self):
        self._git('checkout', '-q', '-b', 'pr', self.base_sha)
        os.symlink('a.py', str(self.root / PKG / 'link.py'))
        self._git('add', '-A')
        self._git('commit', '-q', '-m', 'link')
        head_sha = self._git('rev-parse', 'HEAD')
        self._git('checkout', '-q', 'main')
        main_sha = self._commit({PKG + 'c.py': 'C = 2\n'})
        self._refused(merge_tree_sources.SOURCE_INVALID, main_sha, head_sha)

    def test_bad_sha_is_refused_before_any_git_command(self):
        main_sha, head_sha = self._clean_pair()
        bad = (None, 7, b'a' * 40, '', 'abc', 'A' * 40, 'g' * 40, head_sha + '0',
               head_sha + '\n', '-' + head_sha[1:])
        with patch.object(task_completion, '_git') as git:
            for value in bad:
                for position in (0, 1):
                    pair = [main_sha, head_sha]
                    pair[position] = value
                    with self.subTest(value=value, position=position):
                        self._refused(merge_tree_sources.SHA_INVALID, *pair)
        git.assert_not_called()

    def test_git_failures_are_refused(self):
        main_sha, head_sha = self._clean_pair()
        before = self._snapshot()
        self._refused(merge_tree_sources.GIT_FAILED, main_sha, '1' * 40)
        self._refused(merge_tree_sources.GIT_FAILED, '1' * 40, head_sha)
        with self.assertRaises(LLMToolError) as raised:
            read_merged_python_sources(str(self.base / 'missing'), main_sha, head_sha)
        self.assertEqual(raised.exception.completion_code, merge_tree_sources.GIT_FAILED)
        with patch.object(task_completion, '_TIMEOUT', 0):
            self._refused(merge_tree_sources.GIT_FAILED, main_sha, head_sha)
        with patch.object(task_completion.subprocess, 'Popen',
                          side_effect=OSError('no git')):
            self._refused(merge_tree_sources.GIT_FAILED, main_sha, head_sha)
        with patch.object(task_completion_part3, 'tempfile') as module:
            module.TemporaryDirectory.side_effect = OSError('no temporary directory')
            self._refused(merge_tree_sources.GIT_FAILED, main_sha, head_sha)
        self.assertEqual(self._snapshot(), before)

    def test_git_output_that_does_not_match_the_listing_is_refused(self):
        main_sha, head_sha = self._clean_pair()
        real_git = task_completion._git

        def short_show(root, args, **options):
            data = real_git(root, args, **options)
            return data[:-1] if args[0] == 'show' else data

        with patch.object(task_completion, '_git', short_show):
            self._refused(merge_tree_sources.GIT_FAILED, main_sha, head_sha)

    def test_repository_is_byte_identical_after_every_outcome(self):
        main_sha, head_sha = self._clean_pair()
        conflict_main = self._commit({PKG + 'a.py': _a_text(first='VALUE_01 = 5')})
        self._git('checkout', '-q', 'pr')
        conflict_head = self._commit({PKG + 'a.py': _a_text(first='VALUE_01 = 6')})
        self._git('checkout', '-q', 'main')
        before = self._snapshot()
        self.assertIsInstance(
            read_merged_python_sources(str(self.root), main_sha, head_sha), MergedSources)
        self.assertIsInstance(
            read_merged_python_sources(str(self.root), conflict_main, conflict_head),
            MergeConflict)
        with patch.object(merge_tree_sources, 'MAX_FILES', 1):
            self._refused(merge_tree_sources.LIMIT_EXCEEDED, main_sha, head_sha)
        self._refused(merge_tree_sources.GIT_FAILED, main_sha, '1' * 40)
        self.assertEqual(self._snapshot(), before)
        self.assertEqual(self._git('rev-parse', 'HEAD'), conflict_main)
        self.assertEqual(self._git('status', '--porcelain'), '')

    def test_private_merge_objects_do_not_reach_the_repository(self):
        main_sha, head_sha = self._clean_pair()
        # The merged a.py blob exists only in the private repository.
        merged_blob = subprocess.run(
            [GIT, 'hash-object', '--stdin'], cwd=str(self.root), env=GIT_ENV,
            input=_a_text(first='VALUE_01 = 100', last='VALUE_20 = 200').encode('utf-8'),
            capture_output=True, check=True).stdout.decode('ascii').strip()
        probe = ['cat-file', '-e', merged_blob]
        absent = subprocess.run([GIT, *probe], cwd=str(self.root), env=GIT_ENV,
                                capture_output=True)
        self.assertNotEqual(absent.returncode, 0)
        read_merged_python_sources(str(self.root), main_sha, head_sha)
        present = subprocess.run([GIT, *probe], cwd=str(self.root), env=GIT_ENV,
                                 capture_output=True)
        self.assertNotEqual(present.returncode, 0)

    def test_hostile_merge_driver_config_is_not_honoured(self):
        marker = self.base / 'merge-driver-ran'
        self._git('config', 'merge.z.driver', 'touch ' + str(marker) + ' && cp %B %A')
        self._git('config', 'merge.default', 'z')
        main_sha, head_sha = self._clean_pair()
        result = read_merged_python_sources(str(self.root), main_sha, head_sha)
        self.assertFalse(marker.exists())
        self.assertEqual(result.sources[PKG + 'a.py'],
                         _a_text(first='VALUE_01 = 100', last='VALUE_20 = 200'))

    def test_few_git_commands_whatever_the_file_count(self):
        real_git = task_completion._git
        main_sha, head_sha = self._clean_pair()
        many = {PKG + 'gen_%03d.py' % number: 'GEN = %d\n' % number for number in range(60)}
        self._git('checkout', '-q', 'pr')
        many_head = self._commit(many)
        self._git('checkout', '-q', 'main')
        for name, heads in (('few', head_sha), ('many', many_head)):
            commands = []

            def counted(root, args, **options):
                commands.append(args[0])
                return real_git(root, args, **options)

            with self.subTest(files=name):
                with patch.object(task_completion, '_git', counted):
                    result = read_merged_python_sources(str(self.root), main_sha, heads)
                self.assertIsInstance(result, MergedSources)
                self.assertEqual(commands, ['rev-parse', 'merge-tree', 'ls-tree', 'show'])
        self.assertGreaterEqual(len(result.sources), 60)

    def test_conflict_needs_only_the_merge_command(self):
        real_git = task_completion._git
        commands = []

        def counted(root, args, **options):
            commands.append(args[0])
            return real_git(root, args, **options)

        main_sha, head_sha = self._diverge(
            {PKG + 'b.py': 'B = 3\n'}, {PKG + 'b.py': 'B = 2\n'})
        with patch.object(task_completion, '_git', counted):
            result = read_merged_python_sources(str(self.root), main_sha, head_sha)
        self.assertIsInstance(result, MergeConflict)
        self.assertEqual(commands, ['rev-parse', 'merge-tree'])

    def test_private_repository_setup_is_isolated_and_deleted(self):
        main_sha, head_sha = self._clean_pair()
        before = self._snapshot()
        with task_completion_part3._private_git_repository(str(self.root)) as run:
            private = Path(run(('rev-parse', '--absolute-git-dir'),
                               limit=4096).decode('utf-8').strip())
            self.assertNotEqual(private, self.root / '.git')
            self.assertEqual({entry.name for entry in private.iterdir()},
                             {'HEAD', 'config', 'objects', 'refs'})
            self.assertEqual((private / 'config').read_text(encoding='ascii'),
                             '[core]\n\trepositoryformatversion = 0\n\tbare = true\n')
            with self.assertRaises(LLMToolError):
                run(('rev-parse', '--verify', 'HEAD'), limit=4096)
            run(('merge-tree', '--write-tree', '--name-only', '--no-messages', '-z',
                 main_sha, head_sha), limit=4096, allow_exit_1=True)
            self.assertFalse((private / 'index').exists())
            self.assertTrue(any((private / 'objects').iterdir()))
        self.assertFalse(private.exists())
        self.assertEqual(self._snapshot(), before)

    def test_private_merge_read_still_stops_as_git_inspection_failed(self):
        with patch.object(task_completion_part3.tempfile, 'TemporaryDirectory',
                          side_effect=OSError('no temporary directory')):
            with self.assertRaises(LLMToolError) as raised:
                task_completion._private_merge_read(
                    str(self.root), ('rev-parse', '--git-dir'), limit=4096)
        self.assertEqual(raised.exception.completion_code, 'GIT_INSPECTION_FAILED')


if __name__ == '__main__':
    unittest.main()
