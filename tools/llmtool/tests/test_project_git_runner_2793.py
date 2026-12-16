"""#2793 piece 1: the protected local Git runner for a project worktree.

Every fixture is a throwaway repository with a linked worktree, built with the
real ``/usr/bin/git``. Marker hooks are small shell scripts that only create a
file in a test-owned marker directory. Each refusal or hook test has a control
that runs plain Git on the same fixture and sees the marker appear, so no test
passes on an inert fixture. No test uses the network or any credential.
"""

from __future__ import annotations

import contextlib
import os
from pathlib import Path
import pwd
import shutil
import subprocess
import tempfile
import unittest
from unittest import mock

from llmtool import project_git_runner as runner

GIT = '/usr/bin/git'
ORIGIN = 'https://github.com/example-org/example-repo.git'
IDENTITY = runner.CommitIdentity('Runner Test', 'runner@example.invalid')
MARKER_HOOKS = ('pre-commit', 'commit-msg', 'post-commit', 'post-merge',
                'pre-merge-commit', 'reference-transaction', 'post-checkout',
                'post-index-change')
# Design note §4, written out here rather than read from the module.
NOTE_SWITCHES = [
    '--no-pager', '--no-optional-locks', '--no-replace-objects',
    '-c', 'core.hooksPath=/dev/null', '-c', 'core.fsmonitor=false',
    '-c', 'core.untrackedCache=false', '-c', 'core.attributesFile=/dev/null',
    '-c', 'core.pager=cat', '-c', 'color.ui=false', '-c', 'gc.auto=0',
    '-c', 'maintenance.auto=false', '-c', 'commit.gpgSign=false',
    '-c', 'protocol.allow=never', '-c', 'protocol.https.allow=always',
]
NOTE_ENV = {
    'PATH': '/usr/bin:/bin', 'HOME': pwd.getpwuid(os.getuid()).pw_dir,
    'LC_ALL': 'C', 'TMPDIR': '/tmp', 'GIT_CONFIG_NOSYSTEM': '1',
    'GIT_CONFIG_GLOBAL': '/dev/null', 'GIT_ATTR_NOSYSTEM': '1',
    'GIT_OPTIONAL_LOCKS': '0', 'GIT_NO_LAZY_FETCH': '1',
    'GIT_NO_REPLACE_OBJECTS': '1', 'GIT_TERMINAL_PROMPT': '0',
    'GIT_PAGER': 'cat', 'PAGER': 'cat', 'GIT_ALLOW_PROTOCOL': 'https',
}
IDENTITY_ENV = {
    'GIT_AUTHOR_NAME': 'Runner Test', 'GIT_AUTHOR_EMAIL': 'runner@example.invalid',
    'GIT_COMMITTER_NAME': 'Runner Test', 'GIT_COMMITTER_EMAIL': 'runner@example.invalid',
}


class Fixture:
    """A repository on ``main`` (commits A, B) and a worktree on ``task`` at A."""

    def __init__(self, base):
        self.base = Path(os.path.realpath(base))
        self.home = self.base / 'home'
        self.home.mkdir()
        self.markers = self.base / 'markers'
        self.markers.mkdir()
        self.repo = self.base / 'repo'
        self.worktree = self.base / 'wt'
        self.plain('init', '-q', '-b', 'main', str(self.repo), cwd=self.base)
        (self.repo / 'README').write_text('a\n', encoding='utf-8')
        self.plain('add', 'README', cwd=self.repo)
        self.plain('commit', '-q', '-m', 'A', cwd=self.repo)
        self.plain('remote', 'add', 'origin', ORIGIN, cwd=self.repo)
        self.plain('worktree', 'add', '-q', '-b', 'task', str(self.worktree), 'main',
                   cwd=self.repo)
        self.plain('config', 'branch.task.remote', 'origin', cwd=self.repo)
        self.plain('config', 'branch.task.merge', 'refs/heads/task', cwd=self.repo)
        (self.repo / 'README').write_text('b\n', encoding='utf-8')
        self.plain('commit', '-q', '-am', 'B', cwd=self.repo)
        self.main_head = self.read('rev-parse', 'main')
        self.root = str(self.worktree)
        self.common = str(self.repo / '.git')

    def plain(self, *args, cwd=None):
        """Plain Git as a careless caller would run it: no protective switch."""
        env = {'PATH': '/usr/bin:/bin', 'HOME': str(self.home), 'LC_ALL': 'C',
               'GIT_CONFIG_NOSYSTEM': '1', 'GIT_CONFIG_GLOBAL': '/dev/null',
               **IDENTITY_ENV}
        return subprocess.run([GIT, *args], cwd=str(cwd or self.worktree), env=env,
                              stdin=subprocess.DEVNULL, capture_output=True, check=True)

    def read(self, *args):
        return self.plain(*args).stdout.decode().strip()

    def marker_hooks(self, directory):
        directory = Path(directory)
        directory.mkdir(parents=True, exist_ok=True)
        for name in MARKER_HOOKS:
            hook = directory / name
            hook.write_text(f"#!/bin/sh\n: > '{self.markers / name}'\n", encoding='utf-8')
            hook.chmod(0o755)
        return directory

    def markers_left(self):
        return sorted(os.listdir(self.markers))

    def run(self, *args, identity=IDENTITY, **kwargs):
        return runner.run_project_git(self.root, self.common, list(args),
                                      allowed_origins=[ORIGIN], identity=identity,
                                      **kwargs)


class _Base(unittest.TestCase):
    def setUp(self):
        directory = tempfile.mkdtemp(prefix='project-git-runner-')
        self.addCleanup(shutil.rmtree, directory, ignore_errors=True)
        self.fx = Fixture(directory)

    @contextlib.contextmanager
    def spy(self):
        """Record every Git process the runner starts, then start it for real."""
        calls = []
        real = subprocess.Popen

        def record(argv, **kwargs):
            calls.append((list(argv), kwargs.get('env'), kwargs.get('cwd')))
            return real(argv, **kwargs)
        with mock.patch.object(runner.subprocess, 'Popen', side_effect=record):
            yield calls

    def subcommands(self, calls):
        return [argv[len(NOTE_SWITCHES) + 1] for argv, _, _ in calls]

    def assert_refused_before_command(self, calls, command):
        self.assertTrue(calls)
        self.assertNotIn(command, self.subcommands(calls))
        self.assertLessEqual(set(self.subcommands(calls)), {'rev-parse', 'config', 'ls-files'})

    def assert_control_leaves_marker(self, hook='pre-commit'):
        self.fx.plain('commit', '-q', '--allow-empty', '-m', 'control')
        self.assertIn(hook, self.fx.markers_left())


class HooksFolderTests(_Base):
    def test_stage_commit_and_fast_forward_run_without_hooks(self):
        self.fx.marker_hooks(Path(self.fx.common) / 'hooks')

        def read(*args):  # through the runner: plain Git here would run the hooks
            return self.fx.run(*args).stdout.decode().strip()
        self.fx.run('merge', '--ff-only', 'main')
        self.assertEqual(read('rev-parse', 'HEAD'), self.fx.main_head)
        (self.fx.worktree / 'new.txt').write_text('n\n', encoding='utf-8')
        self.fx.run('add', '--', 'new.txt')
        self.assertEqual(read('diff', '--cached', '--name-only'), 'new.txt')
        self.fx.run('commit', '-q', '-m', 'runner commit')
        self.assertEqual(read('rev-parse', 'HEAD^'), self.fx.main_head)
        self.assertEqual(read('rev-list', '-1', '--format=%an <%ae>|%cn <%ce>|%s',
                              'HEAD').splitlines()[-1],
                         'Runner Test <runner@example.invalid>|'
                         'Runner Test <runner@example.invalid>|runner commit')
        self.assertEqual(read('status', '--porcelain'), '')
        self.assertEqual(self.fx.markers_left(), [])
        self.assert_control_leaves_marker()


class SettingsRefusalTests(_Base):
    def test_per_worktree_hooks_setting_refuses_before_command(self):
        hooks = self.fx.marker_hooks(self.fx.base / 'elsewhere-hooks')
        self.fx.plain('config', 'extensions.worktreeConfig', 'true', cwd=self.fx.repo)
        self.fx.plain('config', '--worktree', 'core.hooksPath', str(hooks))
        head = self.fx.read('rev-parse', 'HEAD')
        with self.spy() as calls, self.assertRaises(runner.ProjectGitError) as caught:
            self.fx.run('commit', '-q', '--allow-empty', '-m', 'refused')
        error = caught.exception
        self.assertEqual(error.code, 'PROJECT_GIT_SETTING_REFUSED')
        self.assertIn(('worktree', 'core.hookspath'), error.refused)
        self.assertEqual((error.scope, error.key), error.refused[0])
        self.assertNotIn(str(hooks), str(error))
        self.assert_refused_before_command(calls, 'commit')
        self.assertEqual(self.fx.markers_left(), [])
        self.assertEqual(self.fx.read('rev-parse', 'HEAD'), head)
        self.assert_control_leaves_marker()

    def test_unknown_harmless_setting_refuses_with_scope_and_key_only(self):
        self.fx.marker_hooks(Path(self.fx.common) / 'hooks')
        value = 'harmless-value-4729'
        self.fx.plain('config', 'zzexample.flag', value, cwd=self.fx.repo)
        with self.spy() as calls, self.assertRaises(runner.ProjectGitError) as caught:
            self.fx.run('commit', '-q', '--allow-empty', '-m', 'refused')
        error = caught.exception
        self.assertEqual((error.code, error.scope, error.key),
                         ('PROJECT_GIT_SETTING_REFUSED', 'local', 'zzexample.flag'))
        self.assertEqual(error.refused, (('local', 'zzexample.flag'),))
        self.assertNotIn(value, str(error))
        self.assertNotIn(value, repr(vars(error)))
        self.assert_refused_before_command(calls, 'commit')
        self.assertEqual(self.fx.markers_left(), [])
        self.assert_control_leaves_marker()

    def test_setting_from_included_file_refuses(self):
        hooks = self.fx.marker_hooks(self.fx.base / 'included-hooks')
        included = self.fx.base / 'included.cfg'
        included.write_text(f'[core]\n\thooksPath = {hooks}\n', encoding='utf-8')
        self.fx.plain('config', 'include.path', str(included), cwd=self.fx.repo)
        with self.spy() as calls, self.assertRaises(runner.ProjectGitError) as caught:
            self.fx.run('commit', '-q', '--allow-empty', '-m', 'refused')
        error = caught.exception
        self.assertEqual(error.code, 'PROJECT_GIT_SETTING_REFUSED')
        self.assertIn(('local', 'include.path'), error.refused)
        self.assertIn(('local', 'core.hookspath'), error.refused)
        self.assertNotIn(str(included), str(error))
        self.assert_refused_before_command(calls, 'commit')
        self.assertEqual(self.fx.markers_left(), [])
        self.assert_control_leaves_marker()

    def test_accepted_key_with_failing_value_refuses(self):
        cases = (
            ('remote.origin.url', 'https://github.com/other-org/other-repo.git', False),
            ('remote.origin.url', ORIGIN, True),  # a second entry
            ('remote.origin.fetch', '+refs/heads/main:refs/remotes/origin/main', False),
            ('branch.task.remote', 'upstream-name', False),
            ('branch.task.merge', 'refs/tags/v1', False),
        )
        for key, value, add in cases:
            with self.subTest(key=key, add=add):
                self.fx.plain('config', *(('--add',) if add else ()), key, value,
                              cwd=self.fx.repo)
                with self.assertRaises(runner.ProjectGitError) as caught:
                    self.fx.run('status', '--porcelain')
                error = caught.exception
                self.assertEqual((error.code, error.scope, error.key),
                                 ('PROJECT_GIT_SETTING_REFUSED', 'local', key))
                self.assertNotIn(value, str(error))
                self.assertNotIn(value, repr(vars(error)))
                restore = {'remote.origin.url': ORIGIN,
                           'remote.origin.fetch': '+refs/heads/*:refs/remotes/origin/*',
                           'branch.task.remote': 'origin',
                           'branch.task.merge': 'refs/heads/task'}[key]
                self.fx.plain('config', '--replace-all', key, restore, cwd=self.fx.repo)
                self.fx.run('status', '--porcelain')  # accepted again


class SettingsAnswerTests(_Base):
    def run_with_answer(self, answer):
        real = runner._execute
        started = []

        def fake(root, args, env, *, limit):
            started.append(args[0])
            if args[0] == 'config':
                return answer
            if args[0] == 'rev-parse':
                return real(root, args, env, limit=limit)
            self.fail('no command may start after a refused settings answer')
        with mock.patch.object(runner, '_execute', side_effect=fake):
            with self.assertRaises(runner.ProjectGitError) as caught:
                self.fx.run('status', '--porcelain')
        self.assertEqual(started, ['rev-parse', 'config'])
        return caught.exception

    def command_scope(self):
        return b''.join(b'command\0' + key.lower().encode() + b'\n' + value.encode() + b'\0'
                        for key, value in runner.COMMAND_SETTINGS)

    def test_unreadable_or_malformed_answer_refuses(self):
        good = b'local\0core.bare\nfalse\0'
        for label, answer in (
                ('non-zero exit', (b'', 128)),
                ('no final separator', (good[:-1], 0)),
                ('odd field count', (b'local\0', 0)),
                ('unknown scope', (b'blob\0core.bare\nfalse\0', 0)),
                ('undecodable', (b'local\0core.bare\n\xff\0', 0)),
                ('key without section', (b'local\0nodot\nx\0', 0)),
                ('not bytes', ('local\0core.bare\nfalse\0', 0))):
            with self.subTest(case=label):
                self.assertEqual(self.run_with_answer(answer).code,
                                 'PROJECT_GIT_SETTINGS_UNREADABLE')

    def test_command_global_and_system_scopes_refuse(self):
        command = self.command_scope()
        for label, answer, expected in (
                ('command scope missing', b'local\0core.bare\nfalse\0', ('command', '<missing>')),
                ('extra command entry', command + b'command\0zzexample.flag\n1\0',
                 ('command', 'zzexample.flag')),
                ('global entry', b'global\0core.bare\nfalse\0' + command,
                 ('global', 'core.bare')),
                ('system entry', b'system\0color.ui\nfalse\0' + command,
                 ('system', 'color.ui'))):
            with self.subTest(case=label):
                error = self.run_with_answer((answer, 0))
                self.assertEqual((error.code, error.scope, error.key),
                                 ('PROJECT_GIT_SETTING_REFUSED', *expected))


class EnvironmentTests(_Base):
    def test_environment_and_switches_are_the_notes_and_nothing_is_inherited(self):
        other = self.fx.base / 'other-git-dir'
        caller = {
            'GIT_DIR': str(other), 'GIT_WORK_TREE': str(other),
            'HOME': str(self.fx.home), 'GIT_EDITOR': 'false', 'EDITOR': 'false',
            'GIT_CONFIG_COUNT': '1', 'GIT_CONFIG_KEY_0': 'zzexample.flag',
            'GIT_CONFIG_VALUE_0': '1', 'GIT_CONFIG_PARAMETERS': "'zzexample.other'='1'",
            'PATH': f'{self.fx.base}:/usr/bin:/bin', 'LANG': 'en_US.UTF-8',
        }
        with self.spy() as calls, mock.patch.dict(os.environ, caller):
            self.fx.run('status', '--porcelain')
            self.fx.run('commit', '-q', '--allow-empty', '-m', 'env pinned')
        self.assertEqual(self.fx.read('log', '-1', '--format=%s'), 'env pinned')
        self.assertEqual(self.subcommands(calls),
                         ['rev-parse', 'config', 'ls-files', 'config', 'status'] +
                         ['rev-parse', 'config', 'ls-files', 'config', 'commit'])
        # The commit's identity comes only from the caller's explicit values.
        expected_env = [NOTE_ENV] * 5 + [{**NOTE_ENV, **IDENTITY_ENV}] * 5
        for (argv, env, cwd), expected in zip(calls, expected_env):
            with self.subTest(command=argv[len(NOTE_SWITCHES) + 1]):
                self.assertEqual(argv[:len(NOTE_SWITCHES) + 1], [GIT, *NOTE_SWITCHES])
                self.assertEqual(cwd, self.fx.root)
                self.assertEqual(env, expected)


class BoundaryTests(_Base):
    def test_unregistered_git_directory_refuses_before_settings(self):
        (self.fx.base / 'second').mkdir()
        other = Fixture(self.fx.base / 'second')
        with self.spy() as calls, self.assertRaises(runner.ProjectGitError) as caught:
            runner.run_project_git(self.fx.root, other.common, ['status'],
                                   allowed_origins=[ORIGIN])
        self.assertEqual(caught.exception.code, 'PROJECT_GIT_BINDING_INVALID')
        self.assertEqual(self.subcommands(calls), ['rev-parse'])

    def test_network_subcommands_and_commit_without_identity_never_start(self):
        with self.spy() as calls:
            self.refuse_all()
        self.assertEqual(calls, [])

    def refuse_all(self):
        for args, identity in ((['fetch', ORIGIN], IDENTITY), (['push', ORIGIN], IDENTITY),
                               (['ls-remote', ORIGIN], IDENTITY), (['config', 'a.b', 'c'], IDENTITY),
                               (['merge', 'main'], IDENTITY),
                               (['commit', '-m', 'x'], None)):
            with self.subTest(args=args):
                with self.assertRaises(runner.ProjectGitError) as caught:
                    self.fx.run(*args, identity=identity)
                self.assertEqual(caught.exception.code, 'PROJECT_GIT_COMMAND_REFUSED')


if __name__ == '__main__':
    unittest.main()
