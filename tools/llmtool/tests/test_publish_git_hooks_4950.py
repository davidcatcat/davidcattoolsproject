"""#4950: the publish Git runner starts no hook and no file watcher program.

A small repository of its own has executable commit and push hooks and a
configured file watcher program. Each program writes a marker file if it is
started. The publish runner commits and pushes to a local bare repository;
both commands succeed and none of the markers appears.
"""

import os
from pathlib import Path
import shlex
import subprocess
import tempfile
import unittest
from unittest import mock

from llmtool import task_advance


def _script(path, marker):
    path.write_text(
        '#!/bin/sh\nprintf started > ' + shlex.quote(str(marker)) + '\n',
        encoding='utf-8')
    path.chmod(0o755)


class PublishGitHooksTests(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.tmp = Path(self._tmp.name)
        self.repo = self.tmp / 'repo'
        self.bare = self.tmp / 'remote.git'
        self.repo.mkdir()
        self.git('init', '-q', cwd=self.repo)
        self.git('config', 'user.name', 'Publish Runner Test', cwd=self.repo)
        self.git('config', 'user.email', 'runner@example.invalid', cwd=self.repo)
        (self.repo / 'file.txt').write_text('one\n', encoding='utf-8')
        self.git('add', '--', 'file.txt', cwd=self.repo)
        self.git('commit', '-q', '-m', 'initial', cwd=self.repo)
        self.git('init', '-q', '--bare', self.bare)

        (self.repo / 'file.txt').write_text('one\ntwo\n', encoding='utf-8')
        self.git('add', '--', 'file.txt', cwd=self.repo)

        self.commit_marker = self.tmp / 'commit-hook-started'
        self.push_marker = self.tmp / 'push-hook-started'
        self.watcher_marker = self.tmp / 'watcher-started'
        hooks = self.repo / '.git' / 'hooks'
        _script(hooks / 'pre-commit', self.commit_marker)
        _script(hooks / 'pre-push', self.push_marker)
        watcher = self.tmp / 'watcher.sh'
        _script(watcher, self.watcher_marker)
        self.git('config', 'core.fsmonitor', str(watcher), cwd=self.repo)

    def git(self, *args, cwd=None):
        return subprocess.run(
            ['git', *args], cwd=str(cwd or self.repo), check=True,
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
            stderr=subprocess.PIPE).stdout

    def test_commit_and_push_start_no_hook_or_watcher_program(self):
        committed = task_advance._publish_run_git(
            str(self.repo), ['commit', '-q', '-m', 'publish change'])
        self.assertEqual(committed.returncode, 0)
        self.assertFalse(self.commit_marker.exists())
        self.assertFalse(self.watcher_marker.exists())

        home = self.tmp / 'home'
        home.mkdir()
        env = {
            'PATH': os.environ.get('PATH', '/usr/bin:/bin'),
            'HOME': str(home),
            'XDG_CONFIG_HOME': str(self.tmp / 'config'),
            'XDG_STATE_HOME': str(self.tmp / 'state'),
            'LC_ALL': 'C',
            'TMPDIR': str(self.tmp),
            'GIT_CONFIG_NOSYSTEM': '1',
            'GIT_CONFIG_GLOBAL': os.devnull,
            'GIT_TERMINAL_PROMPT': '0',
        }
        with mock.patch.object(task_advance, 'verified_ai_env', return_value=env):
            pushed = task_advance._publish_run_git(
                str(self.repo), ['push', '-q', str(self.bare),
                                 'HEAD:refs/heads/main'])
        self.assertEqual(pushed.returncode, 0)
        self.assertFalse(self.push_marker.exists())
        self.assertFalse(self.watcher_marker.exists())
        self.assertEqual(
            self.git('rev-parse', 'refs/heads/main', cwd=self.bare).strip(),
            self.git('rev-parse', 'HEAD', cwd=self.repo).strip())


if __name__ == '__main__':
    unittest.main()
