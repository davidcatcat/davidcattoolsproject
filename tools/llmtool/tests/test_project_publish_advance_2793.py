"""#2793 piece 3b: `task advance` in project mode, up to the local part of publish.

The fixture is a throwaway project repository built with the real
``/usr/bin/git``: ``main`` holds commits A and B, and a linked worktree on
``task`` sits at A. Its hooks folder holds marker hooks: each would create a
file in a test-owned marker directory if run, and a control in each test that
needs it shows plain Git on the same fixture does run one.

Only these are replaced: the worktree registration read (a real
``D6Registration`` value), the selected project's registered values, the
result recording, and the network leg's three operations. Stand-ins for every
unprotected path (main's Git and GitHub runners, the status reader that judges
no settings, the grafts read, the main fetches, the adoption of a remote main
merge, the published pull request lookup and the guidance refresh) fail the
test when called, and every process start is recorded: each one must be the
protected runner's ``/usr/bin/git`` with its fixed switches. Nothing here pushes
and no test uses the network or any credential.
"""

from __future__ import annotations

import contextlib
import dataclasses
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest import mock

from llmtool import ai_github_exec, guidance_refresh, source_freshness
from llmtool import project_git_network as network
from llmtool import project_git_runner as runner
from llmtool import task_advance, task_completion
from llmtool.task_completion_part2 import D6Registration, PROJECT_NO_ENVIRONMENT
from llmtool.trust import PROJECT_ENV

GIT = '/usr/bin/git'
KEY = 'example-project'
SLUG = 'example-org/example-repo'
ORIGIN = f'https://github.com/{SLUG}.git'
TASK_ID = 'f' * 32
RUN_ID = 'e' * 32
EXECUTOR = 'executor-2793'
PROTECTED = [GIT, *runner.SWITCHES]
MARKER_HOOKS = ('pre-commit', 'commit-msg', 'post-commit', 'post-merge',
                'reference-transaction', 'post-index-change')
PLAIN_IDENTITY = {
    'GIT_AUTHOR_NAME': 'Plain Test', 'GIT_AUTHOR_EMAIL': 'plain@example.invalid',
    'GIT_COMMITTER_NAME': 'Plain Test', 'GIT_COMMITTER_EMAIL': 'plain@example.invalid',
}
UNPROTECTED = (
    (task_advance, '_publish_run_git'), (task_advance, '_publish_run_gh'),
    (task_advance, '_adopt_remote_main_merge'), (task_advance, '_find_published_pr'),
    (task_completion, 'collect_git_snapshot'), (task_completion, '_reject_legacy_grafts'),
    (task_completion, 'ensure_main_commit'), (task_completion, 'read_authenticated_main_sha'),
    (task_completion, '_git'), (source_freshness, '_fetch_origin_main'),
    (guidance_refresh, 'refresh_guidance_hashes'), (ai_github_exec, 'verified_ai_env'),
)


class Fixture:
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
        (self.repo / 'README').write_text('b\n', encoding='utf-8')
        self.plain('commit', '-q', '-am', 'B', cwd=self.repo)
        self.main_head = self.read('rev-parse', 'main')
        self.start = self.read('rev-parse', 'HEAD')
        self.root = str(self.worktree)
        self.common = str(self.repo / '.git')
        for name in MARKER_HOOKS:
            hook = Path(self.common) / 'hooks' / name
            hook.write_text(f"#!/bin/sh\n: > '{self.markers / name}'\n", encoding='utf-8')
            hook.chmod(0o755)

    def plain(self, *args, cwd=None):
        """Plain Git as a careless caller would run it: no protective switch."""
        env = {'PATH': '/usr/bin:/bin', 'HOME': str(self.home), 'LC_ALL': 'C',
               'GIT_CONFIG_NOSYSTEM': '1', 'GIT_CONFIG_GLOBAL': '/dev/null', **PLAIN_IDENTITY}
        return subprocess.run([GIT, *args], cwd=str(cwd or self.worktree), env=env,
                              stdin=subprocess.DEVNULL, capture_output=True, check=True)

    def read(self, *args):
        return self.plain(*args).stdout.decode().strip()

    def markers_left(self):
        return sorted(os.listdir(self.markers))


class _Base(unittest.TestCase):
    def setUp(self):
        directory = tempfile.mkdtemp(prefix='project-advance-')
        self.addCleanup(shutil.rmtree, directory, ignore_errors=True)
        self.fx = Fixture(directory)
        self.registration = D6Registration(
            EXECUTOR, 'pm-deterministic', 'session-ref', self.fx.root, self.fx.common,
            'task', self.fx.start, self.fx.start, 'ACTIVE', 'LOCKED', 0, 0, 0, None, None,
            None, None, project_id=KEY, llmtool_environment=PROJECT_NO_ENVIRONMENT)
        self.project = task_advance.ProjectMode(KEY, SLUG, (ORIGIN,), str(self.fx.repo), 'main')
        self.remote = {'main': self.fx.main_head}
        self.recorded, self.network_calls, self.unprotected = [], [], []
        self.guard_calls, self.processes, self.refused_processes = [], [], []

    def task(self, write_paths=('notes.txt',), project_id=KEY):
        record = {'task_id': TASK_ID, 'run_id': RUN_ID,
                  'developer': {'state': 'DEVELOPER_RESPONDED', 'source_sha': self.fx.start,
                                'write_paths': list(write_paths)},
                  'completion': {'executor_task_id': EXECUTOR,
                                 'evidence': {'common_dir': self.fx.common}},
                  'review_repair_claims': []}
        if project_id is not None:
            record['project_id'] = project_id
        return record

    def store(self, record):
        test = self

        class Store:
            def get(self, _task_id):
                return record

            def check_external_action(self, task_id):
                test.guard_calls.append(task_id)

            def record_publish_operation(self, *_args):
                raise AssertionError('no pull request operation in project mode')

            def record_published_pr(self, *_args):
                raise AssertionError('no pull request in project mode')
        return Store()

    def fail_if_called(self, name):
        def call(*_args, **_kwargs):
            self.unprotected.append(name)
            raise AssertionError(f'{name} must not be called')
        return call

    @contextlib.contextmanager
    def stand_ins(self, selected=KEY):
        real = subprocess.Popen

        def start(argv, *args, **kwargs):
            argv = list(argv)
            self.processes.append(argv)
            if argv[:len(PROTECTED)] != PROTECTED:
                self.refused_processes.append(argv)
                raise OSError('only the protected runner may start a process')
            return real(argv, *args, **kwargs)

        def read_head(root, common_dir, slug, origins, branch):
            self.network_calls.append(('ls-remote', root, common_dir, slug, tuple(origins), branch))
            return self.remote.get(branch)

        def record_result(**kwargs):
            self.recorded.append(kwargs)
            return None

        with contextlib.ExitStack() as stack:
            env = stack.enter_context(mock.patch.dict(os.environ))
            env.pop(PROJECT_ENV, None)
            if selected is not None:
                env[PROJECT_ENV] = selected
            for owner, name in UNPROTECTED:
                stack.enter_context(mock.patch.object(
                    owner, name, side_effect=self.fail_if_called(name)))
            stack.enter_context(mock.patch.object(
                task_completion, 'read_d6_registration',
                side_effect=lambda *_args, **_kwargs: self.registration))
            stack.enter_context(mock.patch.object(
                task_advance, '_load_project', side_effect=lambda _key: self.project))
            stack.enter_context(mock.patch.object(network, 'read_remote_head',
                                                  side_effect=read_head))
            for name in ('fetch_commit', 'push_commit'):
                stack.enter_context(mock.patch.object(
                    network, name, side_effect=self.fail_if_called(name)))
            stack.enter_context(mock.patch.object(subprocess, 'Popen', side_effect=start))
            self.record_result = record_result
            yield

    def advance(self, record, selected=KEY):
        with self.stand_ins(selected):
            return task_advance.advance(
                task_id=TASK_ID, store=self.store(record),
                github_get=self.fail_if_called('github_get'),
                record_result_call=self.record_result)

    def subcommands(self):
        return [argv[len(PROTECTED)] for argv in self.processes
                if argv[:len(PROTECTED)] == PROTECTED and len(argv) > len(PROTECTED)]

    def assert_nothing_unprotected(self):
        self.assertEqual((self.unprotected, self.refused_processes), ([], []))
        self.assertFalse([argv for argv in self.processes if 'gh' in argv])
        self.assertEqual(self.fx.markers_left(), [])

    def control_commit_leaves_marker(self):
        self.fx.plain('commit', '-q', '--allow-empty', '-m', 'control')
        self.assertIn('pre-commit', self.fx.markers_left())


class PublishTests(_Base):
    def test_commits_with_fixed_identity_records_and_stops_before_push_twice(self):
        (self.fx.worktree / 'notes.txt').write_text('plain notes\n', encoding='utf-8')
        record = self.task()
        first = self.advance(record)
        self.assertEqual(first['codes'], [task_advance.PROJECT_PUSH_NOT_AUTHORIZED])
        self.assertIn('not authorized', first['message'])
        head = self.fx.read('rev-parse', 'HEAD')
        self.assertEqual(first['head'], head)
        self.assertEqual(self.fx.read('log', '-1', '--format=%an <%ae>|%cn <%ce>|%P|%s|%b'),
                         f'llmtool <llmtool@invalid>|llmtool <llmtool@invalid>|'
                         f'{self.fx.start}|llmtool Task {TASK_ID}|llmtool Task {TASK_ID}')
        self.assertEqual(self.fx.read('show', '--name-only', '--format=', 'HEAD'), 'notes.txt')
        self.assertEqual(self.recorded, [{
            'task_id': EXECUTOR, 'canonical_root': str(self.fx.repo), 'root': self.fx.root,
            'write_paths': ['notes.txt'], 'project': KEY}])
        # Only branch head reads went to the network leg, never a fetch or push.
        self.assertEqual(sorted(call[-1] for call in self.network_calls),
                         ['main', 'main', 'task'])
        self.assertTrue(all(call[1:5] == (self.fx.root, self.fx.common, SLUG, (ORIGIN,))
                            for call in self.network_calls))
        # The status was read through the protected runner, and advance's guard
        # ran before staging and before committing.
        self.assertIn('status', self.subcommands())
        self.assertEqual(self.subcommands().count('add'), 1)
        self.assertEqual(self.subcommands().count('commit'), 1)
        self.assertEqual(self.guard_calls, [TASK_ID, TASK_ID])
        self.assert_nothing_unprotected()

        # The lifecycle has recorded the head; a second advance commits nothing.
        self.registration = dataclasses.replace(self.registration, result_sha=head)
        self.processes.clear()
        second = self.advance(record)
        self.assertEqual(second['codes'], [task_advance.PROJECT_PUSH_NOT_AUTHORIZED])
        self.assertEqual(self.fx.read('rev-parse', 'HEAD'), head)
        self.assertEqual(len(self.recorded), 1)
        self.assertNotIn('commit', self.subcommands())
        self.assertNotIn('add', self.subcommands())
        self.assert_nothing_unprotected()
        self.control_commit_leaves_marker()


class RefusalTests(_Base):
    def assert_refused(self, result, code):
        self.assertEqual((result['step'], result['codes']), ('REFUSED', [code]))

    def assert_published_nothing(self, result, code):
        self.assertEqual(result['codes'], [code])
        self.assertEqual(self.fx.read('rev-parse', 'HEAD'), self.fx.start)
        self.assertFalse({'add', 'commit'} & set(self.subcommands()))
        self.assertEqual(self.recorded, [])
        self.assert_nothing_unprotected()

    def test_three_facts_that_disagree_refuse_before_any_git_command(self):
        other_root = str(self.fx.base / 'elsewhere')
        cases = (
            # (selected, Task's project, registration's project, canonical root)
            (KEY, None, KEY, None), (None, KEY, KEY, None), (KEY, 'other', KEY, None),
            (KEY, KEY, None, None), (KEY, KEY, 'other', None), (None, None, KEY, None),
            (KEY, KEY, KEY, other_root),
        )
        for selected, task_project, registered, canonical in cases:
            with self.subTest(selected=selected, task=task_project, registered=registered,
                              canonical=canonical):
                self.processes.clear()
                self.registration = dataclasses.replace(
                    self.registration, project_id=registered,
                    llmtool_environment=None if registered is None else PROJECT_NO_ENVIRONMENT)
                self.project = task_advance.ProjectMode(
                    KEY, SLUG, (ORIGIN,), canonical or str(self.fx.repo), 'main')
                result = self.advance(self.task(project_id=task_project), selected=selected)
                self.assert_refused(result, task_advance.PROJECT_MODE_MISMATCH)
                self.assertEqual(self.processes, [])
                self.assertEqual(self.unprotected, [])

    def test_unsafe_settings_refuse_before_the_status_read(self):
        hooks = self.fx.base / 'setting-hooks'
        shutil.copytree(Path(self.fx.common) / 'hooks', hooks)
        self.fx.plain('config', 'core.hooksPath', str(hooks), cwd=self.fx.repo)
        (self.fx.worktree / 'notes.txt').write_text('plain notes\n', encoding='utf-8')
        result = self.advance(self.task())
        self.assert_refused(result, runner.SETTING_REFUSED)
        self.assertNotIn('status', self.subcommands())
        self.assert_published_nothing(result, runner.SETTING_REFUSED)
        self.control_commit_leaves_marker()

    def test_target_branch_other_than_main_is_refused(self):
        self.project = task_advance.ProjectMode(KEY, SLUG, (ORIGIN,), str(self.fx.repo),
                                                'develop')
        (self.fx.worktree / 'notes.txt').write_text('plain notes\n', encoding='utf-8')
        result = self.advance(self.task())
        self.assert_published_nothing(result, 'PROJECT_TARGET_BRANCH_UNSUPPORTED')
        self.assertEqual(self.network_calls, [])

    def test_head_behind_the_remote_branch_is_not_fast_forward(self):
        self.remote['task'] = self.fx.main_head
        (self.fx.worktree / 'notes.txt').write_text('plain notes\n', encoding='utf-8')
        result = self.advance(self.task())
        self.assert_published_nothing(result, 'PUBLISH_NON_FAST_FORWARD')

    def test_paths_that_trigger_the_guidance_refresh_are_refused(self):
        (self.fx.worktree / 'AGENTS.md').write_text('project text\n', encoding='utf-8')
        result = self.advance(self.task(write_paths=('AGENTS.md',)))
        self.assert_published_nothing(result, task_advance.PROJECT_GUIDANCE_UNSUPPORTED)


if __name__ == '__main__':
    unittest.main()
