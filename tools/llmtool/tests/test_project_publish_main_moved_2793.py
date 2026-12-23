"""#2793: the first publish of a project's Task after `main` moved on GitHub.

The worktree fixture and the stand-ins are those of
``test_project_publish_advance_2793``. A clone of the project repository
plays GitHub: its ``main`` holds one more commit than the project. The
network leg's ``fetch_commit`` is replaced by a copy of the clone's object
files, so no test uses the network or any credential.
"""

import json
import os
from pathlib import Path
import shutil
import subprocess
from types import SimpleNamespace
from unittest import mock

from llmtool import project_publish, task_advance

import test_project_publish_advance_2793 as base


class MainMovedTests(base._Base):
    def setUp(self):
        super().setUp()
        self.project.permissions.update(branch_push=True, pull_request_write=True)
        self.github_copy = self.fx.base / 'github'
        self.fx.plain('clone', '-q', '--no-hardlinks', str(self.fx.repo), str(self.github_copy),
                      cwd=self.fx.base)
        (self.github_copy / 'other.txt').write_text('merged by another\n', encoding='utf-8')
        self.fx.plain('add', 'other.txt', cwd=self.github_copy)
        self.fx.plain('commit', '-q', '-m', 'C', cwd=self.github_copy)
        self.moved = self.fx.plain('rev-parse', 'HEAD',
                                   cwd=self.github_copy).stdout.decode().strip()
        self.remote['main'] = self.moved
        self.fetch = self.copy_objects
        self.fetched, self.pushed, self.published, self.checked = [], [], [], []
        (self.fx.worktree / 'notes.txt').write_text('plain notes\n', encoding='utf-8')
        self.refs = self.read_refs()

    def read_refs(self):
        return self.fx.read('for-each-ref', '--format=%(refname) %(objectname)').splitlines()

    def copy_objects(self):
        source = self.github_copy / '.git' / 'objects'
        for path in source.rglob('*'):
            target = Path(self.fx.common) / 'objects' / path.relative_to(source)
            if path.is_file() and not target.exists():
                target.parent.mkdir(exist_ok=True)
                shutil.copy(path, target)

    def fetch_commit(self, *args):
        self.fetched.append(args)
        self.fetch()

    def push_commit(self, _root, _common, _slug, _origins, commit, branch):
        self.pushed.append((commit, branch))
        self.remote[branch] = commit

    def github(self, _root, args):
        repo = {'full_name': base.SLUG}
        answer = [] if 'GET' in args else {
            'number': 17, 'state': 'open', 'base': {'repo': repo, 'ref': 'main'},
            'head': {'repo': repo, 'ref': 'task', 'sha': self.remote['task']}}
        return SimpleNamespace(returncode=0, stdout=json.dumps(answer).encode())

    def local_check(self, *args, **kwargs):
        self.checked.append(args[0])
        return super().local_check(*args, **kwargs)

    def run_advance(self, call=task_advance.advance, **options):
        store = self.store(self.task())
        store.record_published_pr = lambda *args: self.published.append(args)
        with self.stand_ins(), \
                mock.patch.object(base.network, 'fetch_commit', side_effect=self.fetch_commit), \
                mock.patch.object(base.network, 'push_commit', side_effect=self.push_commit), \
                mock.patch.object(project_publish, 'project_publish_gh', side_effect=self.github):
            result = call(task_id=base.TASK_ID, store=store,
                          github_get=self.fail_if_called('github_get'), **options)
        self.assert_nothing_unprotected()
        return result

    def assert_published(self, result):
        head = self.fx.read('rev-parse', 'HEAD')
        self.assertEqual((result.get('pr'), result.get('head'), result['codes']), (17, head, []))
        # One commit over the Task's own start: main was not merged in.
        self.assertEqual(self.fx.read('log', '-1', '--format=%P'), self.fx.start)
        self.assertEqual(self.pushed, [(head, 'task')])
        self.assertEqual(self.published, [(base.TASK_ID, 17, head)])
        self.assertEqual(self.checked, [['make', 'test']])
        self.assertEqual(self.fx.registered_head(), head)
        # No other branch and no remote-tracking name moved or appeared.
        self.assertEqual(self.read_refs(), [
            f'refs/heads/task {head}' if ref.startswith('refs/heads/task ') else ref
            for ref in self.refs])

    def assert_published_nothing(self, result, code, head):
        self.assertEqual(result['codes'], [code])
        self.assertEqual(self.fx.read('rev-parse', 'HEAD'), head)
        self.assertFalse({'add', 'commit'} & set(self.subcommands()))
        self.assertEqual((self.recorded, self.pushed, self.published, self.checked),
                         ([], [], [], []))

    def test_moved_main_is_fetched_by_its_exact_commit_and_publish_goes_on(self):
        self.assert_published(self.run_advance(record_result_call=self.record_result))
        self.assertEqual(self.fetched, [
            (self.fx.root, self.fx.common, base.SLUG, [base.ORIGIN], self.moved)])

    def test_main_that_is_already_there_is_not_fetched(self):
        self.copy_objects()
        self.assert_published(self.run_advance(record_result_call=self.record_result))
        self.assertEqual(self.fetched, [])

    def test_failed_fetch_or_missing_commit_refuses_with_nothing_published(self):
        def fail():
            raise base.runner.ProjectGitError(base.runner.GIT_FAILED, exit_status=128)

        def fail_after_objects_arrived():
            self.copy_objects()
            fail()

        for fetch in (fail, lambda: None, fail_after_objects_arrived):
            with self.subTest(fetch=fetch.__name__):
                self.fetch = fetch
                self.fetched.clear()
                result = self.run_advance(record_result_call=self.record_result)
                self.assert_published_nothing(
                    result, 'PUBLISH_BINDING_UNAVAILABLE', self.fx.start)
                self.assertEqual([args[-1] for args in self.fetched], [self.moved])
                self.assertEqual(self.read_refs(), self.refs)

    def test_committed_file_out_of_scope_is_refused_beside_a_moved_main(self):
        (self.fx.worktree / 'outside.txt').write_text('outside\n', encoding='utf-8')
        self.fx.plain('add', 'outside.txt')
        self.fx.plain('-c', 'core.hooksPath=/dev/null', 'commit', '-q', '-m', 'outside')
        for name in self.fx.markers_left():  # left by the plain `git add` above
            os.unlink(self.fx.markers / name)
        head = self.fx.read('rev-parse', 'HEAD')
        result = self.run_advance(record_result_call=self.record_result)
        self.assert_published_nothing(result, 'PUBLISH_OUT_OF_SCOPE', head)
        # The other person's file on main is not counted as the Task's.
        self.assertEqual(result['out_of_scope_paths'], ['outside.txt'])
        self.assertEqual(len(self.fetched), 1)

    def test_plan_and_a_project_without_branch_push_fetch_nothing(self):
        self.assertEqual(self.run_advance(task_advance.plan_advance)['step'], 'PUBLISH')
        self.assertEqual((self.fetched, self.network_calls), ([], []))
        self.project.permissions['branch_push'] = False
        result = self.run_advance(record_result_call=self.record_result)
        self.assertEqual(result['codes'], ['PROJECT_PERMISSION_DENIED'])
        self.assertEqual((self.fetched, self.network_calls, self.pushed), ([], [], []))

    def test_task_of_llmtool_itself_does_not_fetch_the_named_main(self):
        calls = []

        def git(root, args):
            calls.append(args[0])
            if args[0] == 'ls-remote':
                listed = f'{self.moved}\trefs/heads/main\n' if args[-1].endswith('/main') else ''
                return SimpleNamespace(returncode=0, stdout=listed.encode())
            self.assertNotIn(args[0], ('fetch', 'add', 'commit', 'push'))
            return subprocess.run([base.GIT, *args], cwd=root, capture_output=True, check=False)

        d6 = {'root': self.fx.root, 'common_dir': self.fx.common, 'branch': 'task',
              'task_id': base.EXECUTOR, 'base_sha': self.fx.start,
              'recorded_result_head': self.fx.start}
        with mock.patch.object(task_advance.task_completion, 'ensure_main_commit',
                               side_effect=self.fail_if_called('ensure_main_commit')), \
                self.assertRaises(task_advance._PublishRefusal) as refused:
            task_advance._publish_task(
                self.task(project_id=None), d6, base.EXECUTOR, git_runner=git,
                gh_runner=self.fail_if_called('gh'),
                record_result_call=self.fail_if_called('record_result'))
        self.assertEqual(refused.exception.code, 'PUBLISH_BINDING_UNAVAILABLE')
        self.assertIn('ls-remote', calls)
        self.assertEqual(self.unprotected, [])
