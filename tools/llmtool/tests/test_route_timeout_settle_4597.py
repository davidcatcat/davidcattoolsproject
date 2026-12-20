"""#4597 piece 2: a local Claude or AGY timeout settles its partial edits.

A local Claude or AGY run that times out via run_route carries partial-work
facts (d6_partial_work and changed_files) and execution facts (cleanup_status).
Its delegate calls the marker settle when d6_partial_work is True: edits inside
write_paths with confirmed cleanup are saved to marker_blocked_state_path and
the D6 is put back to start_head (EDITS_SAVED); unconfirmed cleanup, a moved
HEAD or an edit outside write_paths leaves the D6 as it is with D6_DIRTY and
its fixed reason in error_cause_detail; a timeout with no edits (or UNKNOWN
partial work) keeps its record as on main. The record's error_code stays the
route's TIMEOUT code.
Test data rule (Owner #763 A): no value here looks like a credential.
"""

import contextlib
import hashlib
import io
import json
import os
import stat
import tempfile
import unittest
from argparse import Namespace
from pathlib import Path
from unittest.mock import patch

from llmtool import gw_agent_partial_restore as partial_restore
from llmtool import task_completion
from llmtool import task_submission_cli
from llmtool import worker_dispatch
from llmtool.developer_routes.base import capture_snapshot, run_route
from llmtool.errors import LLMToolError
from llmtool.task_store import TaskStore

import review_trust_fixture
import worker_policy_fixture
import test_agy_route_wiring as agy_wiring
import test_claude_no_changes_reason as claude_store_fixture
import test_claude_route_wiring as claude_wiring
import test_task_codex_delegate as codex_fixture

EDITED = 'VALUE = 2\n'
ORIGINAL = 'VALUE = 1\n'
OUTSIDE = 'outside = 1\n'
FIXTURE_ROOT = '/registered/root'
FIXTURE_HEAD = 'd' * 40


def setUpModule():
    review_trust_fixture.start_module()
    worker_policy_fixture.start_module()


def tearDownModule():
    worker_policy_fixture.stop_module()
    review_trust_fixture.stop_module()


class _TimeoutSettleCases:
    """The timeout-settle cases, run for each local route by the classes below."""

    ROUTE = None
    TIMEOUT_CODE = None

    _git = codex_fixture.CodexDelegateTests._git
    _registered_worktree = codex_fixture.CodexDelegateTests._registered_worktree

    @staticmethod
    def _completion_git(root, args, *, limit=1024 * 1024, allow_exit_1=False,
                        return_exit_code=False):
        try:
            return codex_fixture.CodexDelegateTests._completion_git(
                root, args, limit=limit, allow_exit_1=allow_exit_1,
                return_exit_code=return_exit_code)
        except AssertionError as exc:
            raise LLMToolError(str(exc)) from None

    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix='timeout-settle-4597-')
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name).resolve()
        self.repo = self.base / 'repo'
        self.workspace_root = self.base / 'workspaces'
        self.workspace_root.mkdir()
        self.root = self.workspace_root / 'executor-task-1'
        self.store = TaskStore(self.base / 'tasks')
        self._registered_worktree()
        self.settle_calls = []
        directory, self.saved_cause, self.dirty_cause = (
            partial_restore.MARKER_BLOCKED_ROUTES[self.ROUTE])
        self.private = self.base / directory
        self.detail_prefix = self.ROUTE.upper() + '_SETTLE_'

    def _settle_on_d6(self):
        """Pin what the delegate passes to the settle, then run it on the real D6."""
        real = partial_restore.settle_marker_blocked

        def settle(_store, *, route, task_id, assignment_id, root, start_head,
                   write_paths, run_ended):
            self.settle_calls.append({'route': route, 'root': root,
                                      'start_head': start_head,
                                      'write_paths': write_paths, 'run_ended': run_ended})
            with patch.object(task_completion, '_git', side_effect=self._completion_git):
                return real(self.store, route=route, task_id=task_id,
                            assignment_id=assignment_id, root=str(self.root),
                            start_head=self.source_sha, write_paths=write_paths,
                            run_ended=run_ended)

        return patch.object(task_submission_cli.gw_agent_partial_restore,
                            'settle_marker_blocked', side_effect=settle)

    def _timeout_via_run_route(self, route, request, *, gate, boundary, on_launch=None,
                               cleanup='CONFIRMED', edit_mode='inside', move_head=False,
                               partial_work_override=None):
        def timeout_runner(*_args):
            if move_head:
                self._git('commit', '--allow-empty', '-m', 'moved during the run')
            if edit_mode in ('inside', 'outside'):
                (self.root / 'src.py').write_text(EDITED)
            if edit_mode == 'outside':
                (self.root / 'outside.txt').write_text(OUTSIDE)
            raise TimeoutError()

        timeout_runner.last_cleanup_status = cleanup
        with patch.object(task_completion, '_git', side_effect=self._completion_git):
            try:
                return run_route(
                    route, dict(request, root=str(self.root)), gate=gate,
                    boundary=boundary, snapshot=capture_snapshot,
                    on_launch=on_launch, runner=timeout_runner)
            except BaseException as exc:
                if partial_work_override is not None and hasattr(exc, 'observed_facts'):
                    exc.observed_facts['d6_partial_work'] = partial_work_override
                raise

    def _status(self):
        return self._git('status', '--porcelain', '--untracked-files=all')

    def _next_dispatch_binding(self):
        args = Namespace(executor_task='executor-task-1')
        original_cwd = os.getcwd()
        try:
            os.chdir(self.root)
            with patch.object(task_completion, '_git', side_effect=self._completion_git):
                return task_submission_cli._delegate_d6_binding(args)
        finally:
            os.chdir(original_cwd)

    def _assert_timeout_record(self, developer):
        detail = (f"error_cause={developer.get('error_cause')!r} "
                  f"error_cause_detail={developer.get('error_cause_detail')!r}")
        self.assertEqual(developer['state'], 'BLOCKED', detail)
        self.assertEqual(developer['error_code'], self.TIMEOUT_CODE, detail)
        self.assertIsNone(developer['artifact'], detail)
        self.assertIsNone(developer['artifact_sha256'], detail)

    def test_timeout_edits_inside_write_paths_with_confirmed_cleanup_are_saved(self):
        status, developer = self._run_timeout(cleanup='CONFIRMED', edit_mode='inside')
        self.assertEqual(status, 1)
        self.assertEqual(self.settle_calls, [{
            'route': self.ROUTE, 'root': FIXTURE_ROOT, 'start_head': FIXTURE_HEAD,
            'write_paths': ['src.py'], 'run_ended': True}])
        self._assert_timeout_record(developer)
        self.assertEqual(developer['error_cause'], self.saved_cause)
        self.assertNotIn('error_cause_detail', developer)
        self.assertEqual(self._status(), '')
        self.assertEqual((self.root / 'src.py').read_text(), ORIGINAL)
        self.assertEqual(self._git('rev-parse', 'HEAD'), self.source_sha)
        saved_file = partial_restore.marker_blocked_state_path(
            self.store, self.ROUTE, self.TASK_ID, developer['assignment_id'])
        self.assertEqual(saved_file.parent, self.private)
        self.assertEqual(stat.S_IMODE(saved_file.stat().st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(self.private.stat().st_mode), 0o700)
        payload = json.loads(saved_file.read_text())
        self.assertEqual(payload['start_head'], self.source_sha)
        self.assertEqual(payload['paths'], [{'path': 'src.py', 'change': 'changed'}])
        self.assertIn('+' + EDITED, payload['diff'])
        self.assertEqual(payload['diff_sha256'],
                         hashlib.sha256(payload['diff'].encode('utf-8')).hexdigest())
        saved_file.unlink()
        registration, snapshot = self._next_dispatch_binding()
        self.assertEqual(registration.task_id, 'executor-task-1')
        self.assertEqual(snapshot.head, self.source_sha)

    def test_timeout_unconfirmed_cleanup_or_moved_head_gives_dirty_cause_and_keeps_tree(self):
        for label, cleanup, move_head, detail in (
                ('run end not confirmed', 'UNKNOWN', False, 'RUN_END_UNCONFIRMED'),
                ('D6 moved during run', 'CONFIRMED', True, 'D6_HEAD_MOVED')):
            with self.subTest(label=label):
                self.settle_calls.clear()
                self._git('reset', '--hard', self.source_sha)
                (self.root / 'src.py').write_text(ORIGINAL)
                status, developer = self._run_timeout(
                    cleanup=cleanup, edit_mode='inside', move_head=move_head)
                self.assertEqual(status, 1)
                self.assertEqual(self.settle_calls, [{
                    'route': self.ROUTE, 'root': FIXTURE_ROOT, 'start_head': FIXTURE_HEAD,
                    'write_paths': ['src.py'], 'run_ended': cleanup == 'CONFIRMED'}])
                self._assert_timeout_record(developer)
                self.assertEqual(developer['error_cause'], self.dirty_cause)
                self.assertEqual(developer['error_cause_detail'], self.detail_prefix + detail)
                self.assertEqual((self.root / 'src.py').read_text(), EDITED)
                self.assertFalse(self.private.exists())
                if not move_head:
                    with self.assertRaises(LLMToolError) as refused:
                        self._next_dispatch_binding()
                    self.assertEqual(
                        task_submission_cli._d6_binding_refusal_code(refused.exception),
                        'D6_TREE_NOT_CLEAN')

    def test_timeout_edit_outside_write_paths_gives_dirty_cause_and_leaves_every_edit(self):
        status, developer = self._run_timeout(cleanup='CONFIRMED', edit_mode='outside')
        self.assertEqual(status, 1)
        self.assertEqual(self.settle_calls, [])
        self._assert_timeout_record(developer)
        self.assertEqual(developer['error_cause'], self.dirty_cause)
        self.assertEqual(developer['error_cause_detail'],
                         self.detail_prefix + 'PATH_OUTSIDE_WRITE_PATHS')
        self.assertEqual((self.root / 'src.py').read_text(), EDITED)
        self.assertEqual((self.root / 'outside.txt').read_text(), OUTSIDE)
        self.assertFalse(self.private.exists())

    def test_timeout_with_no_edits_or_unknown_partial_work_keeps_record_as_on_main(self):
        for label, edit_mode, override in (
                ('no edits', 'none', None),
                ('unknown partial work', 'inside', 'UNKNOWN')):
            with self.subTest(label=label):
                self.settle_calls.clear()
                (self.root / 'src.py').write_text(ORIGINAL)
                status, developer = self._run_timeout(
                    cleanup='CONFIRMED', edit_mode=edit_mode,
                    partial_work_override=override)
                self.assertEqual(status, 1)
                self.assertEqual(self.settle_calls, [])
                self._assert_timeout_record(developer)
                self.assertNotIn('error_cause', developer)
                self.assertNotIn('error_cause_detail', developer)
                self.assertFalse(self.private.exists())
                if edit_mode == 'none':
                    self.assertEqual(self._status(), '')
                else:
                    self.assertEqual((self.root / 'src.py').read_text(), EDITED)


class ClaudeRouteTimeoutSettleTests(_TimeoutSettleCases, unittest.TestCase):
    ROUTE = 'claude'
    TIMEOUT_CODE = 'CLAUDE_TIMEOUT'
    TASK_ID = 'a' * 32

    def _run_timeout(self, *, cleanup='CONFIRMED', edit_mode='inside', move_head=False,
                     partial_work_override=None):
        cli, store, args, _reg, _ev, _pr, _rq, patches, _runner = (
            claude_wiring.ClaudeRouteWiringTests._setup(self))

        def timed_out(route, request, **kwargs):
            return self._timeout_via_run_route(
                route, request, gate=kwargs['gate'], boundary=kwargs['boundary'],
                on_launch=kwargs.get('on_launch'), cleanup=cleanup,
                edit_mode=edit_mode, move_head=move_head,
                partial_work_override=partial_work_override)

        with contextlib.ExitStack() as stack:
            for item in (*patches, self._settle_on_d6()):
                stack.enter_context(item)
            stack.enter_context(contextlib.redirect_stdout(io.StringIO()))
            status = cli.run_task_claude_delegate(args, store=store, route_runner=timed_out)
        return status, store.task['developer']

    def test_the_store_accepts_the_claude_timeout_causes(self):
        for cause, detail in ((self.saved_cause, None),
                              (self.dirty_cause, 'CLAUDE_SETTLE_PATH_OUTSIDE_WRITE_PATHS')):
            with self.subTest(cause=cause):
                store, task_id, dispatching, blocked = (
                    claude_store_fixture.ClaudeNoChangesDiagnosisStoreTests._dispatching(self))
                developer = dict(blocked, error_code=self.TIMEOUT_CODE, error_cause=cause)
                if detail is not None:
                    developer['error_cause_detail'] = detail
                saved = store.compare_and_update(
                    task_id, expected={'developer': dispatching}, developer=developer)
                self.assertEqual(saved['developer']['error_code'], self.TIMEOUT_CODE)
                self.assertEqual(saved['developer']['error_cause'], cause)
                self.assertEqual(store.get(task_id)['developer'].get('error_cause_detail'),
                                 detail)


class AgyRouteTimeoutSettleTests(_TimeoutSettleCases, unittest.TestCase):
    """Through the AGY delegate and a real TaskStore, which accepts the causes."""

    ROUTE = 'agy'
    TIMEOUT_CODE = 'AGY_TIMEOUT'
    TASK_ID = 'a' * 32

    def _run_timeout(self, *, cleanup='CONFIRMED', edit_mode='inside', move_head=False,
                     partial_work_override=None):
        def run_local(_name, route, request, *, prompt_limit, diff_limit, config, **callbacks):
            return self._timeout_via_run_route(
                route, request, gate=callbacks['gate'], boundary=callbacks['boundary'],
                on_launch=callbacks.get('on_launch'), cleanup=cleanup,
                edit_mode=edit_mode, move_head=move_head,
                partial_work_override=partial_work_override)

        decision = worker_dispatch.PolicyDecision(
            worker_key='agy', allowed=True, reason_code='OWNER_POLICY_ALLOWED',
            policy_sha256='f' * 64)
        store_root = Path(tempfile.mkdtemp(prefix='agy-store-', dir=self.base)) / 'tasks'
        store = TaskStore(store_root)
        with contextlib.ExitStack() as stack:
            stack.enter_context(patch.object(task_submission_cli, '_agy_developer_profile',
                                             return_value=('gemini-test', 'high')))
            stack.enter_context(patch.object(task_submission_cli,
                                             '_run_local_developer_route',
                                             side_effect=run_local))
            stack.enter_context(self._settle_on_d6())
            stack.enter_context(contextlib.redirect_stdout(io.StringIO()))
            status, task, _events, _ = agy_wiring.AgyRouteWiringTests._run_agy_delegate(
                self, store=store, decisions=(decision,) * 4)
        self.assertEqual(task, TaskStore(store_root).get(self.TASK_ID))
        return status, task['developer']


if __name__ == '__main__':
    unittest.main()
