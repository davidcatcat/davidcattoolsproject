"""#4597: a Claude, AGY or OpenCode marker stop leaves a clean D6.

A run whose final reply starts with a Developer card marker (BLOCKED: or
SPEC_MISMATCH:) and that left edits in its write paths is settled as a
blocked Codex run is (#4353): when its processes are confirmed ended and the
D6 is still at the commit the run started from, its edits are saved with
their digest to a private file beside the Task store and the D6 is put back,
so the next retry or continuation passes the clean-tree check. Otherwise the
D6 is left as the run left it and the record carries the route's D6_DIRTY
cause with a fixed reason. A run with no edits keeps its record as on main.

Each route runs through its own delegate with its wiring fixture (provider
and route Git reads faked). The fixtures name a placeholder D6 root and start
commit; the settle step is checked to receive exactly those, and is then run
for real on a registered Git D6 (the #4353 fixture) and its real start
commit. A run that moved HEAD is checked through the delegate's own post-run
binding check, which then sees the real D6's moved HEAD (review F1).
Test data rule (Owner #763 A): no value here looks like a credential.
"""

import contextlib
import dataclasses
import hashlib
import io
import json
import os
import stat
import tempfile
import unittest
from argparse import Namespace
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from llmtool import gw_agent_partial_restore as partial_restore
from llmtool import task_completion
from llmtool import task_submission_cli
from llmtool import worker_dispatch
from llmtool.errors import LLMToolError
from llmtool.task_store import TaskStore

import review_trust_fixture
import worker_policy_fixture
import test_agy_route_wiring as agy_wiring
import test_claude_no_changes_reason as claude_store_fixture
import test_claude_route_wiring as claude_wiring
import test_opencode_route_wiring as opencode_wiring
import test_opencode_store_sensitive_3839 as opencode_store_fixture
import test_task_codex_delegate as codex_fixture

EDITED = 'VALUE = 2\n'
ORIGINAL = 'VALUE = 1\n'
# The placeholder D6 root and start commit every wiring fixture names.
FIXTURE_ROOT = '/registered/root'
FIXTURE_HEAD = 'd' * 40


def setUpModule():
    review_trust_fixture.start_module()
    worker_policy_fixture.start_module()


def tearDownModule():
    worker_policy_fixture.stop_module()
    review_trust_fixture.stop_module()


class _MarkerStopCases:
    """The four cases, run for each route by the classes below."""

    ROUTE = None
    MARKER_CODE = None
    NO_EDIT_OUTCOME = None  # (state, error_code) as on main
    # The error_code of the route's post-run binding refusal, as on main.
    BINDING_REFUSAL_CODE = None
    # (state, error_code) of a marker stop whose cleanup is not confirmed, when
    # the store refuses the marker record for it as on main; None: the stop.
    UNCONFIRMED_OUTCOME = None

    _git = codex_fixture.CodexDelegateTests._git
    _completion_git = staticmethod(codex_fixture.CodexDelegateTests._completion_git)
    _registered_worktree = codex_fixture.CodexDelegateTests._registered_worktree

    def setUp(self):
        temp = tempfile.TemporaryDirectory(prefix='marker-stop-4597-')
        self.addCleanup(temp.cleanup)
        self.base = Path(temp.name).resolve()
        self.repo = self.base / 'repo'
        self.workspace_root = self.base / 'workspaces'
        self.workspace_root.mkdir()
        self.root = self.workspace_root / 'executor-task-1'
        # The settle saves beside this store, as it does beside the route's own.
        self.store = TaskStore(self.base / 'tasks')
        self._registered_worktree()
        self.settle_calls = []
        directory, self.saved_cause, self.dirty_cause = (
            partial_restore.MARKER_BLOCKED_ROUTES[self.ROUTE])
        self.private = self.base / directory
        self.detail_prefix = self.ROUTE.upper() + '_SETTLE_'

    # -- helpers --------------------------------------------------------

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

    def _edit(self, move_head=False, report_head=False):
        """The run's own work in the D6: optionally a commit, then an edit in src.py.

        With ``report_head`` the delegate's own post-run Git snapshot (the
        wiring fixture's stand-in) then reports the real D6's moved HEAD.
        """
        if move_head:
            (self.root / 'moved.txt').write_text('committed during the run\n')
            self._git('add', 'moved.txt')
            self._git('commit', '-m', 'moved during the run')
        (self.root / 'src.py').write_text(EDITED)
        if report_head:
            fake = task_completion.collect_git_snapshot
            fake.return_value = SimpleNamespace(
                **dict(vars(fake.return_value), head=self._git('rev-parse', 'HEAD')))

    def _status(self):
        return self._git('status', '--porcelain', '--untracked-files=all')

    def _next_dispatch_binding(self):
        """The clean-tree check every later retry or continuation to this D6 runs first."""
        args = Namespace(executor_task='executor-task-1')
        original_cwd = os.getcwd()
        try:
            os.chdir(self.root)
            with patch.object(task_completion, '_git', side_effect=self._completion_git):
                return task_submission_cli._delegate_d6_binding(args)
        finally:
            os.chdir(original_cwd)

    def _assert_settle_call(self, run_ended):
        self.assertEqual(self.settle_calls, [{
            'route': self.ROUTE, 'root': FIXTURE_ROOT, 'start_head': FIXTURE_HEAD,
            'write_paths': ['src.py'], 'run_ended': run_ended}])

    def _assert_marker_stop(self, developer):
        self.assertEqual(developer['state'], 'BLOCKED')
        self.assertEqual(developer['error_code'], self.MARKER_CODE)
        self.assertIsNone(developer['artifact'])
        self.assertIsNone(developer['artifact_sha256'])

    # -- the four cases -------------------------------------------------

    def test_marker_stop_edits_are_saved_and_the_d6_is_back_at_its_start(self):
        for marker in ('BLOCKED:', 'SPEC_MISMATCH:'):
            with self.subTest(marker=marker):
                self.settle_calls.clear()
                status, developer = self._run_stop(marker + ' item two needs another file.')
                self.assertEqual(status, 1)
                self._assert_settle_call(True)
                self._assert_marker_stop(developer)
                self.assertEqual(developer['error_cause'], self.saved_cause)
                self.assertNotIn('error_cause_detail', developer)
                # No uncommitted change; HEAD is the start commit.
                self.assertEqual(self._status(), '')
                self.assertEqual((self.root / 'src.py').read_text(), ORIGINAL)
                self.assertEqual(self._git('rev-parse', 'HEAD'), self.source_sha)
                # The saved diff, private, with its digest, where the record says.
                saved_file = partial_restore.marker_blocked_state_path(
                    self.store, self.ROUTE, self.TASK_ID,
                    developer['assignment_id'])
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

    def test_unconfirmed_end_or_moved_head_gives_the_dirty_cause_and_keeps_the_tree(self):
        for label, cleanup, move_head, detail in (
                ('run end not confirmed', 'UNKNOWN', False, 'RUN_END_UNCONFIRMED'),
                # The HEAD moves after the delegate's post-run check passed;
                # the settle's own HEAD check still refuses to put it back.
                ('D6 moved after the post-run check', 'CONFIRMED', True, 'D6_HEAD_MOVED')):
            with self.subTest(label=label):
                self.settle_calls.clear()
                (self.root / 'src.py').write_text(ORIGINAL)
                status, developer = self._run_stop('BLOCKED: stopped here.',
                                                   cleanup=cleanup, move_head=move_head)
                self.assertEqual(status, 1)
                self._assert_settle_call(cleanup == 'CONFIRMED')
                if cleanup != 'CONFIRMED' and self.UNCONFIRMED_OUTCOME is not None:
                    self.assertEqual((developer['state'], developer['error_code']),
                                     self.UNCONFIRMED_OUTCOME)
                else:
                    self._assert_marker_stop(developer)
                self.assertEqual(developer['error_cause'], self.dirty_cause)
                self.assertEqual(developer['error_cause_detail'], self.detail_prefix + detail)
                # The tree is left exactly as the run left it; nothing was saved.
                self.assertEqual((self.root / 'src.py').read_text(), EDITED)
                self.assertFalse(self.private.exists())
                if not move_head:
                    # The dirty D6 is still refused by the next dispatch's check.
                    with self.assertRaises(LLMToolError) as refused:
                        self._next_dispatch_binding()
                    self.assertEqual(
                        task_submission_cli._d6_binding_refusal_code(refused.exception),
                        'D6_TREE_NOT_CLEAN')

    def test_a_moved_head_keeps_the_binding_refusal_and_a_marker_gets_the_dirty_cause(self):
        """Review F1: the delegate's own post-run binding check sees the moved HEAD."""
        for reply, marked in (('BLOCKED: stopped here.', True),
                              ('Finished the item.', False)):
            with self.subTest(marked=marked):
                self.settle_calls.clear()
                self._git('reset', '--hard', self.source_sha)
                status, developer = self._run_stop(reply, move_head=True, report_head=True)
                self.assertEqual(status, 1)
                # The binding refusal stays; nothing is saved or put back.
                self.assertEqual(developer['error_code'], self.BINDING_REFUSAL_CODE)
                self.assertEqual(self.settle_calls, [])
                if marked:
                    self.assertEqual(developer['error_cause'], self.dirty_cause)
                    self.assertEqual(developer['error_cause_detail'],
                                     self.detail_prefix + 'D6_HEAD_MOVED')
                else:
                    self.assertNotEqual(developer.get('error_cause'), self.dirty_cause)
                    self.assertNotIn('error_cause_detail', developer)
                self.assertNotEqual(self._git('rev-parse', 'HEAD'), self.source_sha)
                self.assertEqual((self.root / 'src.py').read_text(), EDITED)
                self.assertFalse(self.private.exists())

    def test_a_run_with_no_edits_keeps_its_record_as_on_main(self):
        status, developer = self._run_stop('BLOCKED: nothing to change.', changed=False)
        self.assertEqual(self.settle_calls, [])
        self.assertEqual((developer['state'], developer['error_code']), self.NO_EDIT_OUTCOME)
        self.assertNotIn('error_cause', developer)
        self.assertNotIn('error_cause_detail', developer)
        self.assertEqual(self._status(), '')
        self.assertFalse(self.private.exists())

    def test_a_following_retry_on_the_settled_d6_is_not_refused_for_an_unclean_tree(self):
        status, developer = self._run_stop('SPEC_MISMATCH: the spec names another file.')
        self.assertEqual(developer['error_cause'], self.saved_cause)
        registration, snapshot = self._next_dispatch_binding()
        self.assertEqual(registration.task_id, 'executor-task-1')
        self.assertEqual(snapshot.head, self.source_sha)


class ClaudeMarkerStopTests(_MarkerStopCases, unittest.TestCase):
    ROUTE = 'claude'
    MARKER_CODE = task_submission_cli.CLAUDE_BLOCKED_RESULT
    NO_EDIT_OUTCOME = ('BLOCKED', 'CLAUDE_NO_CHANGES')
    BINDING_REFUSAL_CODE = 'CLAUDE_D6_BINDING_CHANGED'
    TASK_ID = 'a' * 32

    def _run_stop(self, reply, *, cleanup='CONFIRMED', move_head=False, changed=True,
                  report_head=False):
        cli, store, args, _reg, _ev, _pr, _rq, patches, runner = (
            claude_wiring.ClaudeRouteWiringTests._setup(
                self, **({} if changed else {'changed_paths': (), 'raw': b''})))

        def stopped(route, request, **kwargs):
            result = runner(route, request, **kwargs)
            result.cleanup_status = cleanup
            if changed:
                self._edit(move_head, report_head)
            route.parsed_cli_result = {'type': 'result', 'result': reply}
            return result

        with contextlib.ExitStack() as stack:
            for item in (*patches, self._settle_on_d6()):
                stack.enter_context(item)
            stack.enter_context(contextlib.redirect_stdout(io.StringIO()))
            status = cli.run_task_claude_delegate(args, store=store, route_runner=stopped)
        return status, store.task['developer']

    def test_the_store_accepts_the_claude_causes(self):
        for cause, detail in ((self.saved_cause, None),
                              (self.dirty_cause, 'CLAUDE_SETTLE_D6_HEAD_MOVED')):
            with self.subTest(cause=cause):
                store, task_id, dispatching, blocked = (
                    claude_store_fixture.ClaudeNoChangesDiagnosisStoreTests._dispatching(self))
                developer = dict(blocked, error_code=self.MARKER_CODE, error_cause=cause)
                if detail is not None:
                    developer['error_cause_detail'] = detail
                saved = store.compare_and_update(
                    task_id, expected={'developer': dispatching}, developer=developer)
                self.assertEqual(saved['developer']['error_cause'], cause)
                self.assertEqual(store.get(task_id)['developer'].get('error_cause_detail'),
                                 detail)


class AgyMarkerStopTests(_MarkerStopCases, unittest.TestCase):
    """Through the AGY delegate and a real TaskStore, which accepts the causes."""

    ROUTE = 'agy'
    MARKER_CODE = 'AGY_BLOCKED_RESULT'
    NO_EDIT_OUTCOME = ('BLOCKED', 'AGY_BLOCKED')
    # The store keeps a marker code only with a confirmed cleanup (as on main);
    # the persistence refusal record still carries the dirty cause.
    UNCONFIRMED_OUTCOME = ('DEVELOPER_OUTCOME_UNKNOWN', 'AGY_RESULT_PERSISTENCE_REJECTED')
    BINDING_REFUSAL_CODE = 'AGY_D6_BINDING_CHANGED'
    TASK_ID = 'a' * 32

    def _run_stop(self, reply, *, cleanup='CONFIRMED', move_head=False, changed=True,
                  report_head=False):
        real_run = task_submission_cli._run_local_developer_route

        def run_local(*args, **kwargs):
            result = real_run(*args, **kwargs)
            result.cleanup_status = cleanup
            if changed:
                self._edit(move_head, report_head)
            return result

        decision = worker_dispatch.PolicyDecision(
            worker_key='agy', allowed=True, reason_code='OWNER_POLICY_ALLOWED',
            policy_sha256='f' * 64)
        # A moved-HEAD run uses the wiring fixture's own store, as its other
        # post-run binding refusal tests do; every other case a real TaskStore.
        store_root = (None if report_head else
                      Path(tempfile.mkdtemp(prefix='agy-store-', dir=self.base)) / 'tasks')
        store = None if store_root is None else TaskStore(store_root)
        with contextlib.ExitStack() as stack:
            stack.enter_context(patch.object(task_submission_cli, '_agy_developer_profile',
                                             return_value=('gemini-test', 'high')))
            stack.enter_context(patch.object(task_submission_cli,
                                             '_run_local_developer_route',
                                             side_effect=run_local))
            stack.enter_context(self._settle_on_d6())
            stack.enter_context(contextlib.redirect_stdout(io.StringIO()))
            status, task, _events, _ = agy_wiring.AgyRouteWiringTests._run_agy_delegate(
                self, store=store, decisions=(decision,) * 4, summary=reply,
                **({} if changed else {'diff_bytes': b'', 'changed_paths': []}))
        if store_root is not None:
            # The record the delegate returned is the one the real store holds.
            self.assertEqual(task, TaskStore(store_root).get(self.TASK_ID))
        return status, task['developer']


class OpenCodeMarkerStopTests(_MarkerStopCases, unittest.TestCase):
    ROUTE = 'opencode'
    MARKER_CODE = 'OPENCODE_BLOCKED_RESULT'
    # An unchanged worktree with a reply is a responded run with no artifact.
    NO_EDIT_OUTCOME = ('DEVELOPER_RESPONDED', None)
    # OpenCode's post-run Git identity check records a result evidence refusal.
    BINDING_REFUSAL_CODE = 'OPENCODE_RESULT_EVIDENCE_UNKNOWN'
    TASK_ID = opencode_wiring._TASK_ID

    _task = opencode_wiring.OpenCodeRouteWiringTests._task
    _text_result = opencode_wiring.OpenCodeRouteWiringTests._text_result

    def _run_stop(self, reply, *, cleanup='CONFIRMED', move_head=False, changed=True,
                  report_head=False):
        outcome = dataclasses.replace(self._text_result('Working.\n' + reply),
                                      final_reply=reply, cleanup_status=cleanup)

        def provider_run(**_kwargs):
            if changed:
                self._edit(move_head, report_head)
            return outcome

        extra = {'provider': patch.object(task_submission_cli.opencode_direct_developer,
                                          'run', side_effect=provider_run),
                 'settle': self._settle_on_d6()}
        if not changed:
            extra['diff'] = patch.object(task_submission_cli.task_completion,
                                         '_worktree_diff', return_value=([], b''))
        run = opencode_wiring.OpenCodeRouteWiringTests._run(self, extra=extra)
        return run.status, run.store.task['developer']

    def test_the_store_accepts_the_opencode_causes(self):
        """The real OpenCode delegate on a real TaskStore (the #3839 fixture)."""
        self._edit()
        status, store, _printed, _stderr = opencode_store_fixture.OpenCodeStoreSensitiveTests._run(
            self, diff=opencode_store_fixture._CLEAN_DIFF,
            result_text='BLOCKED: item two needs another file.',
            extra_patches=(self._settle_on_d6(),))
        self.assertEqual(status, 1)
        developer = store.get(opencode_store_fixture._TASK_ID)['developer']
        self._assert_marker_stop(developer)
        self.assertEqual(developer['error_cause'], self.saved_cause)
        self.assertEqual(self._status(), '')


if __name__ == '__main__':
    unittest.main()
