"""Tests for the dedicated unclean D6 tree refusal code (#4353).

All values are synthetic and each case builds a temporary repository.
"""

import json
import stat
import subprocess
import tempfile
import unittest
from pathlib import Path

from llmtool import task_completion
from llmtool.errors import LLMToolError


class D6TreeNotCleanCodeTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name).resolve() / 'executor'
        self.root.mkdir(mode=0o700)
        self._git('init', '-b', 'feat/executor')
        self._git('config', 'user.name', 'Executor')
        self._git('config', 'user.email', 'executor@example.invalid')
        (self.root / 'tracked.txt').write_text('source\n')
        self._git('add', 'tracked.txt')
        self._git('commit', '-m', 'source')
        self.source_sha = self._git('rev-parse', 'HEAD')
        self.common = str(self.root / '.git')
        (Path(self.common) / 'llmtool-worktrees').mkdir(mode=0o700)
        self.task_id = 'executor-task'
        self._write_registration(base_sha=self.source_sha,
                                 head_sha=self.source_sha)

    def _git(self, *args):
        return subprocess.check_output(
            ['/usr/bin/git', *args], cwd=self.root,
            stderr=subprocess.DEVNULL, text=True).strip()

    def _write_registration(self, *, base_sha, head_sha,
                            branch='feat/executor'):
        self.root.chmod(0o700)
        info = self.root.stat()
        value = {
            'schema_version': 1,
            'task_id': self.task_id,
            'trusted_agent_id': 'executor-agent',
            'session_ref': 'Executor D6 session',
            'root_realpath': str(self.root),
            'physical_identity': {
                'device': info.st_dev,
                'inode': info.st_ino,
                'uid': info.st_uid,
                'mode': oct(stat.S_IMODE(info.st_mode)),
            },
            'git_common_dir': self.common,
            'branch': branch,
            'base_sha': base_sha,
            'head_sha': head_sha,
            'state': 'ACTIVE',
            'lock_state': 'LOCKED',
        }
        path = (Path(self.common) / 'llmtool-worktrees' /
                (self.task_id + '.json'))
        path.write_text(json.dumps(value))
        path.chmod(0o600)
        return path

    def _assert_binding_code(self, code):
        with self.assertRaises(LLMToolError) as rejected:
            task_completion.bind_executor_task(
                self.task_id, expected_common_dir=self.common,
                root=str(self.root))
        self.assertEqual(rejected.exception.completion_code, code)

    def test_right_binding_with_dirty_tracked_file_uses_tree_not_clean(self):
        (self.root / 'tracked.txt').write_text('source\nuncommitted change\n')
        self._assert_binding_code('D6_TREE_NOT_CLEAN')

    def test_right_binding_with_untracked_file_uses_tree_not_clean(self):
        (self.root / 'untracked.txt').write_text('new file\n')
        self._assert_binding_code('D6_TREE_NOT_CLEAN')

    def test_unclean_tree_with_wrong_commit_uses_binding_mismatch(self):
        (self.root / 'tracked.txt').write_text('source\nuncommitted change\n')
        self._write_registration(base_sha=self.source_sha,
                                 head_sha='f' * 40)
        self._assert_binding_code('D6_SOURCE_BINDING_MISMATCH')

    def test_unclean_tree_with_unrelated_source_uses_binding_mismatch(self):
        (self.root / 'tracked.txt').write_text('source\nuncommitted change\n')
        foreign = self._git(
            'commit-tree', self._git('rev-parse', 'HEAD^{tree}'),
            '-m', 'unrelated base')
        self._write_registration(base_sha=foreign, head_sha=self.source_sha)
        self._assert_binding_code('D6_SOURCE_BINDING_MISMATCH')


if __name__ == '__main__':
    unittest.main()
