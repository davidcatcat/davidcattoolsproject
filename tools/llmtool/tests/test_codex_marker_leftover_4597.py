"""#4597: a Codex marker stop settles edits the way a BLOCKED result does.

A Codex run whose reply starts with BLOCKED: or SPEC_MISMATCH: stops with
CODEX_BLOCKED_RESULT and, on main, leaves its write-path edits in the D6 with
no settle. Those edits are saved to the same private file with their digest
and the D6 is put back to the run's start commit under the same conditions as
the #4353 CODEX_BLOCKED settle; otherwise the tree is left as the run left it
and the record carries the fixed dirty cause.
"""

import hashlib
import io
import json
import os
import stat
import unittest
from argparse import Namespace
from contextlib import redirect_stdout
from pathlib import Path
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
DirectCodexError = task_submission_cli.codex_direct_developer.DirectCodexError
SAVED = partial_restore.CODEX_BLOCKED_EDITS_SAVED
DIRTY = partial_restore.CODEX_BLOCKED_D6_DIRTY
EDITED = 'VALUE = 2\n'
ORIGINAL = 'VALUE = 1\n'
SCREEN_REFUSES = 'text the fixture screen refuses'


def setUpModule():
    _start_trust_fixture()


def tearDownModule():
    _stop_trust_fixture()


def _fixture_screen(real):
    """The text screen with one ordinary fixture text marked as refused."""
    def screen(value):
        if type(value) is str and SCREEN_REFUSES in value:
            return True
        return real(value)
    return screen


class CodexMarkerLeftoverTests(unittest.TestCase):
    """Through run_task_codex_delegate, on the registered D6 fixture."""

    setUp = codex_fixture.CodexDelegateTests.setUp
    _git = codex_fixture.CodexDelegateTests._git
    _completion_git = staticmethod(codex_fixture.CodexDelegateTests._completion_git)
    _task = codex_fixture.CodexDelegateTests._task
    _registered_worktree = codex_fixture.CodexDelegateTests._registered_worktree
    _fake_codex = codex_fixture.CodexDelegateTests._fake_codex
    _dispatch = codex_fixture.CodexDelegateTests._dispatch

    def _marker_reply(self, reply):
        task = self._task()

        def codex(**_kwargs):
            (self.root / 'src.py').write_text(EDITED)
            return DirectResult(
                status='DONE', summary=reply, tests=(), self_review='checked',
                blocked_reason=None, exit_code=0, thread_id=str(uuid4()),
                stdout_sha256='a' * 64, elapsed_ms=1, cleanup_status='CONFIRMED',
                usage=None)

        with redirect_stdout(io.StringIO()):
            code, saved, callback = self._dispatch(task, codex_error=codex)
        return task, code, saved['developer'], callback

    def _marker_error(self, final_message, *, error_code='CODEX_FINAL_JSON_INVALID'):
        task = self._task()

        def codex(**_kwargs):
            (self.root / 'src.py').write_text(EDITED)
            raise DirectCodexError(
                error_code, attempted=True, process_exit_code=0,
                stdout_sha256='a' * 64, native_session_id=str(uuid4()),
                cleanup_status='CONFIRMED', final_message=final_message)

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

    def _assert_saved_clean(self, task, code, developer, callback, reply):
        self.assertEqual(code, 1)
        callback.assert_not_called()
        self.assertEqual(developer['state'], 'BLOCKED')
        self.assertEqual(developer['error_code'], 'CODEX_BLOCKED_RESULT')
        self.assertEqual(developer['reported'], {'summary': reply})
        self.assertEqual(developer['execution']['status'], 'BLOCKED')
        self.assertEqual(developer['error_cause'], SAVED)
        self.assertNotIn('error_cause_detail', developer)
        self.assertEqual(self._status(), '')
        self.assertEqual((self.root / 'src.py').read_text(), ORIGINAL)
        self.assertEqual(self._git('rev-parse', 'HEAD'), self.source_sha)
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
        registration, snapshot = self._next_dispatch_binding()
        self.assertEqual(registration.task_id, 'executor-task-1')
        self.assertEqual(snapshot.head, self.source_sha)

    def test_returned_marker_stop_saves_edits_and_the_next_dispatch_is_not_refused(self):
        reply = 'BLOCKED: Need another file.'
        task, code, developer, callback = self._marker_reply(reply)
        self._assert_saved_clean(task, code, developer, callback, reply)

    def test_recovery_marker_stop_saves_edits_and_the_next_dispatch_is_not_refused(self):
        reply = 'SPEC_MISMATCH: Need another file.'
        task, code, developer, callback = self._marker_error(reply)
        self._assert_saved_clean(task, code, developer, callback, reply)

    def test_marker_stop_with_unconfirmed_cleanup_leaves_the_tree_and_records_the_cause(self):
        task = self._task()

        def codex(**_kwargs):
            (self.root / 'src.py').write_text(EDITED)
            return DirectResult(
                status='DONE', summary='BLOCKED: Need another file.', tests=(),
                self_review='checked', blocked_reason=None, exit_code=0,
                thread_id=str(uuid4()), stdout_sha256='a' * 64, elapsed_ms=1,
                cleanup_status='UNKNOWN', usage=None)

        with redirect_stdout(io.StringIO()):
            code, saved, callback = self._dispatch(task, codex_error=codex)
        developer = saved['developer']
        self.assertEqual(code, 1)
        callback.assert_not_called()
        self.assertEqual(developer['state'], 'DEVELOPER_OUTCOME_UNKNOWN')
        self.assertEqual(developer['error_code'], 'CODEX_RESULT_PERSISTENCE_REJECTED')
        self.assertEqual(developer['error_cause'], DIRTY)
        self.assertEqual(developer['error_cause_detail'],
                         'CODEX_SETTLE_RUN_END_UNCONFIRMED')
        self.assertEqual((self.root / 'src.py').read_text(), EDITED)
        self.assertFalse(self._saved_file(task, developer).exists())
        with self.assertRaises(task_submission_cli.LLMToolError):
            self._next_dispatch_binding()

    def test_marker_stop_with_a_withheld_reply_keeps_the_tree_and_record_as_on_main(self):
        reply = 'BLOCKED: ' + SCREEN_REFUSES
        screen = _fixture_screen(task_submission_cli._emitted_sensitive)
        for index, (label, recovery) in enumerate((
                ('returned result', False), ('final-message recovery', True))):
            with self.subTest(label=label):
                self.store = TaskStore(self.base / f'marker-withheld-{index}')
                (self.root / 'src.py').write_text(ORIGINAL)
                task = self._task()
                with patch.object(task_submission_cli, '_emitted_sensitive',
                                  side_effect=screen), redirect_stdout(io.StringIO()):
                    if recovery:
                        def codex(**_kwargs):
                            (self.root / 'src.py').write_text(EDITED)
                            raise DirectCodexError(
                                'CODEX_FINAL_JSON_INVALID', attempted=True,
                                process_exit_code=0, stdout_sha256='a' * 64,
                                native_session_id=str(uuid4()),
                                cleanup_status='CONFIRMED', final_message=reply)
                    else:
                        def codex(**_kwargs):
                            (self.root / 'src.py').write_text(EDITED)
                            return DirectResult(
                                status='DONE', summary=reply, tests=(),
                                self_review='checked', blocked_reason=None,
                                exit_code=0, thread_id=str(uuid4()),
                                stdout_sha256='a' * 64, elapsed_ms=1,
                                cleanup_status='CONFIRMED', usage=None)
                    code, saved, callback = self._dispatch(task, codex_error=codex)
                developer = saved['developer']
                self.assertEqual(code, 1)
                callback.assert_not_called()
                self.assertEqual(developer['state'], 'BLOCKED')
                self.assertEqual(developer['error_code'], 'CODEX_BLOCKED_RESULT')
                self.assertEqual(developer['reported'],
                                 {'summary': task_submission_cli.CLAUDE_REPLY_WITHHELD})
                self.assertNotIn('error_cause', developer)
                self.assertNotIn('error_cause_detail', developer)
                self.assertEqual((self.root / 'src.py').read_text(), EDITED)
                self.assertFalse(self._saved_file(task, developer).exists())

    def test_marker_stop_with_edits_outside_the_write_list_keeps_the_rejection_in_both_branches(self):
        for label, recovery in (('returned result', False),
                                ('final-message recovery', True)):
            with self.subTest(label=label):
                self.store = TaskStore(
                    self.base / ('marker-outside-' + str(recovery)))
                (self.root / 'src.py').write_text(ORIGINAL)
                task = self._task()
                if recovery:
                    def codex(**_kwargs):
                        (self.root / 'src.py').write_text(EDITED)
                        (self.root / 'private.py').write_text(EDITED)
                        raise DirectCodexError(
                            'CODEX_FINAL_JSON_INVALID', attempted=True,
                            process_exit_code=0, stdout_sha256='a' * 64,
                            native_session_id=str(uuid4()),
                            cleanup_status='CONFIRMED',
                            final_message='BLOCKED: Need another file.')
                else:
                    def codex(**_kwargs):
                        (self.root / 'src.py').write_text(EDITED)
                        (self.root / 'private.py').write_text(EDITED)
                        return DirectResult(
                            status='DONE',
                            summary='BLOCKED: Need another file.', tests=(),
                            self_review='checked', blocked_reason=None,
                            exit_code=0, thread_id=str(uuid4()),
                            stdout_sha256='a' * 64, elapsed_ms=1,
                            cleanup_status='CONFIRMED', usage=None)
                with redirect_stdout(io.StringIO()):
                    code, saved, callback = self._dispatch(task, codex_error=codex)
                developer = saved['developer']
                self.assertEqual(code, 1)
                callback.assert_not_called()
                self.assertEqual(developer['state'], 'DEVELOPER_OUTPUT_REJECTED')
                self.assertEqual(developer['error_code'],
                                 'DEVELOPER_OUTPUT_OUT_OF_SCOPE')
                self.assertNotIn('error_cause', developer)
                self.assertNotIn('error_cause_detail', developer)
                self.assertEqual((self.root / 'src.py').read_text(), EDITED)
                self.assertEqual((self.root / 'private.py').read_text(), EDITED)
                self.assertFalse(self._saved_file(task, developer).exists())
                (self.root / 'private.py').unlink()

    def test_a_moved_head_is_refused_before_the_marker_stop_and_is_never_settled(self):
        task = self._task()

        def codex(**_kwargs):
            (self.root / 'src.py').write_text(EDITED)
            self._git('add', 'src.py')
            self._git('commit', '-m', 'moved marker run head')
            return DirectResult(
                status='DONE', summary='BLOCKED: Need another file.', tests=(),
                self_review='checked', blocked_reason=None, exit_code=0,
                thread_id=str(uuid4()), stdout_sha256='a' * 64, elapsed_ms=1,
                cleanup_status='CONFIRMED', usage=None)

        with redirect_stdout(io.StringIO()):
            code, saved, callback = self._dispatch(task, codex_error=codex)
        developer = saved['developer']
        self.assertEqual(code, 1)
        callback.assert_not_called()
        self.assertEqual(developer['state'], 'DEVELOPER_OUTCOME_UNKNOWN')
        self.assertEqual(developer['error_code'], 'CODEX_RESULT_EVIDENCE_UNKNOWN')
        self.assertNotIn('error_cause', developer)
        self.assertNotIn('error_cause_detail', developer)
        self.assertNotEqual(self._git('rev-parse', 'HEAD'), self.source_sha)
        self.assertFalse(self._saved_file(task, developer).exists())


if __name__ == '__main__':
    unittest.main()
