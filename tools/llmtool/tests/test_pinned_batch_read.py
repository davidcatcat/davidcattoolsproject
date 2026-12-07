"""The pinned-test search reads the head's test files with one git process.

Reading one test file per git process took longer than the whole search
deadline on a repository with several hundred test modules, so every Task that
changed a production definition stopped with PINNED_TESTS_INCOMPLETE.
"""

import os
import subprocess
import tempfile
import unittest
from types import SimpleNamespace
from unittest import mock

from llmtool import remote_test, task_advance

_TEST_DIR = 'tools/llmtool/tests'
_MODULE = 'tools/llmtool/llmtool/alpha_batch_read.py'
_FILE_COUNT = 40


class PinnedBatchReadTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = os.path.join(os.path.realpath(self.temp.name), 'repo')
        os.mkdir(self.root, 0o700)
        self._git('init', '-b', 'main')
        self._git('config', 'user.name', 'Pinned Fixture')
        self._git('config', 'user.email', 'pinned@example.invalid')
        files = {_MODULE: 'def changed_function():\n    return 1\n'}
        for index in range(_FILE_COUNT):
            files[f'{_TEST_DIR}/test_batch_read_other_{index:02d}.py'] = (
                f'VALUE_{index} = {index}\n')
        files[f'{_TEST_DIR}/test_batch_read_pin_a.py'] = (
            'from llmtool.alpha_batch_read import changed_function\n')
        files[f'{_TEST_DIR}/test_batch_read_pin_b.py'] = (
            'import llmtool.alpha_batch_read as alpha\n'
            'alpha.changed_function()\n# café\n')
        self._write(files)
        self._git('add', '.')
        self._git('commit', '-m', 'base')
        self.base = self._git('rev-parse', 'HEAD')
        self._write({_MODULE: 'def changed_function():\n    return 2\n'})
        self._git('add', '.')
        self._git('commit', '-m', 'result')
        self.head = self._git('rev-parse', 'HEAD')
        self.profile = remote_test._remote_test_profile()
        self.assertIsNotNone(self.profile)

    def _git(self, *args):
        return subprocess.check_output(
            ['/usr/bin/git', '-c', 'commit.gpgSign=false',
             '-c', 'core.hooksPath=/dev/null', *args],
            cwd=self.root, text=True, stderr=subprocess.DEVNULL).strip()

    def _write(self, files):
        for path, text in files.items():
            target = os.path.join(self.root, path)
            os.makedirs(os.path.dirname(target), mode=0o700, exist_ok=True)
            with open(target, 'w', encoding='utf-8') as stream:
                stream.write(text)

    def _search(self, *, batch_answer=None):
        real_run = subprocess.run
        calls = []

        def run(command, *args, **kwargs):
            calls.append(list(command))
            if batch_answer is not None and '--batch' in command:
                return batch_answer
            return real_run(command, *args, **kwargs)

        with mock.patch.object(task_advance.subprocess, 'run', side_effect=run):
            answer = task_advance._pinned_test_modules_for_repo(
                self.root, self.base, self.head, profile=self.profile)
        return answer, calls

    PINNED = ('test_batch_read_pin_a', 'test_batch_read_pin_b')

    def test_test_files_are_read_by_one_process(self):
        answer, calls = self._search()
        self.assertEqual(answer, (self.PINNED, None))
        self.assertEqual(sum('--batch' in command for command in calls), 1)
        test_reads = [command for command in calls
                      if 'show' in command and f':{_TEST_DIR}/' in command[-1]]
        self.assertEqual(test_reads, [])
        # The process count does not grow with the number of test files.
        self.assertLess(len(calls), _FILE_COUNT // 2)

    def test_refused_batch_falls_back_to_reading_each_file(self):
        refused = SimpleNamespace(returncode=1, stdout=b'')
        answer, calls = self._search(batch_answer=refused)
        self.assertEqual(answer, (self.PINNED, None))
        self.assertEqual(sum('--batch' in command for command in calls), 1)
        self.assertGreaterEqual(
            sum('show' in command and f':{_TEST_DIR}/' in command[-1]
                for command in calls), _FILE_COUNT + 2)

    def test_malformed_batch_answers_fall_back(self):
        for stdout in (b'', b'garbage\n', b'0' * 40 + b' blob 3\nabc',
                       b'0' * 40 + b' missing\n', None):
            with self.subTest(stdout=stdout):
                answer, calls = self._search(
                    batch_answer=SimpleNamespace(returncode=0, stdout=stdout))
                self.assertEqual(answer, (self.PINNED, None))

    def test_batch_that_raises_falls_back(self):
        real_run = subprocess.run

        def run(command, *args, **kwargs):
            if '--batch' in command:
                raise OSError('no batch')
            return real_run(command, *args, **kwargs)

        with mock.patch.object(task_advance.subprocess, 'run', side_effect=run):
            answer = task_advance._pinned_test_modules_for_repo(
                self.root, self.base, self.head, profile=self.profile)
        self.assertEqual(answer, (self.PINNED, None))


if __name__ == '__main__':
    unittest.main()
