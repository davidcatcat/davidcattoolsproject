"""#2793: two registered projects work in turn in one shared Task store.

Both projects are registered in a throwaway home and chosen as a user chooses
them, by LLMTOOL_PROJECT. Their Tasks carry the same Issue number, branch name,
pull request number and commits; only the worktree names differ. Every command
opens the default store of that home again, as a new process would.

The selection, the store, the worktree record reads, the check records and the
merge decision are the real ones. Stand-ins: the Git reads of a worktree, the
GitHub answers and the outcome of the check command. Starting a program or
opening a connection fails the test.
"""

import contextlib
import io
import json
import os
import socket
import subprocess
import unittest
from types import SimpleNamespace
from unittest import mock

import review_trust_fixture
import test_project_active_selection_2793 as selection_fixture
import test_trust
import worker_policy_fixture
from llmtool import (github_identity, project_check_store, project_publish, task_completion,
                     task_submission_cli as cli, trust)
from llmtool.errors import LLMToolError
from llmtool.local_check_runner import STATUS_EXITED, LocalCheckResult, StreamDigest
from llmtool.task_store import TaskStore

ISSUE = 2793
PR = 7
BRANCH = 'issue-2793'
BASE = 'a' * 40
HEAD = 'c' * 40
MERGED = 'd' * 40
CHECK = 'unit'
READ_PATH = 'tools/llmtool/tests/test_sample.py'
WRITE_PATH = 'sample.py'
NO_EVIDENCE = 'PROJECT_MERGE_RECORD_INVALID'


class TwoProjectsOneStoreTests(test_trust.TrustFixture, unittest.TestCase):
    def setUp(self):
        super().setUp()
        self.enterContext(mock.patch.dict(os.environ, {'HOME': str(self.home)}))
        for name in ('XDG_CONFIG_HOME', 'XDG_STATE_HOME', 'CLAUDE_CODE_SESSION_ID',
                     'CODEX_THREAD_ID', trust.PROJECT_ENV):
            os.environ.pop(name, None)
        self.enterContext(mock.patch.object(
            trust.pwd, 'getpwuid', return_value=SimpleNamespace(pw_dir=str(self.home))))
        if self.allow_root:
            self.enterContext(mock.patch.object(
                trust, 'load_trust', wraps=lambda: test_trust.load_trust(_allow_root=True)))
        # llmtool's own trust: the policy names this repository as its evidence.
        slug = review_trust_fixture.OWNER_SLUG
        self.data['repository'].update(
            slug=slug, allowed_origins=[f'https://github.com/{slug}.git'])
        self._write()
        worker_policy_fixture.install(self)
        # The machine setting a user writes when no formal review is required.
        setting = self.trust_dir / 'formal-review.json'
        setting.write_text('{"formal_review": "not_required"}', encoding='utf-8')
        self.enterContext(mock.patch.object(
            github_identity, 'ai_login', return_value='example'))
        self.stand_ins()
        self.projects = {}
        self.worktrees = {key: self.add_project(key) for key in ('alpha', 'beta')}

    def stand_ins(self):
        self.outside = []

        def refuse(*args, **_kwargs):
            self.outside.append(args)
            raise OSError('no program and no connection in this test')

        # Checked at the end too: a caller may turn the error into a refusal.
        self.addCleanup(lambda: self.assertEqual(self.outside, []))
        self.enterContext(mock.patch.object(subprocess, 'Popen', side_effect=refuse))
        self.enterContext(mock.patch.object(socket.socket, 'connect', side_effect=refuse))
        self.enterContext(mock.patch.object(
            task_completion, 'collect_git_snapshot', side_effect=lambda root: SimpleNamespace(
                root=root, common_dir=self.common_dir(self.selected()), branch=BRANCH,
                head=HEAD, clean=True)))
        self.enterContext(mock.patch.object(
            task_completion, '_git', return_value=WRITE_PATH.encode() + b'\0'))
        self.enterContext(mock.patch.object(
            project_publish, 'read_worktree_status',
            return_value=project_publish.WorktreeStatus(BRANCH, HEAD, True)))
        self.github_calls = []
        self.merged_by_hand = False
        self.enterContext(mock.patch.object(
            project_publish, 'project_publish_gh', side_effect=self.github))

    def github(self, _root, args):
        """The answers of the selected project's repository about its PR."""
        path = f'repos/example/{self.selected()}/pulls/{PR}'
        self.github_calls.append((args[1], args[3]))
        repo = {'full_name': 'example/' + self.selected()}
        answer = {
            (path, 'GET'): {'number': PR, 'merged': self.merged_by_hand,
                            'state': 'closed' if self.merged_by_hand else 'open',
                            'merge_commit_sha': MERGED if self.merged_by_hand else None,
                            'base': {'ref': 'main', 'repo': repo},
                            'head': {'ref': BRANCH, 'sha': HEAD, 'repo': repo}},
            (path + '/files?per_page=100', 'GET'): [{'filename': WRITE_PATH}],
            (path + '/merge', 'PUT'): {'merged': True, 'sha': MERGED},
        }[args[1], args[3]]
        return SimpleNamespace(returncode=0, stdout=json.dumps(answer).encode())

    def add_project(self, key):
        """Register one project and write the record of its one worktree."""
        workspace = self.workspace / key
        root = workspace / 'tasks' / (key + '-worktree')
        for folder in (workspace, root.parent, root):
            folder.mkdir(mode=0o700)
        selection_fixture.SelectionTests.register(
            self, key, workspace_root=str(workspace), tasks_root=str(root.parent),
            permissions=dict.fromkeys(('worktree_write', 'branch_push', 'pull_request_write',
                                       'issue_write', 'merge'), True),
            checks=[{'name': CHECK, 'mode': 'local', 'command': ['make', 'test']}])
        records = self.home / key / '.git' / 'llmtool-worktrees'
        records.parent.mkdir(mode=0o700)
        records.mkdir(mode=0o700)
        info = root.stat()
        path = records / (root.name + '.json')
        path.write_text(json.dumps({
            'schema_version': 1, 'task_id': root.name, 'project_id': key,
            'llmtool_environment': 'NONE_PROJECT_WORKTREE',
            'state': 'ACTIVE', 'lock_state': 'LOCKED',
            'trusted_agent_id': 'claude-developer', 'session_ref': 'session-' + key,
            'native_session_id': 'native-' + key, 'root_realpath': str(root),
            'git_common_dir': self.common_dir(key), 'branch': BRANCH,
            'base_sha': BASE, 'head_sha': HEAD,
            'physical_identity': {'device': info.st_dev, 'inode': info.st_ino,
                                  'uid': info.st_uid}}), encoding='utf-8')
        path.chmod(0o600)
        return root.name

    def common_dir(self, key):
        return str(self.home / key / '.git')

    # -- the user's steps ----------------------------------------------------

    def select(self, key):
        os.environ[trust.PROJECT_ENV] = key

    def selected(self):
        return os.environ[trust.PROJECT_ENV]

    def command(self, run, **args):
        """Run one Task command on the default store; return its JSON answer."""
        with contextlib.redirect_stdout(io.StringIO()) as output:
            self.exit_code = run(SimpleNamespace(**args))
        return json.loads(output.getvalue())

    def record_pm(self):
        response = {'schema_version': 1, 'summary': 'Ready.', 'developer_assignment': {
            'route': 'claude', 'risk': 'LOW', 'goal': 'Do task.',
            'acceptance': ['A test passes.']}}
        return cli.run_task_record_pm(
            SimpleNamespace(issue=ISSUE), return_record=True,
            input_stream=io.StringIO(json.dumps(
                {'request': 'Do task.', 'response': json.dumps(response)})))

    def bind(self, task):
        key = self.selected()
        self.command(cli.run_task_claude_bind_checked, task_id=task['task_id'],
                     executor_task=self.worktrees[key], common_dir=self.common_dir(key),
                     read_path=[READ_PATH, WRITE_PATH], write_path=[WRITE_PATH], owner_ref=None,
                     pm_session=task['pm_session_id'])
        self.assertEqual(self.exit_code, 0)

    def finish_developer(self, task):
        """The Developer's result, and the pull request of its commit."""
        self.command(cli.run_task_claude_result, task_id=task['task_id'],
                     pm_session=task['pm_session_id'],
                     executor_task=self.worktrees[self.selected()], head=HEAD)
        self.assertEqual(self.exit_code, 0)
        TaskStore().record_published_pr(task['task_id'], PR, HEAD)

    def check_keys(self, task):
        return self.selected(), task['task_id'], HEAD, trust.load_trust().sha256

    def pass_checks(self, task):
        keys = self.check_keys(task)
        claim = project_check_store.claim_project_check_record(*keys, [CHECK])
        self.assertEqual(claim.action, project_check_store.CLAIM_RUN)
        stream = StreamDigest('0' * 64, 0, 0, 0)
        project_check_store.save_project_check_result(
            *keys, CHECK, LocalCheckResult(STATUS_EXITED, 0, 0.0, stream, stream))
        project_check_store.save_project_check_decision(
            *keys, project_check_store.DECISION_PASSED)

    def advance(self, task):
        return self.command(cli.run_task_advance, task_id=task['task_id'],
                            pm_session=task['pm_session_id'])

    # -- what is looked at ---------------------------------------------------

    def listed(self):
        answer = self.command(cli.run_task_status, pm_session=None, limit=20, json=True)
        self.assertEqual(answer['unreadable'], 0)
        return {item['task_id']: item['state'] for item in answer['tasks']}

    def show(self, task):
        return self.command(cli.run_task_show, task_id=task['task_id'])

    def stored(self, task):
        return (TaskStore().root / (task['task_id'] + '.json')).read_bytes()

    @contextlib.contextmanager
    def changes_only(self, task, other):
        """The block writes ``task`` and leaves ``other`` byte for byte the same."""
        before, other_before = self.stored(task), self.stored(other)
        yield
        self.assertNotEqual(self.stored(task), before)
        self.assertEqual(self.stored(other), other_before)

    def assert_merged(self, answer):
        self.assertEqual((answer['step'], answer['codes']), ('PROJECT_MERGED', []))

    # -- the story -----------------------------------------------------------

    def test_second_project_begins_while_the_first_is_open_and_both_end(self):
        self.select('alpha')
        first = self.record_pm()

        self.select('beta')
        self.assertEqual(self.listed(), {})
        second = self.record_pm()
        self.assertEqual(self.listed(), {second['task_id']: 'RUNNING'})
        with self.assertRaises(LLMToolError) as caught:
            self.show(first)
        self.assertEqual(caught.exception.task_store_error_code, 'PROJECT_CONTEXT_MISMATCH')

        self.select('alpha')
        with self.changes_only(first, second):
            self.bind(first)
        self.select('beta')
        with self.changes_only(second, first):
            self.bind(second)

        for key, task in (('alpha', first), ('beta', second)):
            self.select(key)
            self.assertEqual(self.listed(), {task['task_id']: 'RUNNING'})
            shown = self.show(task)
            self.assertEqual(shown['task_id'], task['task_id'])
            stored = TaskStore().get(task['task_id'])
            self.assertEqual(stored['project_id'], key)
            self.assertEqual(stored['issue'], ISSUE)
            self.assertEqual(stored['completion']['executor_task_id'], key + '-worktree')
            self.assertEqual(stored['completion']['evidence']['branch'], BRANCH)

        self.select('alpha')
        with self.changes_only(first, second):
            self.finish_developer(first)
            self.pass_checks(first)
            self.assert_merged(self.advance(first))
        self.assertEqual(self.listed(), {first['task_id']: 'COMPLETED'})

        self.select('beta')
        self.assertEqual(self.listed(), {second['task_id']: 'RUNNING'})
        with self.changes_only(second, first):
            self.finish_developer(second)
            self.pass_checks(second)
            self.assert_merged(self.advance(second))
        self.assertEqual(self.listed(), {second['task_id']: 'COMPLETED'})
        # Each merge went to its own project's repository.
        self.assertEqual(
            [path for path, method in self.github_calls if method == 'PUT'],
            [f'repos/example/{key}/pulls/{PR}/merge' for key in ('alpha', 'beta')])

    def test_check_record_of_one_project_is_no_evidence_for_the_other(self):
        tasks = {}
        for key in ('alpha', 'beta'):
            self.select(key)
            tasks[key] = self.record_pm()
            self.bind(tasks[key])
            self.finish_developer(tasks[key])
        self.select('alpha')
        self.pass_checks(tasks['alpha'])
        passed = project_check_store.project_check_record_path(
            *self.check_keys(tasks['alpha'])).read_bytes()

        def refused():
            before = self.stored(tasks['beta'])
            answer = self.advance(tasks['beta'])
            self.assertEqual((answer['step'], answer['codes']), ('REFUSED', [NO_EVIDENCE]))
            self.assertEqual(self.stored(tasks['beta']), before)

        # The same commit has passed, but for the first project only.
        self.select('beta')
        refused()

        # In the second project's own place the record is still the first one's,
        # also when nothing but the project tells the two apart.
        keys = self.check_keys(tasks['beta'])
        project_check_store.claim_project_check_record(*keys, [CHECK])
        place = project_check_store.project_check_record_path(*keys)
        only_project_differs = json.dumps(dict(
            json.loads(passed), task=keys[1], trust_digest=keys[3])).encode()
        for raw in (passed, only_project_differs):
            place.write_bytes(raw)
            with self.assertRaises(project_check_store.ProjectCheckStoreError) as caught:
                project_check_store.load_project_check_record(*keys)
            self.assertEqual(caught.exception.code,
                             project_check_store.PROJECT_CHECK_MISMATCHED)
            refused()
        # The pull request was only read, and only the second project's own.
        self.assertEqual(set(self.github_calls), {(f'repos/example/beta/pulls/{PR}', 'GET')})

        # The first project's own evidence still counts for it.
        self.select('alpha')
        self.assert_merged(self.advance(tasks['alpha']))

    def test_merge_by_hand_is_stored_for_its_own_task_after_a_lost_record(self):
        tasks = {}
        for key in ('beta', 'alpha'):
            self.select(key)
            tasks[key] = self.record_pm()
            self.bind(tasks[key])
            self.finish_developer(tasks[key])
        task_id = tasks['alpha']['task_id']
        claim = dict(pr=PR, head_sha=HEAD, state='CLAIMED',
                     claimed_at='2026-12-19T00:00:00.000000+00:00')
        for state in ('CLAIMED', 'UNKNOWN'):
            stored = TaskStore().get(task_id)
            TaskStore().compare_and_update(
                task_id, expected={'record_sha256': stored['record_sha256']},
                merge_attempt=dict(claim, state=state))
        self.merged_by_hand = True
        with self.changes_only(tasks['alpha'], tasks['beta']):
            self.assertEqual(self.advance(tasks['alpha'])['step'], 'PROJECT_MERGE_FOUND')
        self.assertEqual(self.listed(), {task_id: 'COMPLETED'})
        stored = TaskStore().get(task_id)
        self.assertEqual(stored['merge_attempt']['state'], 'MERGED')
        self.assertEqual(stored['publish_operations'][-1]['outcome'], 'PROJECT_MERGE_FOUND')
        self.assertEqual(self.advance(tasks['alpha'])['codes'], ['PROJECT_MERGE_DONE'])
        self.assertEqual({method for _path, method in self.github_calls}, {'GET'})


if __name__ == '__main__':
    unittest.main()
