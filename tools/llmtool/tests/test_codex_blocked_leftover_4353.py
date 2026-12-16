"""#4353: a Codex Developer run that ends BLOCKED leaves a clean D6.

A Codex run that ends blocked with edits inside its write paths has those
edits saved to a private file beside the Task store (with their digest) and
put back to the commit the run started from, so the next dispatch to the same
D6 passes its clean-tree check. The settle is done only when it is safe; when
it is not, the tree is left exactly as the run left it and the record carries
the cause. A finished result keeps its uncommitted diff, and a blocked run
with no edits is recorded as on main.
"""

import hashlib
import io
import json
import os
import stat
import subprocess
import tempfile
import unittest
from argparse import Namespace
from contextlib import redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from uuid import uuid4

from llmtool import gw_agent_partial_restore as partial_restore
from llmtool import task_completion
from llmtool import task_submission_cli
from llmtool.task_store import TaskStore
from review_trust_fixture import start_module as _start_trust_fixture
from review_trust_fixture import stop_module as _stop_trust_fixture
import test_task_codex_delegate as codex_fixture

DirectResult = task_submission_cli.codex_direct_developer.DirectResult
SAVED = partial_restore.CODEX_BLOCKED_EDITS_SAVED
DIRTY = partial_restore.CODEX_BLOCKED_D6_DIRTY
EDITED = 'VALUE = 2\n'
ORIGINAL = 'VALUE = 1\n'


def setUpModule():
    _start_trust_fixture()


def tearDownModule():
    _stop_trust_fixture()


REASON = 'a needed file is outside the write list'
# Ordinary text that the mocked screen below treats as refused (Owner #763 A:
# no credential-shaped string; the screen function is injected instead).
SCREEN_REFUSES = 'text the fixture screen refuses'


def _result(status, cleanup_status='CONFIRMED', *, summary=None, blocked_reason=None):
    return DirectResult(
        status=status,
        summary=summary or ('stopped here' if status == 'BLOCKED' else 'updated'),
        tests=(), self_review='checked',
        blocked_reason=(blocked_reason or REASON) if status == 'BLOCKED' else None,
        exit_code=0, thread_id=str(uuid4()), stdout_sha256='a' * 64, elapsed_ms=1,
        cleanup_status=cleanup_status, usage=None)


def _fixture_screen(real):
    """The text screen with one ordinary fixture text marked as refused."""
    def screen(value):
        if type(value) is str and SCREEN_REFUSES in value:
            return True
        return real(value)
    return screen


class CodexBlockedLeftoverTests(unittest.TestCase):
    """Through run_task_codex_delegate, on the registered D6 fixture."""

    setUp = codex_fixture.CodexDelegateTests.setUp
    _git = codex_fixture.CodexDelegateTests._git
    _completion_git = staticmethod(codex_fixture.CodexDelegateTests._completion_git)
    _registered_worktree = codex_fixture.CodexDelegateTests._registered_worktree
    _task = codex_fixture.CodexDelegateTests._task
    _fake_codex = codex_fixture.CodexDelegateTests._fake_codex
    _wait_for_release = codex_fixture.CodexDelegateTests._wait_for_release
    _dispatch = codex_fixture.CodexDelegateTests._dispatch

    def _run(self, status, *, edit=EDITED, cleanup_status='CONFIRMED', **texts):
        task = self._task()

        def codex(**_kwargs):
            if edit is not None:
                path = self.root / 'src.py'
                (path.write_bytes if type(edit) is bytes else path.write_text)(edit)
            return _result(status, cleanup_status, **texts)

        with redirect_stdout(io.StringIO()):
            code, saved, callback = self._dispatch(task, codex_error=codex)
        return task, code, saved['developer'], callback

    def _saved_file(self, task, developer):
        return partial_restore.codex_blocked_state_path(
            self.store, task['task_id'], developer['assignment_id'])

    def _next_dispatch_binding(self):
        """The clean-tree check every later dispatch to this D6 runs first."""
        args = Namespace(executor_task='executor-task-1')
        original_cwd = os.getcwd()
        try:
            os.chdir(self.root)
            with patch.object(task_completion, '_git', side_effect=self._completion_git):
                return task_submission_cli._delegate_d6_binding(args)
        finally:
            os.chdir(original_cwd)

    def _status(self):
        return self._git('status', '--porcelain', '--untracked-files=all')

    def test_blocked_edits_are_saved_and_the_next_dispatch_passes_the_clean_tree_check(self):
        task, code, developer, callback = self._run('BLOCKED')
        self.assertEqual(code, 1)
        callback.assert_not_called()
        self.assertEqual(developer['state'], 'DEVELOPER_OUTCOME_UNKNOWN')
        self.assertEqual(developer['error_code'], 'CODEX_BLOCKED')
        self.assertEqual(developer['execution']['status'], 'BLOCKED')
        self.assertEqual(developer['blocked_reason'], 'a needed file is outside the write list')
        # The record points to the saved diff.
        self.assertEqual(developer['error_cause'], SAVED)
        self.assertNotIn('error_cause_detail', developer)
        # No uncommitted change; HEAD is the start commit.
        self.assertEqual(self._status(), '')
        self.assertEqual((self.root / 'src.py').read_text(), ORIGINAL)
        self.assertEqual(self._git('rev-parse', 'HEAD'), self.source_sha)
        # The saved diff exists, private, with its digest.
        saved_file = self._saved_file(task, developer)
        self.assertEqual(saved_file.parent, self.base / partial_restore.CODEX_BLOCKED_DIR_NAME)
        self.assertEqual(stat.S_IMODE(saved_file.stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(saved_file.parent.stat().st_mode), 0o700)
        payload = json.loads(saved_file.read_text())
        self.assertEqual(payload['task_id'], task['task_id'])
        self.assertEqual(payload['assignment_id'], developer['assignment_id'])
        self.assertEqual(payload['start_head'], self.source_sha)
        self.assertEqual(payload['paths'], [{'path': 'src.py', 'change': 'changed'}])
        self.assertIn('+' + EDITED, payload['diff'])
        self.assertEqual(payload['diff_sha256'],
                         hashlib.sha256(payload['diff'].encode('utf-8')).hexdigest())
        # A following dispatch to the same D6 passes the clean-tree check.
        registration, snapshot = self._next_dispatch_binding()
        self.assertEqual(registration.task_id, 'executor-task-1')
        self.assertEqual(snapshot.head, self.source_sha)

    def test_a_settle_that_cannot_be_done_leaves_the_tree_and_records_the_cause(self):
        private = self.base / partial_restore.CODEX_BLOCKED_DIR_NAME
        for index, (label, edit, cleanup, shared_dir, detail) in enumerate((
                ('run end not confirmed', EDITED, 'UNKNOWN', False,
                 'CODEX_SETTLE_RUN_END_UNCONFIRMED'),
                ('content is not text', b'VALUE = 2\x00\n', 'CONFIRMED', False,
                 'CODEX_SETTLE_CONTENT_NOT_TEXT'),
                # The save directory is not owner-only, so the save is refused.
                ('save failed', EDITED, 'CONFIRMED', True,
                 'CODEX_SETTLE_SAVE_FAILED'))):
            with self.subTest(label=label):
                # A new Task store per case: the store binds the D6 to one Task.
                self.store = TaskStore(self.base / f'tasks-{index}')
                (self.root / 'src.py').write_text(ORIGINAL)
                self.assertEqual(self._status(), '')
                if shared_dir:
                    private.mkdir(mode=0o755)
                    private.chmod(0o755)
                task, _code, developer, _callback = self._run(
                    'BLOCKED', edit=edit, cleanup_status=cleanup)
                self.assertEqual(developer['error_code'], 'CODEX_BLOCKED')
                self.assertEqual(developer['error_cause'], DIRTY)
                self.assertEqual(developer['error_cause_detail'], detail)
                expected = edit if type(edit) is bytes else edit.encode('utf-8')
                self.assertEqual((self.root / 'src.py').read_bytes(), expected)
                self.assertFalse(self._saved_file(task, developer).exists())
                # The dirty D6 is still refused by the next dispatch's check.
                with self.assertRaises(task_submission_cli.LLMToolError):
                    self._next_dispatch_binding()

    def test_a_run_with_a_text_the_screen_refused_is_not_settled(self):
        screen = _fixture_screen(task_submission_cli._emitted_sensitive)
        for index, (label, texts) in enumerate((
                ('blocked reason', {'blocked_reason': SCREEN_REFUSES}),
                ('other text', {'summary': SCREEN_REFUSES}))):
            with self.subTest(label=label):
                self.store = TaskStore(self.base / f'refused-{index}')
                (self.root / 'src.py').write_text(ORIGINAL)
                self.assertEqual(self._status(), '')
                with patch.object(task_submission_cli, '_emitted_sensitive',
                                  side_effect=screen):
                    task, code, developer, callback = self._run('BLOCKED', **texts)
                self.assertEqual(code, 1)
                callback.assert_not_called()
                # The blocked outcome as on main, without a refused reason.
                self.assertEqual(developer['state'], 'DEVELOPER_OUTCOME_UNKNOWN')
                self.assertEqual(developer['error_code'], 'CODEX_BLOCKED')
                if 'blocked_reason' in texts:
                    self.assertNotIn('blocked_reason', developer)
                else:
                    self.assertEqual(developer['blocked_reason'], REASON)
                    self.assertNotIn('summary', developer.get('reported', {}))
                self.assertNotIn('error_cause', developer)
                self.assertNotIn('error_cause_detail', developer)
                # The tree is left as the run left it; nothing was saved.
                self.assertEqual((self.root / 'src.py').read_text(), EDITED)
                self.assertFalse(self._saved_file(task, developer).exists())

    def test_a_restore_that_fails_keeps_the_saved_diff_and_records_the_cause(self):
        with patch.object(partial_restore, '_restore_one',
                          side_effect=partial_restore._Refused):
            task, code, developer, _callback = self._run('BLOCKED')
        self.assertEqual(code, 1)
        self.assertEqual(developer['error_code'], 'CODEX_BLOCKED')
        self.assertEqual(developer['error_cause'], DIRTY)
        self.assertEqual(developer['error_cause_detail'], 'CODEX_SETTLE_RESTORE_FAILED')
        self.assertEqual((self.root / 'src.py').read_text(), EDITED)
        # Every edit of the run is in the saved diff, where the record says.
        payload = json.loads(self._saved_file(task, developer).read_text())
        self.assertEqual(payload['paths'], [{'path': 'src.py', 'change': 'changed'}])
        self.assertIn('+' + EDITED, payload['diff'])
        self.assertEqual(payload['diff_sha256'],
                         hashlib.sha256(payload['diff'].encode('utf-8')).hexdigest())
        # The next dispatch is refused by the clean-tree check, as on main.
        with self.assertRaises(task_submission_cli.LLMToolError):
            self._next_dispatch_binding()

    def test_a_finished_result_keeps_its_uncommitted_diff(self):
        task, code, developer, callback = self._run('DONE')
        self.assertEqual(code, 0)
        callback.assert_called_once()
        self.assertEqual(developer['state'], 'DEVELOPER_RESPONDED')
        self.assertNotIn('error_cause', developer)
        self.assertIn('+' + EDITED, developer['artifact'])
        self.assertEqual((self.root / 'src.py').read_text(), EDITED)
        self.assertEqual(self._status(), 'M src.py')
        self.assertFalse((self.base / partial_restore.CODEX_BLOCKED_DIR_NAME).exists())

    def test_a_blocked_run_with_no_edits_is_recorded_as_on_main(self):
        task, code, developer, callback = self._run('BLOCKED', edit=None)
        self.assertEqual(code, 1)
        callback.assert_not_called()
        self.assertEqual(developer['state'], 'DEVELOPER_OUTCOME_UNKNOWN')
        self.assertEqual(developer['error_code'], 'CODEX_BLOCKED')
        self.assertEqual(developer['blocked_reason'], 'a needed file is outside the write list')
        self.assertNotIn('error_cause', developer)
        self.assertNotIn('error_cause_detail', developer)
        self.assertIsNone(developer['artifact'])
        self.assertEqual(self._status(), '')
        self.assertFalse((self.base / partial_restore.CODEX_BLOCKED_DIR_NAME).exists())


class SettleCodexBlockedTests(unittest.TestCase):
    """The settle step itself on a temporary repository."""

    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix='codex-blocked-settle-')
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name).resolve()
        self.root = self.base / 'repo'
        self.root.mkdir()
        self.store = SimpleNamespace(root=self.base / 'tasks')
        self.git('init', '-b', 'main')
        self.git('config', 'user.name', 'Fixture')
        self.git('config', 'user.email', 'fixture@example.invalid')
        for name in ('changed.py', 'kept.py', 'other.py'):
            (self.root / name).write_text(name + ' original\n')
        self.git('add', '.')
        self.git('commit', '-m', 'base')
        self.head = self.git('rev-parse', 'HEAD')

    def git(self, *args):
        return subprocess.run(['git', *args], cwd=self.root, check=True,
                              capture_output=True, text=True).stdout.strip()

    def settle(self, write_paths, *, start_head=None, run_ended=True):
        with patch.object(task_completion, '_git',
                          side_effect=codex_fixture.CodexDelegateTests._completion_git):
            return partial_restore.settle_codex_blocked(
                self.store, task_id='task1', assignment_id='assign1', root=str(self.root),
                start_head=start_head or self.head, write_paths=write_paths,
                run_ended=run_ended)

    def test_only_the_runs_changed_write_path_files_are_put_back(self):
        (self.root / 'changed.py').write_text('changed.py edited\n')
        (self.root / 'created.py').write_text('created by the run\n')
        # Outside the write paths: never read, saved or put back here.
        (self.root / 'other.py').write_text('other.py edited outside\n')
        (self.root / 'untracked.txt').write_text('left alone\n')
        kept_before = os.stat(self.root / 'kept.py')
        outcome = self.settle(['changed.py', 'created.py', 'kept.py'])
        self.assertEqual(outcome[0], SAVED)
        self.assertEqual((self.root / 'changed.py').read_text(), 'changed.py original\n')
        self.assertFalse((self.root / 'created.py').exists())
        kept_after = os.stat(self.root / 'kept.py')
        self.assertEqual((kept_after.st_ino, kept_after.st_mtime_ns),
                         (kept_before.st_ino, kept_before.st_mtime_ns))
        self.assertEqual((self.root / 'other.py').read_text(), 'other.py edited outside\n')
        self.assertEqual((self.root / 'untracked.txt').read_text(), 'left alone\n')
        self.assertEqual(self.git('rev-parse', 'HEAD'), self.head)
        self.assertEqual(self.git('diff', '--cached', '--name-only'), '')
        payload = json.loads(partial_restore.codex_blocked_state_path(
            self.store, 'task1', 'assign1').read_text())
        self.assertEqual(payload['paths'], [{'path': 'changed.py', 'change': 'changed'},
                                            {'path': 'created.py', 'change': 'created'}])
        self.assertNotIn('other.py', payload['diff'])
        self.assertEqual(outcome[1], payload['diff_sha256'])

    def test_a_moved_head_leaves_every_file_as_the_run_left_it(self):
        (self.root / 'changed.py').write_text('changed.py edited\n')
        parent = self.head
        (self.root / 'kept.py').write_text('kept.py committed\n')
        self.git('commit', '-m', 'moved', '--', 'kept.py')
        self.assertEqual(self.settle(['changed.py'], start_head=parent),
                         (DIRTY, 'D6_HEAD_MOVED'))
        self.assertEqual((self.root / 'changed.py').read_text(), 'changed.py edited\n')
        self.assertFalse(partial_restore.codex_blocked_state_path(
            self.store, 'task1', 'assign1').exists())

    def test_a_diff_the_screen_refuses_leaves_every_file_as_the_run_left_it(self):
        (self.root / 'changed.py').write_text('changed.py edited\n')
        # The screen function is injected (Owner #763 A): no sensitive text.
        with patch.object(partial_restore, '_emitted_sensitive', return_value=True):
            self.assertEqual(self.settle(['changed.py']), (DIRTY, 'DIFF_SENSITIVE'))
        self.assertEqual((self.root / 'changed.py').read_text(), 'changed.py edited\n')
        self.assertFalse((self.base / partial_restore.CODEX_BLOCKED_DIR_NAME).exists())

    def test_a_restore_that_fails_part_way_touches_no_further_file(self):
        (self.root / 'changed.py').write_text('changed.py edited\n')
        (self.root / 'created.py').write_text('created by the run\n')
        (self.root / 'other.py').write_text('other.py edited\n')
        real_restore = partial_restore._restore_one
        calls = []

        def restore_one(root_fd, parts, change, mode, blob):
            calls.append('/'.join(parts))
            if len(calls) == 2:
                raise partial_restore._Refused
            return real_restore(root_fd, parts, change, mode, blob)

        with patch.object(partial_restore, '_restore_one', side_effect=restore_one):
            outcome = self.settle(['changed.py', 'created.py', 'other.py'])
        self.assertEqual(outcome, (DIRTY, 'RESTORE_FAILED'))
        # Stopped at the failing step: nothing after it was touched.
        self.assertEqual(calls, ['changed.py', 'created.py'])
        self.assertEqual((self.root / 'changed.py').read_text(), 'changed.py original\n')
        self.assertEqual((self.root / 'created.py').read_text(), 'created by the run\n')
        self.assertEqual((self.root / 'other.py').read_text(), 'other.py edited\n')
        # The saved diff, made before the first put-back, holds every edit.
        payload = json.loads(partial_restore.codex_blocked_state_path(
            self.store, 'task1', 'assign1').read_text())
        self.assertEqual(payload['paths'], [{'path': 'changed.py', 'change': 'changed'},
                                            {'path': 'created.py', 'change': 'created'},
                                            {'path': 'other.py', 'change': 'changed'}])
        for line in ('+changed.py edited', '+created by the run', '+other.py edited'):
            self.assertIn(line, payload['diff'])
        self.assertEqual(payload['diff_sha256'],
                         hashlib.sha256(payload['diff'].encode('utf-8')).hexdigest())

    def test_no_edit_in_the_write_paths_gives_nothing_to_record(self):
        (self.root / 'other.py').write_text('other.py edited outside\n')
        self.assertIsNone(self.settle(['changed.py']))
        self.assertFalse((self.base / partial_restore.CODEX_BLOCKED_DIR_NAME).exists())


if __name__ == '__main__':
    unittest.main()
