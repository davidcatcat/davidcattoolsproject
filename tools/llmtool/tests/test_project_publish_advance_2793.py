"""#2793 piece 3b: `task advance` in project mode, up to the local part of publish.

The fixture is a throwaway project repository built with the real
``/usr/bin/git``, laid out as a registered project: a canonical repository
whose ``main`` holds commits A and B, and a linked worktree on ``task`` at A
under the project's tasks root, with its lifecycle registration record in the
repository's worktree registry. Its hooks folder holds marker hooks: each
would create a file in a test-owned marker directory if run, and a control in
each test that needs it shows plain Git on the same fixture does run one.

Only these are replaced: advance's worktree registration read (a real
``D6Registration`` value), the selected project's registered values, the two
trust file reads of the lifecycle script (they read the user's home) with its
own-checkout location (the host's temporary folder may lie inside it), the
containment of a local check with the runner of its command (some test hosts
cannot contain), and the network leg's three operations. The result is recorded by the lifecycle
script's real ``record_result`` in project mode, with its own protected Git
(spec correction 1). Stand-ins for every unprotected path (main's Git and
GitHub runners, the status reader that judges no settings, the grafts read,
the main fetches, the adoption of a remote main merge, the published pull
request lookup and the guidance refresh) fail the test when called, and every
process start is recorded: each one must be the protected runner's
``/usr/bin/git`` with its fixed switches, or, only while the result is being
recorded, the lifecycle script's ``/usr/bin/git`` with its fixed switches.
Nothing here pushes and no test uses the network or any credential.
"""

from __future__ import annotations

import contextlib
import dataclasses
import importlib.util
import io
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest import mock

from llmtool import ai_github_exec, guidance_refresh, project_context, source_freshness
from llmtool import project_git_network as network
from llmtool import project_git_runner as runner
from llmtool import local_check_runner, project_check_containment, project_check_store
from llmtool import task_advance, task_completion
from llmtool.task_completion_part2 import D6Registration, PROJECT_NO_ENVIRONMENT
from llmtool.trust import PROJECT_ENV

GIT = '/usr/bin/git'
KEY = 'example-project'
SLUG = 'example-org/example-repo'
ORIGIN = f'https://github.com/{SLUG}.git'
OWN_SLUG = 'example-org/llmtool-own'
TASK_ID = 'f' * 32
RUN_ID = 'e' * 32
EXECUTOR = 'executor-2793'
# Plain labels: the lifecycle only compares these for equality.
PROJECT_TRUST_DIGEST = 'fixture-project-trust'
PROJECT_BINDING = 'fixture-project-binding'
PROTECTED = [GIT, *runner.SWITCHES]
# The registered permissions these tests stand in with: worktree writes only.
WORKTREE_WRITE = {'worktree_write': True, 'branch_push': False,
                  'pull_request_write': False, 'issue_write': False, 'merge': False}
# d6_worktree_lifecycle._run_git: the recording step's own protected Git.
LIFECYCLE_GIT = [GIT, '--no-optional-locks', '--no-replace-objects',
                 '-c', 'core.fsmonitor=false', '-c', 'core.hooksPath=/dev/null',
                 '-c', 'gc.auto=0']
LIFECYCLE_PATH = (Path(task_advance.__file__).resolve().parents[1] /
                  'scripts' / 'd6_worktree_lifecycle.py')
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


def _load_lifecycle():
    """The lifecycle script, loaded as task_advance._record_d6_result loads it."""
    spec = importlib.util.spec_from_file_location(
        '_test_d6_worktree_lifecycle_2793', LIFECYCLE_PATH)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class Fixture:
    def __init__(self, base):
        self.base = Path(os.path.realpath(base))
        self.home = self.base / 'home'
        self.home.mkdir()
        self.markers = self.base / 'markers'
        self.markers.mkdir()
        self.repo = self.base / 'repo'
        self.workspace = self.base / 'workspace'
        self.tasks = self.workspace / 'tasks'
        self.tasks.mkdir(parents=True)
        self.worktree = self.tasks / EXECUTOR
        self.plain('init', '-q', '-b', 'main', str(self.repo), cwd=self.base)
        (self.repo / 'README').write_text('a\n', encoding='utf-8')
        self.plain('add', 'README', cwd=self.repo)
        self.plain('commit', '-q', '-m', 'A', cwd=self.repo)
        self.plain('remote', 'add', 'origin', ORIGIN, cwd=self.repo)
        self.plain('worktree', 'add', '-q', '-b', 'task', str(self.worktree), 'main',
                   cwd=self.repo)
        self.worktree.chmod(0o700)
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
        self.registry_record = self.register()

    def register(self):
        """The worktree's lifecycle registration, as project create writes it."""
        registry = Path(self.common) / 'llmtool-worktrees'
        registry.mkdir(mode=0o700)
        registry.chmod(0o700)
        identity = os.lstat(self.root)
        record = {
            'task_id': EXECUTOR, 'project_id': KEY,
            'llmtool_environment': PROJECT_NO_ENVIRONMENT,
            'state': 'ACTIVE', 'lock_state': 'LOCKED', 'root_realpath': self.root,
            'physical_identity': {'device': identity.st_dev, 'inode': identity.st_ino,
                                  'uid': identity.st_uid, 'mode': '0o700'},
            'git_common_dir': self.common, 'trust_binding_sha256': PROJECT_BINDING,
            'branch': 'task', 'base_sha': self.start, 'head_sha': self.start,
        }
        path = registry / f'{EXECUTOR}.json'
        descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        with os.fdopen(descriptor, 'w', encoding='utf-8') as stream:
            json.dump(record, stream)
        path.chmod(0o600)
        return path

    def registered_head(self):
        return json.loads(self.registry_record.read_text(encoding='utf-8'))['head_sha']

    def lifecycle_project(self):
        """The project as the lifecycle's own trust read gives it back."""
        context = project_context.ProjectContext(
            KEY, SLUG, [ORIGIN], str(self.repo), str(self.workspace), str(self.tasks))
        return {'project_id': KEY, 'context': context,
                'canonical_root': str(self.repo), 'workspace_root': str(self.workspace),
                'tasks_root': str(self.tasks), 'origins': frozenset([ORIGIN]),
                'slug': SLUG, 'sha256': PROJECT_TRUST_DIGEST,
                'binding_sha256': PROJECT_BINDING}

    def own_trust(self):
        """llmtool's own trust, for the lifecycle's own-repository refusal."""
        return {'canonical_root': str(self.base / 'llmtool-own'), 'slug': OWN_SLUG,
                'origins': frozenset([f'https://github.com/{OWN_SLUG}.git'])}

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


class StandInRunner:
    """Stands in for ``ContainedCheckRunner`` and contains nothing."""

    not_run = None

    def __call__(self, argv, cwd, timeout_seconds, max_output_bytes, env):
        # Looked up at the call: the runner of the command has its own stand-in.
        return local_check_runner.run_local_check(
            argv, cwd, timeout_seconds, max_output_bytes, env)


class _Base(unittest.TestCase):
    def setUp(self):
        directory = tempfile.mkdtemp(prefix='project-advance-')
        self.addCleanup(shutil.rmtree, directory, ignore_errors=True)
        self.fx = Fixture(directory)
        self.lifecycle = _load_lifecycle()
        # The lifecycle refuses a project overlapping its own checkout (the
        # tree it was loaded from). The test host may keep its temporary
        # folder inside that tree, so this test's private copy of the script
        # is given the fixture's own checkout, as its own trust is above; the
        # refusal itself still runs against it.
        self.lifecycle.OWN_CHECKOUT_ROOT = Path(self.fx.own_trust()['canonical_root'])
        self.registration = D6Registration(
            EXECUTOR, 'pm-deterministic', 'session-ref', self.fx.root, self.fx.common,
            'task', self.fx.start, self.fx.start, 'ACTIVE', 'LOCKED', 0, 0, 0, None, None,
            None, None, project_id=KEY, llmtool_environment=PROJECT_NO_ENVIRONMENT)
        self.project = task_advance.ProjectMode(
            KEY, SLUG, (ORIGIN,), str(self.fx.repo), 'main', WORKTREE_WRITE,
            trust_digest='a' * 64, declared_checks=task_advance._declared_checks({
                'checks': [{'name': 'unit', 'mode': 'local', 'command': ['make', 'test']}]}))
        self.remote = {'main': self.fx.main_head}
        self.recorded, self.network_calls, self.unprotected = [], [], []
        self.guard_calls, self.processes, self.refused_processes = [], [], []
        self.recording_processes = []
        self.recording = False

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
    def lifecycle_trust(self):
        """Replace only the lifecycle's two trust file reads (they read the home)."""
        project = self.fx.lifecycle_project()

        def project_trust(key):
            if key != KEY:
                raise AssertionError('only the selected project is read')
            return project

        with contextlib.ExitStack() as stack:
            stack.enter_context(mock.patch.object(
                self.lifecycle, '_load_project_trust', side_effect=project_trust))
            stack.enter_context(mock.patch.object(
                self.lifecycle, '_load_trust',
                side_effect=lambda *_args, **_kwargs: self.fx.own_trust()))
            stack.enter_context(contextlib.redirect_stdout(io.StringIO()))
            yield

    def record_result(self, **kwargs):
        """The lifecycle script's real recording step, in project mode."""
        self.recorded.append(kwargs)
        self.recording = True
        try:
            with self.lifecycle_trust():
                return self.lifecycle.record_result(**kwargs)
        finally:
            self.recording = False

    @contextlib.contextmanager
    def process_record(self):
        real = subprocess.Popen

        def start(argv, *args, **kwargs):
            argv = list(argv)
            self.processes.append(argv)
            if self.recording and argv[:len(LIFECYCLE_GIT)] == LIFECYCLE_GIT:
                self.recording_processes.append(argv)
            elif argv[:len(PROTECTED)] != PROTECTED:
                self.refused_processes.append(argv)
                raise OSError('only the protected runner may start a process')
            return real(argv, *args, **kwargs)

        with mock.patch.object(subprocess, 'Popen', side_effect=start):
            yield

    def local_check(self, argv, directory, timeout, limit, env):
        stream = local_check_runner.StreamDigest('0' * 64, 0, 0, 0)
        return local_check_runner.LocalCheckResult(
            local_check_runner.STATUS_EXITED, 0, 0.0, stream, stream)

    def contained_runner(self, tool_folders=(), *, internet):
        return StandInRunner()

    @contextlib.contextmanager
    def stand_ins(self, selected=KEY):
        def read_head(root, common_dir, slug, origins, branch):
            self.network_calls.append(('ls-remote', root, common_dir, slug, tuple(origins), branch))
            return self.remote.get(branch)

        with contextlib.ExitStack() as stack:
            # Exercise export and the decision store, replacing only the child
            # command and its containment. Use a fixture-private lock directory and record root.
            stack.enter_context(mock.patch.object(tempfile, 'tempdir', str(self.fx.base)))
            stack.enter_context(mock.patch.object(
                project_check_store, 'user_config_dir', return_value=self.fx.home / 'config'))
            stack.enter_context(mock.patch.object(
                local_check_runner, 'run_local_check', side_effect=self.local_check))
            stack.enter_context(mock.patch.object(
                project_check_containment, 'ContainedCheckRunner',
                side_effect=self.contained_runner))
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
            stack.enter_context(self.process_record())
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
        self.assertEqual(first['codes'], ['PROJECT_PERMISSION_DENIED'])
        head = self.fx.read('rev-parse', 'HEAD')
        self.assertEqual(first['head'], head)
        self.assertEqual(self.fx.read('log', '-1', '--format=%an <%ae>|%cn <%ce>|%P|%s|%b'),
                         f'llmtool <llmtool@invalid>|llmtool <llmtool@invalid>|'
                         f'{self.fx.start}|llmtool Task {TASK_ID}|llmtool Task {TASK_ID}')
        self.assertEqual(self.fx.read('show', '--name-only', '--format=', 'HEAD'), 'notes.txt')
        # The lifecycle's real project-mode recording ran once, after the
        # commit, with its own protected Git only, and recorded the new head.
        self.assertEqual(self.recorded, [{
            'task_id': EXECUTOR, 'canonical_root': str(self.fx.repo), 'root': self.fx.root,
            'write_paths': ['notes.txt'], 'project': KEY}])
        self.assertEqual(self.fx.registered_head(), head)
        self.assertTrue(self.recording_processes)
        commit_at = next(index for index, argv in enumerate(self.processes)
                         if argv[len(PROTECTED):len(PROTECTED) + 1] == ['commit'])
        self.assertGreater(self.processes.index(self.recording_processes[0]), commit_at)
        # It judged the settings before any other Git command of its own.
        self.assertEqual(self.recording_processes[0][len(LIFECYCLE_GIT):],
                         ['config', '--list', '-z', '--show-scope'])
        # Without branch_push even the branch head reads are refused.
        self.assertEqual(self.network_calls, [])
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
        self.recording_processes.clear()
        second = self.advance(record)
        self.assertEqual(second['codes'], ['PROJECT_PERMISSION_DENIED'])
        self.assertEqual(self.network_calls, [])
        self.assertEqual(self.fx.read('rev-parse', 'HEAD'), head)
        self.assertEqual(len(self.recorded), 1)
        self.assertEqual(self.recording_processes, [])
        self.assertNotIn('commit', self.subcommands())
        self.assertNotIn('add', self.subcommands())
        self.assert_nothing_unprotected()
        self.control_commit_leaves_marker()

    def test_recording_step_refuses_a_worktree_whose_settings_name_a_program(self):
        program = self.fx.base / 'marker-program'
        program.write_text(f"#!/bin/sh\n: > '{self.fx.markers / 'fsmonitor'}'\n",
                           encoding='utf-8')
        program.chmod(0o755)
        self.fx.plain('config', 'extensions.worktreeConfig', 'true', cwd=self.fx.repo)
        self.fx.plain('config', '--worktree', 'core.fsmonitor', str(program))
        with self.process_record():
            self.recording = True
            try:
                with self.lifecycle_trust(), self.assertRaises(
                        self.lifecycle.LifecycleError) as refused:
                    self.lifecycle.record_result(
                        task_id=EXECUTOR, canonical_root=str(self.fx.repo),
                        root=self.fx.root, write_paths=['notes.txt'], project=KEY)
            finally:
                self.recording = False
        self.assertEqual(refused.exception.code, self.lifecycle.D6_PROJECT_GIT_PROGRAM)
        self.assertEqual(self.fx.registered_head(), self.fx.start)
        self.assertTrue(self.recording_processes)
        self.assertEqual(self.refused_processes, [])
        self.assertEqual(self.fx.markers_left(), [])
        # Control: plain Git on the same worktree does start the program.
        self.fx.plain('status', '--porcelain')
        self.assertIn('fsmonitor', self.fx.markers_left())


class RefusalTests(_Base):
    def assert_refused(self, result, code):
        self.assertEqual((result['step'], result['codes']), ('REFUSED', [code]))

    def assert_published_nothing(self, result, code):
        self.assertEqual(result['codes'], [code])
        self.assertEqual(self.fx.read('rev-parse', 'HEAD'), self.fx.start)
        self.assertFalse({'add', 'commit'} & set(self.subcommands()))
        self.assertEqual(self.recorded, [])
        self.assertEqual(self.fx.registered_head(), self.fx.start)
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
                    KEY, SLUG, (ORIGIN,), canonical or str(self.fx.repo), 'main',
                    WORKTREE_WRITE)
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
                                                'develop', WORKTREE_WRITE)
        (self.fx.worktree / 'notes.txt').write_text('plain notes\n', encoding='utf-8')
        result = self.advance(self.task())
        self.assert_published_nothing(result, 'PROJECT_TARGET_BRANCH_UNSUPPORTED')
        self.assertEqual(self.network_calls, [])

    def test_head_behind_the_remote_branch_is_not_fast_forward(self):
        self.project.permissions['branch_push'] = True
        self.remote['task'] = self.fx.main_head
        (self.fx.worktree / 'notes.txt').write_text('plain notes\n', encoding='utf-8')
        result = self.advance(self.task())
        self.assert_published_nothing(result, 'PUBLISH_NON_FAST_FORWARD')

    def test_paths_that_trigger_the_guidance_refresh_are_refused(self):
        self.project.permissions['branch_push'] = True
        (self.fx.worktree / 'AGENTS.md').write_text('project text\n', encoding='utf-8')
        result = self.advance(self.task(write_paths=('AGENTS.md',)))
        self.assert_published_nothing(result, task_advance.PROJECT_GUIDANCE_UNSUPPORTED)
        # Only branch head reads went to the network leg, never a fetch or push.
        self.assertEqual(sorted(call[-1] for call in self.network_calls),
                         ['main', 'main', 'task'])
        self.assertTrue(all(call[1:5] == (self.fx.root, self.fx.common, SLUG, (ORIGIN,))
                            for call in self.network_calls))


if __name__ == '__main__':
    unittest.main()
