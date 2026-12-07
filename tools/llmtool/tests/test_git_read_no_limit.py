"""A Git read has no time limit by default (Owner decision 2026-12-06).

The former fixed 10 second limit made a slow read on a loaded machine fail as a
snapshot refusal. A numeric value still limits the read, so the existing
timeout tests keep their meaning.
"""

import itertools
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch

from llmtool import task_completion
from llmtool.errors import LLMToolError

GIT = '/usr/bin/git'
GIT_ENV = {'PATH': '/usr/bin:/bin', 'LC_ALL': 'C', 'GIT_CONFIG_NOSYSTEM': '1',
           'GIT_CONFIG_GLOBAL': '/dev/null'}


class GitReadNoLimitTests(unittest.TestCase):
    def setUp(self):
        self.base = Path(tempfile.mkdtemp(prefix='git-read-no-limit-test-')).resolve()
        self.addCleanup(shutil.rmtree, str(self.base), True)
        self.root = self.base / 'repo'
        self.root.mkdir()
        subprocess.run([GIT, 'init', '-q'], cwd=str(self.root), env=GIT_ENV,
                       stdin=subprocess.DEVNULL, capture_output=True, check=True)

    def _read(self):
        return task_completion._git(
            str(self.root), ('rev-parse', '--is-inside-work-tree'), limit=4096)

    def _slow_clock(self):
        """A clock on which every look is 1000 seconds after the one before."""
        ticks = itertools.count(0, 1000)
        return patch.object(task_completion.time, 'monotonic',
                            side_effect=lambda: next(ticks))

    def test_default_is_no_limit(self):
        self.assertIsNone(task_completion._TIMEOUT)

    def test_read_succeeds_without_a_limit(self):
        self.assertEqual(self._read().strip(), b'true')

    def test_slow_read_succeeds_without_a_limit(self):
        with self._slow_clock():
            self.assertEqual(self._read().strip(), b'true')

    def test_slow_read_times_out_with_a_numeric_limit(self):
        with patch.object(task_completion, '_TIMEOUT', 10), self._slow_clock():
            with self.assertRaises(LLMToolError) as raised:
                self._read()
        self.assertEqual(raised.exception.completion_code, 'GIT_INSPECTION_TIMEOUT')

    def test_zero_limit_still_times_out(self):
        with patch.object(task_completion, '_TIMEOUT', 0):
            with self.assertRaises(LLMToolError) as raised:
                self._read()
        self.assertEqual(raised.exception.completion_code, 'GIT_INSPECTION_TIMEOUT')


if __name__ == '__main__':
    unittest.main()
