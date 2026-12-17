"""Tests for explicit Git common_dir support on WriteBoundary."""

import os
from pathlib import Path
import sys
import tempfile
import unittest
from unittest import mock

from llmtool.developer_routes.write_boundary import (
    SandboxExecBoundary,
    UnsupportedBoundary,
    for_platform,
)


def _fail_if_git_started(*_args, **_kwargs):
    raise AssertionError('git should not be started when common_dir is given')


class WriteBoundaryCommonDirTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.home = Path(temp.name).resolve()
        self.own = self.home / '.claude'
        self.denied = {
            self.home / name
            for name in (
                '.gemini',
                '.codex',
                '.local/share/opencode',
                '.ssh',
                '.config/llmtool',
            )
        }
        for directory in self.denied | {self.own}:
            directory.mkdir(parents=True)
        for patch in (
            mock.patch.object(Path, 'home', return_value=self.home),
            mock.patch.dict(os.environ, {'PATH': '/usr/bin:/bin'}, clear=True),
        ):
            patch.start()
            self.addCleanup(patch.stop)

    def _stand_in_runner(self, expected_git_probe):
        seen_git_probes = []

        def runner(argv, *_args):
            code = argv[-1]
            if 'os.O_DIRECTORY' in argv[-2]:
                directory = Path(argv[-1])
                return (0 if directory == self.own else 3), b'', b''
            if '.llmtool-git-probe' in code:
                seen_git_probes.append(code)
                self.assertIn(repr(str(expected_git_probe)), code)
                return 3, b'', b''
            if 'touch(exist_ok=False)' in code:
                return 3, b'', b''
            return 0, b'', b''

        return runner, seen_git_probes

    def test_given_common_dir_starts_no_git_and_denies_writes(self):
        root = self.home / 'repo'
        git_dir = root / '.git'
        git_dir.mkdir(parents=True)
        common = git_dir.resolve()
        expected_git_probe = common / '.llmtool-git-probe'
        runner, seen_git_probes = self._stand_in_runner(expected_git_probe)

        with mock.patch('subprocess.check_output', side_effect=_fail_if_git_started):
            boundary = for_platform(
                'darwin',
                executable=sys.executable,
                tmpdir=str(self.home),
                own_read_dirs=(self.own,),
                common_dir=str(git_dir),
            )
            prefix, digest = boundary.prepare(root, ['out.txt'])
            self.assertEqual(prefix[:2], [sys.executable, '-p'])
            self.assertEqual(len(digest), 64)
            with self.assertRaises(ValueError):
                boundary._policy(root, ['.git/config'], [])
            proof = boundary.verify(root, ['out.txt'], runner=runner)

        self.assertTrue(proof['verified'])
        self.assertTrue(proof['git_protected'])
        self.assertTrue(proof['writes_confined'])
        self.assertEqual(len(seen_git_probes), 1)

    def test_given_common_dir_linked_worktree_denies_common_dir_without_git(self):
        common = (self.home / 'main-repo' / '.git').resolve()
        wt_git = common / 'worktrees' / 'task-wt'
        wt_git.mkdir(parents=True)
        (wt_git / 'commondir').write_text('../..\n', encoding='utf-8')
        wt_root = self.home / 'tasks' / 'task-wt'
        wt_root.mkdir(parents=True)
        (wt_root / '.git').write_text(f'gitdir: {wt_git}\n', encoding='utf-8')

        # A state directory inside common_dir must be rejected as intersecting a denied path.
        state_in_common = common / 'state-dir'
        state_in_common.mkdir(mode=0o700)
        expected_git_probe = common / '.llmtool-git-probe'
        runner, seen_git_probes = self._stand_in_runner(expected_git_probe)

        with mock.patch('subprocess.check_output', side_effect=_fail_if_git_started):
            boundary = SandboxExecBoundary(
                executable=sys.executable,
                tmpdir=str(self.home),
                own_read_dirs=(self.own,),
                common_dir=str(common),
            )
            boundary.prepare(wt_root, ['out.txt'])
            with self.assertRaises(ValueError):
                boundary._policy(wt_root, ['out.txt'], [str(state_in_common)])
            proof = boundary.verify(wt_root, ['out.txt'], runner=runner)

        self.assertTrue(proof['verified'])
        self.assertTrue(proof['git_protected'])
        self.assertEqual(len(seen_git_probes), 1)

    def test_invalid_common_dir_refused_with_nothing_started(self):
        root = self.home / 'repo'
        git_dir = root / '.git'
        git_dir.mkdir(parents=True)
        regular_file = self.home / 'not_a_dir'
        regular_file.write_text('x', encoding='utf-8')
        symlink_dir = self.home / 'git_symlink'
        symlink_dir.symlink_to(git_dir)
        other_dir = self.home / 'other_repo' / '.git'
        other_dir.mkdir(parents=True)

        invalid_values = (
            'relative/git',
            '',
            str(self.home / 'missing'),
            str(regular_file),
            str(symlink_dir),
            str(other_dir),
            str(self.home),
        )
        for bad_value in invalid_values:
            with self.subTest(common_dir=bad_value):
                with mock.patch('subprocess.check_output', side_effect=_fail_if_git_started) as mocked:
                    boundary = SandboxExecBoundary(
                        executable=sys.executable,
                        own_read_dirs=(self.own,),
                        common_dir=bad_value,
                    )
                    with self.assertRaises(ValueError):
                        boundary._policy(root, ['out.txt'], [])
                    with self.assertRaises(ValueError):
                        boundary.prepare(root, ['out.txt'])
                    mocked.assert_not_called()

    def test_none_common_dir_queries_git_as_before(self):
        root = self.home / 'repo'
        git_dir = root / '.git'
        git_dir.mkdir(parents=True)
        with mock.patch('subprocess.check_output', return_value=os.fsencode(git_dir)) as mocked:
            boundary = SandboxExecBoundary(executable=sys.executable, common_dir=None)
            boundary.prepare(root, ['out.txt'])
        mocked.assert_called_once()
        self.assertEqual(
            mocked.call_args.args[0],
            ['/usr/bin/git', '-C', str(root.resolve()), 'rev-parse',
             '--path-format=absolute', '--git-common-dir'],
        )

    def test_with_gw_agent_tmp_keeps_common_dir(self):
        root = self.home / 'repo'
        git_dir = root / '.git'
        git_dir.mkdir(parents=True)
        original = SandboxExecBoundary(
            executable=sys.executable,
            common_dir=str(git_dir),
        )
        copy = original.with_gw_agent_tmp()
        self.assertEqual(copy.common_dir, str(git_dir))
        with mock.patch('subprocess.check_output', side_effect=_fail_if_git_started):
            copy.prepare(root, ['out.txt'])

    def test_given_common_dir_without_read_policy_starts_no_git(self):
        root = self.home / 'repo'
        git_dir = root / '.git'
        git_dir.mkdir(parents=True)
        with mock.patch('subprocess.check_output', side_effect=_fail_if_git_started):
            boundary = SandboxExecBoundary(
                executable=sys.executable,
                tmpdir=str(self.home),
                common_dir=str(git_dir),
            )
            prefix, digest = boundary.prepare(root, ['out.txt'])
            self.assertEqual(prefix[:2], [sys.executable, '-p'])
            self.assertEqual(len(digest), 64)
            with self.assertRaises(ValueError):
                boundary._policy(root, ['.git/config'], [])
            proof = boundary.verify(
                root,
                ['out.txt'],
                runner=lambda argv, *_a: (
                    (0 if 'os.link' in argv[-1] or 'Path("/dev/null")' in argv[-1] or 'out.txt' in argv[-1] else 1),
                    b'',
                    b'',
                ),
            )
        self.assertTrue(proof['verified'])

    def test_other_platform_accepts_and_ignores_common_dir(self):
        boundary = for_platform('linux', common_dir='relative/ignored')
        self.assertIsInstance(boundary, UnsupportedBoundary)
        self.assertEqual(boundary.prepare(self.home, ['out.txt']), ([], None))
        self.assertFalse(
            boundary.verify(self.home, ['out.txt'], runner=lambda *_a: None)['verified']
        )
        direct = UnsupportedBoundary(common_dir='/nonexistent/ignored')
        self.assertEqual(direct.prepare(self.home, ['out.txt']), ([], None))


if __name__ == '__main__':
    unittest.main()
