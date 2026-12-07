"""A head brought up to date with main is compared with the main it merged.

``task update-branch`` gives a PR a merge commit whose second parent is main.
Compared with the registered base, the head also held every main change since
then, so the pinned search pinned the tests of other merged work: 833 modules
for PR #3719, more than one exact-head run can hold.
"""

import os
import subprocess
import tempfile
import unittest

from llmtool import remote_test, task_advance

_SRC = 'tools/llmtool/llmtool/'
_TESTS = 'tools/llmtool/tests/'


class PinnedMergedMainTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = os.path.join(os.path.realpath(self.temp.name), 'repo')
        os.mkdir(self.root, 0o700)
        self._git('init', '-b', 'main')
        self._git('config', 'user.name', 'Pinned Fixture')
        self._git('config', 'user.email', 'pinned@example.invalid')
        self._commit('base', {
            _SRC + 'alpha_merged.py': 'def task_side():\n    return 1\n',
            _SRC + 'beta_merged.py': 'def main_side():\n    return 1\n',
            _TESTS + 'test_alpha_merged.py':
                'from llmtool.alpha_merged import task_side\ntask_side()\n',
            _TESTS + 'test_beta_merged.py':
                'from llmtool.beta_merged import main_side\nmain_side()\n',
        })
        self.base = self._git('rev-parse', 'HEAD')
        self._git('checkout', '-q', '-b', 'task')
        self._commit('task', {_SRC + 'alpha_merged.py': 'def task_side():\n    return 2\n'})
        self.profile = remote_test._remote_test_profile()
        self.assertIsNotNone(self.profile)

    def _git(self, *args):
        return subprocess.check_output(
            ['/usr/bin/git', '-c', 'commit.gpgSign=false',
             '-c', 'core.hooksPath=/dev/null', *args],
            cwd=self.root, text=True, stderr=subprocess.DEVNULL).strip()

    def _commit(self, message, files):
        for path, text in files.items():
            target = os.path.join(self.root, path)
            os.makedirs(os.path.dirname(target), mode=0o700, exist_ok=True)
            with open(target, 'w', encoding='utf-8') as stream:
                stream.write(text)
        self._git('add', '.')
        self._git('commit', '-q', '-m', message)

    def _other_change(self, branch):
        self._git('checkout', '-q', branch)
        self._commit('other', {_SRC + 'beta_merged.py': 'def main_side():\n    return 2\n'})
        self._git('checkout', '-q', 'task')
        self._git('merge', '-q', '--no-ff', '--no-edit', branch)
        return self._git('rev-parse', 'HEAD')

    def _pinned(self, head):
        return task_advance._pinned_test_modules_for_repo(
            self.root, self.base, head, profile=self.profile)

    def test_main_merged_into_the_head_is_not_pinned(self):
        head = self._other_change('main')
        self.assertEqual(self._pinned(head), (('test_alpha_merged',), None))

    def test_a_merged_branch_main_does_not_hold_is_still_compared(self):
        self._git('branch', 'side', self.base)
        head = self._other_change('side')
        self.assertEqual(self._pinned(head),
                         (('test_alpha_merged', 'test_beta_merged'), None))

    def test_a_head_without_a_merge_keeps_the_registered_base(self):
        head = self._git('rev-parse', 'HEAD')
        self.assertEqual(self._pinned(head), (('test_alpha_merged',), None))


if __name__ == '__main__':
    unittest.main()
