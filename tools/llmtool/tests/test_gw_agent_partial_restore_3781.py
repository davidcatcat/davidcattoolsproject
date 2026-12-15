"""#3781: a gw-agent run that ends without a recorded result leaves no write in its D6.

The run is injected: a stand-in for the gateway writes into the D6 write
paths, then the real route refusal goes through the real gw-agent failure
writer with the real save-and-restore step, against a real Git D6. No test
string here is credential-shaped (Owner #763 A); the screen refusal test
replaces the screen function and still checks the real behaviour.
"""

from contextlib import redirect_stdout
import copy
import hashlib
import inspect
import io
import json
import os
from pathlib import Path
import stat
import subprocess
import sys
import tempfile
import unittest
from unittest.mock import patch

from llmtool import gw_agent_partial_restore as partial_restore
from llmtool import task_advance
from llmtool import task_completion
from llmtool import task_submission_cli as submission_cli
from llmtool.developer_routes import RouteError
from llmtool.errors import LLMToolError

DIRTY = partial_restore.DIRTY_AFTER_FAILURE
CHANGED = 'tools/pkg/guard.py'
CREATED = 'tools/pkg/fresh_module.py'
WRITE_PATHS = [CHANGED, CREATED]
OUTSIDE = 'docs/outside.txt'
STRAY = 'docs/stray_note.txt'
ORIGINAL = ''.join(f'line number {index}\n' for index in range(1, 9))
ADDED_LINE = 'partial run added this guard line'
TASK_ID = 'a' * 32
ASSIGNMENT_ID = 'b' * 32
REPAIR_TASK_ID = 'c' * 32


def _git(root, *args):
    return subprocess.run(
        ['git', '-c', 'user.name=fixture', '-c', 'user.email=fixture@example.invalid',
         '-c', 'commit.gpgsign=false', *args],
        cwd=root, check=True, capture_output=True, text=True).stdout


def _make_d6(base):
    root = (Path(base) / 'd6').resolve()
    root.mkdir()
    _git(root, 'init', '-q')
    _git(root, 'checkout', '-q', '-b', 'task-branch')
    (root / 'tools/pkg').mkdir(parents=True)
    (root / 'docs').mkdir()
    (root / CHANGED).write_text(ORIGINAL)
    (root / OUTSIDE).write_text('outside original\n')
    _git(root, 'add', '-A')
    _git(root, 'commit', '-q', '-m', 'start')
    return str(root), _git(root, 'rev-parse', 'HEAD').strip()


def _execution_facts(cleanup):
    """The facts run_route attaches to a refusal raised after the runner returned."""
    return {'process_exit_code': 0, 'stdout_sha256': None, 'elapsed_ms': 1,
            'cleanup_status': cleanup}


def _write_partial(root):
    lines = ORIGINAL.splitlines(keepends=True)
    lines[2:4] = []                                   # 2 removed lines
    lines[4:4] = [f'{ADDED_LINE} {index}\n' for index in range(5)]   # 5 added lines
    Path(root, CHANGED).write_text(''.join(lines))
    Path(root, CREATED).write_text('new module body\n')


def _injected_run(root, cleanup='CONFIRMED'):
    """The stand-in gateway: one write path changed, one created, then budget-exceeded.

    ``cleanup`` is the runner's process cleanup proof run_route attaches;
    None gives a refusal with no execution facts at all.
    """
    _write_partial(root)
    exc = RouteError('GW_AGENT_BUDGET_EXCEEDED', facts={'gateway_code': 'OUTPUT_TRUNCATED'})
    if cleanup is not None:
        exc.execution_facts = _execution_facts(cleanup)
    return exc


def _injected_run_keeping(root):
    """The stand-in gateway's refusal for writes the test already made itself."""
    del root
    exc = RouteError('GW_AGENT_BUDGET_EXCEEDED', facts={'gateway_code': 'OUTPUT_TRUNCATED'})
    exc.execution_facts = _execution_facts('CONFIRMED')
    return exc


class _Store:
    """One Task record in memory; ``root`` places the private state like TaskStore."""

    def __init__(self, base, record):
        state = Path(base) / 'state'
        state.mkdir(mode=0o700)
        self.root = state / 'tasks'
        self.root.mkdir(mode=0o700)
        self.record = copy.deepcopy(record)
        self.writes = []

    def get(self, task_id):
        if task_id != self.record['task_id']:
            raise KeyError(task_id)
        return copy.deepcopy(self.record)

    def compare_and_update(self, task_id, *, expected, **changes):
        current = self.get(task_id)
        if any(current.get(key) != value for key, value in expected.items()):
            raise LLMToolError('expected record changed')
        self.writes.append(copy.deepcopy(changes))
        self.record.update(copy.deepcopy(changes))
        return self.get(task_id)


def _dispatching(head):
    return {
        'assignment_id': ASSIGNMENT_ID, 'state': 'DEVELOPER_DISPATCHING',
        'provider_profile': 'gw-agent', 'provider_type': 'gw-agent-cli',
        'model': 'gw-test-1', 'source_sha': head, 'write_paths': list(WRITE_PATHS),
        'artifact': None, 'artifact_sha256': None, 'usage': None,
        'error_code': None, 'execution': None,
    }


class PartialRestoreTests(unittest.TestCase):

    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.base = temp.name
        self.root, self.head = _make_d6(self.base)
        self.developer = _dispatching(self.head)
        self.store = _Store(self.base, {'task_id': TASK_ID,
                                        'developer': copy.deepcopy(self.developer)})
        for target, value in (
                ('worker_availability.record_gw_agent_failure', None),
                # The printed view is the whole stored record, so the output
                # check below sees everything the failure output could carry.
                ('_task_view', lambda record: record)):
            owner, _, name = target.rpartition('.')
            module = getattr(submission_cli, owner) if owner else submission_cli
            patcher = (patch.object(module, name) if value is None
                       else patch.object(module, name, value))
            patcher.start()
            self.addCleanup(patcher.stop)
        self.saved = partial_restore.partial_state_path(self.store, TASK_ID, ASSIGNMENT_ID)

    def hook(self):
        return submission_cli._gw_agent_partial_hook(
            self.store, self.store.get(TASK_ID), self.developer, self.root, self.head,
            WRITE_PATHS)

    def refuse(self, exc, cleanup_status=None):
        out = io.StringIO()
        with redirect_stdout(out):
            code = submission_cli._persist_gw_agent_route_refusal(
                self.store, self.store.get(TASK_ID), copy.deepcopy(self.developer),
                copy.deepcopy(self.developer), exc, owner_gate_denied=False, route=None,
                partial_restore=self.hook(), cleanup_status=cleanup_status)
        self.assertEqual(code, 1)
        self.assertEqual(len(self.store.writes), 1)
        return self.store.record['developer'], out.getvalue()

    def persist(self, error_code, state, cleanup_status='CONFIRMED', **kwargs):
        out = io.StringIO()
        with redirect_stdout(out):
            code = submission_cli._persist_gw_agent_failure(
                self.store, self.store.get(TASK_ID), copy.deepcopy(self.developer),
                copy.deepcopy(self.developer), error_code, state=state,
                partial_restore=self.hook(), cleanup_status=cleanup_status, **kwargs)
        self.assertEqual(code, 1)
        return self.store.record['developer'], out.getvalue()

    def assert_saved_and_restored(self):
        self.assertEqual(self.status(), '')
        self.assertEqual(_git(self.root, 'rev-parse', 'HEAD').strip(), self.head)
        self.assertEqual(Path(self.root, CHANGED).read_text(), ORIGINAL)
        self.assertFalse(Path(self.root, CREATED).exists())
        saved = json.loads(self.saved.read_text())
        self.assertEqual(saved['start_head'], self.head)
        self.assertIn(ADDED_LINE, saved['diff'])

    def status(self):
        return _git(self.root, 'status', '--porcelain', '--untracked-files=all')

    def assert_writes_kept(self):
        self.assertIn(ADDED_LINE, Path(self.root, CHANGED).read_text())
        self.assertTrue(Path(self.root, CREATED).is_file())
        self.assertFalse(self.saved.exists())

    # Acceptance 1: budget-exceeded run leaves the D6 clean; diff saved privately.
    def test_budget_exceeded_run_is_saved_then_restored_to_the_start_head(self):
        written, output = self.refuse(_injected_run(self.root))
        self.assertEqual(self.status(), '')
        self.assertEqual(_git(self.root, 'rev-parse', 'HEAD').strip(), self.head)
        self.assertEqual(Path(self.root, CHANGED).read_text(), ORIGINAL)
        self.assertFalse(Path(self.root, CREATED).exists())
        self.assertEqual(written['state'], 'DEVELOPER_UNAVAILABLE')
        self.assertEqual(written['error_code'],
                         'DEVELOPER_GW_AGENT_BUDGET_EXCEEDED_OUTPUT_TRUNCATED')
        self.assertNotIn('error_cause', written)
        # A partial output is never recorded as a result.
        self.assertIsNone(written['artifact'])
        self.assertIsNone(written['artifact_sha256'])
        # The saved diff is private Task state, owner-only.
        self.assertEqual(stat.S_IMODE(os.lstat(self.saved).st_mode), 0o600)
        self.assertEqual(stat.S_IMODE(os.lstat(self.saved.parent).st_mode), 0o700)
        self.assertNotEqual(self.saved.parent, Path(self.root))
        saved = json.loads(self.saved.read_text())
        self.assertEqual(saved['start_head'], self.head)
        self.assertEqual((saved['task_id'], saved['assignment_id']), (TASK_ID, ASSIGNMENT_ID))
        self.assertEqual(saved['paths'], [{'path': CREATED, 'change': 'created'},
                                          {'path': CHANGED, 'change': 'changed'}])
        diff = saved['diff']
        self.assertEqual(saved['diff_sha256'], hashlib.sha256(diff.encode()).hexdigest())
        self.assertIn(f'diff --git a/{CHANGED} b/{CHANGED}\n', diff)
        self.assertIn(f'diff --git a/{CREATED} b/{CREATED}\n', diff)
        added = [line for line in diff.splitlines()
                 if line.startswith('+') and not line.startswith('+++')]
        removed = [line for line in diff.splitlines()
                   if line.startswith('-') and not line.startswith('---')]
        self.assertEqual(len(added), 5 + 1)    # 5 in the changed file, 1 created
        self.assertEqual(len(removed), 2)
        # The saved diff re-applies cleanly to the start head.
        patch_file = Path(self.base) / 'saved.diff'
        patch_file.write_text(diff)
        _git(self.root, 'apply', '--check', str(patch_file))
        # Acceptance 6: never printed, and no path outside the D6 in it.
        self.assertNotIn(ADDED_LINE, output)
        self.assertNotIn('diff --git', output)
        self.assertNotIn(str(self.saved), output)
        self.assertNotIn(self.root, diff)
        self.assertNotIn(str(Path(self.base).resolve()), diff)
        headers = [line for line in diff.splitlines() if line.startswith('diff --git ')]
        self.assertEqual(sorted(headers), sorted(f'diff --git a/{path} b/{path}'
                                                 for path in WRITE_PATHS))

    # Acceptance 2: the next advance's plan step is not refused for the chain.
    def test_next_advance_plan_is_not_refused_for_the_artifact_chain(self):
        exc = _injected_run(self.root)

        def plan():
            snapshot = task_completion.collect_git_snapshot(self.root)
            root_record = {
                'task_id': 'd' * 32,
                'developer': {'state': 'DEVELOPER_RESPONDED', 'source_sha': self.head},
                'review_repair_claims': [{'state': 'DISPATCHED', 'head_sha': self.head,
                                          'repair_task_id': REPAIR_TASK_ID}]}
            repair_record = dict(self.store.get(TASK_ID), task_id=REPAIR_TASK_ID)

            class _PlanStore:
                def get(self, task_id):
                    if task_id != REPAIR_TASK_ID:
                        raise KeyError(task_id)
                    return copy.deepcopy(repair_record)

            d6 = {'root': snapshot.root, 'common_dir': snapshot.common_dir,
                  'branch': snapshot.branch, 'result_head': snapshot.head,
                  'dirty': not snapshot.clean}
            return task_advance._repair_chain_refusal(
                root_record, _PlanStore(), 'exec-task', d6,
                main_commit_call=lambda *_args: self.fail_if_called())

        # Without the restore (the incident), the dirty D6 refuses the chain.
        self.store.record['developer'] = dict(self.developer, state='DEVELOPER_UNAVAILABLE',
                                              error_code='DEVELOPER_GW_AGENT_BUDGET_EXCEEDED')
        self.assertEqual(plan(), 'DEVELOPER_ARTIFACT_CHAIN_INVALID')
        self.store.record['developer'] = copy.deepcopy(self.developer)
        self.refuse(exc)
        self.assertIsNone(plan())

    def fail_if_called(self):
        raise AssertionError('the plan step must not need the main commit')

    # Acceptance 3: an UNKNOWN outcome keeps every write and names the cause.
    def test_unknown_outcome_keeps_every_write_with_the_dirty_cause(self):
        _injected_run(self.root)
        written, _output = self.persist('DEVELOPER_RESULT_UNKNOWN',
                                        'DEVELOPER_OUTCOME_UNKNOWN')
        self.assert_writes_kept()
        self.assertEqual(written['state'], 'DEVELOPER_OUTCOME_UNKNOWN')
        self.assertEqual(written['error_cause'], DIRTY)

    def test_a_run_that_may_still_be_writing_is_never_restored(self):
        for code, state, cleanup in (
                ('DEVELOPER_INTERRUPTED', 'DEVELOPER_OUTCOME_UNKNOWN', 'CONFIRMED'),
                ('DEVELOPER_GW_AGENT_TIMEOUT', 'DEVELOPER_UNAVAILABLE', 'UNKNOWN'),
                ('DEVELOPER_GW_AGENT_TIMEOUT', 'DEVELOPER_UNAVAILABLE', None)):
            with self.subTest(code=code, cleanup=cleanup):
                self.store.record['developer'] = copy.deepcopy(self.developer)
                self.store.writes.clear()
                _injected_run(self.root)
                written, _output = self.persist(code, state, cleanup_status=cleanup)
                self.assert_writes_kept()
                self.assertEqual(written['error_cause'], DIRTY)

    # #3781 formal review at 36e2b99a, finding 2: a timeout whose cleanup is
    # confirmed has ended; it is saved and restored like any ended run.
    def test_a_timeout_with_confirmed_cleanup_is_saved_and_restored(self):
        _write_partial(self.root)
        # run_route raises the timeout with no execution facts; the delegate
        # passes the runner's own confirmed cleanup.
        written, output = self.refuse(RouteError('GW_AGENT_TIMEOUT'),
                                      cleanup_status='CONFIRMED')
        self.assert_saved_and_restored()
        self.assertEqual(written['state'], 'DEVELOPER_UNAVAILABLE')
        self.assertEqual(written['error_code'], 'DEVELOPER_GW_AGENT_TIMEOUT')
        self.assertNotIn('error_cause', written)
        self.assertNotIn(ADDED_LINE, output)

    def test_a_timeout_without_confirmed_cleanup_keeps_every_write(self):
        for cleanup in ('UNKNOWN', None):
            with self.subTest(cleanup=cleanup):
                self.store.record['developer'] = copy.deepcopy(self.developer)
                self.store.writes.clear()
                _write_partial(self.root)
                written, _output = self.refuse(RouteError('GW_AGENT_TIMEOUT'),
                                               cleanup_status=cleanup)
                self.assert_writes_kept()
                self.assertEqual(written['error_code'], 'DEVELOPER_GW_AGENT_TIMEOUT')
                self.assertEqual(written['error_cause'], DIRTY)

    # Finding 1: a refusal run_route raises after its runner returned (a
    # collect failure) carries no execution facts; with the runner's confirmed
    # cleanup the run is known to have ended and is saved and restored.
    def test_a_collect_failure_after_the_runner_returned_is_saved_and_restored(self):
        _write_partial(self.root)
        written, output = self.refuse(RouteError('GW_AGENT_COLLECT_FAILED'),
                                      cleanup_status='CONFIRMED')
        self.assert_saved_and_restored()
        self.assertEqual(written['state'], 'DEVELOPER_UNAVAILABLE')
        self.assertEqual(written['error_code'], 'DEVELOPER_GW_AGENT_COLLECT_FAILED')
        self.assertNotIn('error_cause', written)
        self.assertNotIn(ADDED_LINE, output)

    def test_execution_facts_on_the_refusal_win_over_the_run_proof(self):
        _write_partial(self.root)
        exc = RouteError('GW_AGENT_COLLECT_FAILED')
        exc.execution_facts = _execution_facts('UNKNOWN')
        written, _output = self.refuse(exc, cleanup_status='CONFIRMED')
        self.assert_writes_kept()
        self.assertEqual(written['error_cause'], DIRTY)

    # Finding 3: a rejected result write settles only an unrecorded result.
    def test_a_rejected_result_write_not_recorded_is_saved_and_restored(self):
        _write_partial(self.root)
        written, output = self.persist(
            'DEVELOPER_RESULT_PERSISTENCE_REJECTED', 'DEVELOPER_OUTCOME_UNKNOWN',
            error_cause='TASK_STORE_BUSY', result_recorded=False)
        self.assert_saved_and_restored()
        self.assertEqual(written['state'], 'DEVELOPER_OUTCOME_UNKNOWN')
        self.assertEqual(written['error_code'], 'DEVELOPER_RESULT_PERSISTENCE_REJECTED')
        # The store's fixed refusal code is kept, as before #3781.
        self.assertEqual(written['error_cause'], 'TASK_STORE_BUSY')
        self.assertNotIn(ADDED_LINE, output)

    def test_a_rejected_result_write_in_doubt_or_unconfirmed_keeps_every_write(self):
        # Security review v92 F2: the writes are kept, so the record carries
        # the dirty-after-failure cause; error_code still names the refusal.
        for recorded, cleanup in ((None, 'CONFIRMED'), (False, 'UNKNOWN'), (False, None)):
            with self.subTest(recorded=recorded, cleanup=cleanup):
                self.store.record['developer'] = copy.deepcopy(self.developer)
                self.store.writes.clear()
                _write_partial(self.root)
                written, _output = self.persist(
                    'DEVELOPER_RESULT_PERSISTENCE_REJECTED', 'DEVELOPER_OUTCOME_UNKNOWN',
                    cleanup_status=cleanup, error_cause='TASK_STORE_BUSY',
                    result_recorded=recorded)
                self.assert_writes_kept()
                self.assertEqual(written['error_code'],
                                 'DEVELOPER_RESULT_PERSISTENCE_REJECTED')
                self.assertEqual(written['error_cause'], DIRTY)

    def test_a_rejected_result_write_whose_settle_fails_names_the_dirty_cause(self):
        # Security review v92 F2: a refused save, a failed restore or a moved
        # head after a rejected result write leaves the D6 dirty; the record
        # says so instead of the store's refusal code.
        def refused_save(*_args, **_kwargs):
            raise OSError('synthetic save failure')

        def failed_restore(*_args):
            raise partial_restore._Refused

        for label, target, effect in (
                ('save refused', '_save', refused_save),
                ('restore failed', '_restore_one', failed_restore)):
            with self.subTest(label=label):
                self.store.record['developer'] = copy.deepcopy(self.developer)
                self.store.writes.clear()
                _write_partial(self.root)
                with patch.object(partial_restore, target, side_effect=effect):
                    written, output = self.persist(
                        'DEVELOPER_RESULT_PERSISTENCE_REJECTED',
                        'DEVELOPER_OUTCOME_UNKNOWN', error_cause='TASK_STORE_BUSY',
                        result_recorded=False)
                self.assertIn(ADDED_LINE, Path(self.root, CHANGED).read_text())
                self.assertTrue(Path(self.root, CREATED).is_file())
                self.assertEqual(written['state'], 'DEVELOPER_OUTCOME_UNKNOWN')
                self.assertEqual(written['error_code'],
                                 'DEVELOPER_RESULT_PERSISTENCE_REJECTED')
                self.assertEqual(written['error_cause'], DIRTY)
                self.assertNotIn(ADDED_LINE, output)
                if self.saved.exists():
                    self.saved.unlink()

    # Security review v92 F1: a D6 session refusal or an unexpected fault
    # after the route returned is recorded DEVELOPER_OUTCOME_UNKNOWN, but the
    # run has ended and its result is known not to be recorded; with
    # confirmed cleanup it is saved and restored like any ended run.
    def test_an_unknown_outcome_after_the_result_returned_is_saved_and_restored(self):
        for code in ('DEVELOPER_GW_AGENT_D6_SESSION_REFUSED',
                     'DEVELOPER_GW_AGENT_D6_BIND_NATIVE_SESSION_HELPER_UNAVAILABLE',
                     'DEVELOPER_RESULT_UNKNOWN'):
            with self.subTest(code=code):
                self.store.record['developer'] = copy.deepcopy(self.developer)
                self.store.writes.clear()
                if self.saved.exists():
                    self.saved.unlink()
                _write_partial(self.root)
                written, output = self.persist(code, 'DEVELOPER_OUTCOME_UNKNOWN',
                                               result_recorded=False)
                self.assert_saved_and_restored()
                self.assertEqual(written['state'], 'DEVELOPER_OUTCOME_UNKNOWN')
                self.assertEqual(written['error_code'], code)
                self.assertNotIn('error_cause', written)
                self.assertNotIn(ADDED_LINE, output)

    def test_an_unknown_outcome_after_the_result_without_confirmed_cleanup_keeps_writes(self):
        for cleanup in ('UNKNOWN', None):
            with self.subTest(cleanup=cleanup):
                self.store.record['developer'] = copy.deepcopy(self.developer)
                self.store.writes.clear()
                _write_partial(self.root)
                written, _output = self.persist(
                    'DEVELOPER_GW_AGENT_D6_SESSION_REFUSED', 'DEVELOPER_OUTCOME_UNKNOWN',
                    cleanup_status=cleanup, result_recorded=False)
                self.assert_writes_kept()
                self.assertEqual(written['error_cause'], DIRTY)

    def test_an_interruption_after_the_result_returned_keeps_every_write(self):
        _write_partial(self.root)
        written, _output = self.persist('DEVELOPER_INTERRUPTED', 'DEVELOPER_OUTCOME_UNKNOWN',
                                        interrupted=True, result_recorded=False)
        self.assert_writes_kept()
        self.assertEqual(written['error_cause'], DIRTY)

    def test_a_recorded_result_is_never_restored(self):
        # The hook itself refuses to restore a recorded result.
        _write_partial(self.root)
        for code in ('DEVELOPER_RESULT_PERSISTENCE_REJECTED', 'DEVELOPER_GW_AGENT_TIMEOUT'):
            with self.subTest(code=code):
                cause = self.hook()('DEVELOPER_UNAVAILABLE', code, 'CONFIRMED', True)
                self.assertEqual(cause, DIRTY)
                self.assert_writes_kept()

    def test_result_recorded_reads_the_saved_record(self):
        read = submission_cli._gw_agent_result_recorded
        task = self.store.get(TASK_ID)
        self.assertIs(read(self.store, task, self.developer), True)
        self.assertIs(read(self.store, task, dict(self.developer, state='DEVELOPER_RESPONDED')),
                      False)

        class _Unreadable:
            def get(self, _task_id):
                raise LLMToolError('store unavailable')

        self.assertIsNone(read(_Unreadable(), task, self.developer))

    def test_a_clean_unknown_outcome_carries_no_dirty_cause(self):
        written, _output = self.persist('DEVELOPER_RESULT_UNKNOWN',
                                        'DEVELOPER_OUTCOME_UNKNOWN')
        self.assertNotIn('error_cause', written)
        self.assertEqual(self.status(), '')

    def test_run_ended_table(self):
        rejected = 'DEVELOPER_RESULT_PERSISTENCE_REJECTED'
        for state, code, recorded, ended in (
                ('DEVELOPER_UNAVAILABLE', 'DEVELOPER_GW_AGENT_BUDGET_EXCEEDED', None, True),
                ('DEVELOPER_UNAVAILABLE',
                 'DEVELOPER_GW_AGENT_BUDGET_EXCEEDED_OUTPUT_TRUNCATED', None, True),
                ('DEVELOPER_UNAVAILABLE', 'DEVELOPER_GW_AGENT_OUTPUT_INVALID', None, True),
                # Formal review at 36e2b99a: a timeout with confirmed cleanup ended.
                ('DEVELOPER_UNAVAILABLE', 'DEVELOPER_GW_AGENT_TIMEOUT', None, True),
                ('DEVELOPER_UNAVAILABLE', 'DEVELOPER_GW_AGENT_COLLECT_FAILED', None, True),
                ('DEVELOPER_UNAVAILABLE', 'DEVELOPER_GW_AGENT_TIMEOUT', True, False),
                ('DEVELOPER_OUTCOME_UNKNOWN', 'DEVELOPER_RESULT_UNKNOWN', None, False),
                ('DEVELOPER_OUTCOME_UNKNOWN', 'DEVELOPER_INTERRUPTED', None, False),
                ('DEVELOPER_OUTCOME_UNKNOWN', rejected, False, True),
                ('DEVELOPER_OUTCOME_UNKNOWN', rejected, None, False),
                ('DEVELOPER_OUTCOME_UNKNOWN', rejected, True, False),
                ('DEVELOPER_OUTCOME_UNKNOWN', rejected, 0, False),
                # Security review v92 F1: after the route returned, the result
                # is known not recorded (False); the run ended, whatever state.
                ('DEVELOPER_OUTCOME_UNKNOWN', 'DEVELOPER_GW_AGENT_D6_SESSION_REFUSED',
                 False, True),
                ('DEVELOPER_OUTCOME_UNKNOWN', 'DEVELOPER_RESULT_UNKNOWN', False, True),
                ('DEVELOPER_UNAVAILABLE', 'DEVELOPER_GW_AGENT_AUDIT_INVALID', False, True),
                ('DEVELOPER_OUTCOME_UNKNOWN', 'DEVELOPER_GW_AGENT_D6_SESSION_REFUSED',
                 None, False),
                # An interruption never restores.
                ('DEVELOPER_OUTCOME_UNKNOWN', 'DEVELOPER_INTERRUPTED', False, False)):
            with self.subTest(state=state, code=code, recorded=recorded):
                self.assertIs(submission_cli._gw_agent_run_ended(
                    state, code, 'CONFIRMED', recorded), ended)
                # Security review v91 F1: without confirmed cleanup, no code
                # is proof that the run ended.
                for cleanup in (None, 'UNKNOWN', 'confirmed', True):
                    self.assertIs(submission_cli._gw_agent_run_ended(
                        state, code, cleanup, recorded), False)
                self.assertIs(submission_cli._gw_agent_run_ended(state, code), False)

    def test_cleanup_status_is_read_only_from_confirmed_execution_facts(self):
        read = submission_cli._gw_agent_cleanup_status
        self.assertEqual(read(_injected_run(self.root)), 'CONFIRMED')
        self.assertEqual(read(_injected_run(self.root, 'UNKNOWN')), 'UNKNOWN')
        self.assertEqual(read(_injected_run(self.root, None)), 'UNKNOWN')
        self.assertEqual(read(object()), 'UNKNOWN')
        # #3781: without facts on the refusal, the run's own proof decides;
        # facts on the refusal always win.
        self.assertEqual(read(_injected_run(self.root, None), 'CONFIRMED'), 'CONFIRMED')
        self.assertEqual(read(_injected_run(self.root, None), 'UNKNOWN'), 'UNKNOWN')
        self.assertEqual(read(_injected_run(self.root, None), True), 'UNKNOWN')
        self.assertEqual(read(_injected_run(self.root, 'UNKNOWN'), 'CONFIRMED'), 'UNKNOWN')
        self.assertEqual(read(_injected_run(self.root), 'UNKNOWN'), 'CONFIRMED')
        self.assertEqual(read(object(), 'CONFIRMED'), 'CONFIRMED')

    def test_runner_cleanup_is_reset_at_launch_and_read_from_the_invocation_runner(self):
        # Security review v91 (HEAD 463b7565) F1: the proof is read from this
        # invocation's own runner, never from the shared default runner.
        shared = submission_cli._route_base._default_runner
        saved = getattr(shared, 'last_cleanup_status', None)
        self.addCleanup(setattr, shared, 'last_cleanup_status', saved)
        runner = submission_cli._gw_agent_invocation_runner()
        self.assertIsNot(runner, shared)
        self.assertEqual(runner.last_cleanup_status, 'UNKNOWN')
        runner.last_cleanup_status = 'CONFIRMED'
        self.assertEqual(submission_cli._gw_agent_runner_cleanup(runner), 'CONFIRMED')
        submission_cli._gw_agent_runner_reset_cleanup(runner)
        self.assertEqual(runner.last_cleanup_status, 'UNKNOWN')
        self.assertEqual(submission_cli._gw_agent_runner_cleanup(runner), 'UNKNOWN')
        # A concurrent route confirming the shared status proves nothing here.
        shared.last_cleanup_status = 'CONFIRMED'
        self.assertEqual(submission_cli._gw_agent_runner_cleanup(runner), 'UNKNOWN')
        runner.last_cleanup_status = 'confirmed'
        self.assertEqual(submission_cli._gw_agent_runner_cleanup(runner), 'UNKNOWN')
        self.assertEqual(submission_cli._gw_agent_runner_cleanup(object()), 'UNKNOWN')

    def test_invocation_runner_records_its_cleanup_only_on_itself(self):
        # The invocation runner runs the default runner's own code; its
        # finally writes the lifecycle cleanup to this runner, and neither the
        # shared default runner nor another invocation's runner changes.
        shared = submission_cli._route_base._default_runner
        saved = getattr(shared, 'last_cleanup_status', None)
        self.addCleanup(setattr, shared, 'last_cleanup_status', saved)
        shared.last_cleanup_status = 'shared-sentinel'
        runner = submission_cli._gw_agent_invocation_runner()
        other = submission_cli._gw_agent_invocation_runner()
        self.assertIs(runner.__code__, shared.__code__)
        env = dict(os.environ)
        code, out, _err = runner([sys.executable, '-c', 'print(7)'], self.root, env, 30)
        self.assertEqual((code, out.strip()), (0, b'7'))
        self.assertEqual(runner.last_cleanup_status, 'CONFIRMED')
        self.assertEqual(other.last_cleanup_status, 'UNKNOWN')
        self.assertEqual(shared.last_cleanup_status, 'shared-sentinel')
        # A timeout raises after the runner killed and confirmed the process.
        with self.assertRaises(TimeoutError):
            other([sys.executable, '-c', 'import time; time.sleep(30)'], self.root, env, 0.3)
        self.assertEqual(other.last_cleanup_status, 'CONFIRMED')
        self.assertEqual(shared.last_cleanup_status, 'shared-sentinel')

    def test_invocation_runner_without_a_plain_default_runner_never_confirms(self):
        calls = []

        class _Callable:
            last_cleanup_status = 'CONFIRMED'

            def __call__(self, *args, **kwargs):
                calls.append(args)
                return 0, b'', b''

        with patch.object(submission_cli._route_base, '_default_runner', _Callable()):
            runner = submission_cli._gw_agent_invocation_runner()
        self.assertEqual(runner('argv', 'cwd', {}, 1), (0, b'', b''))
        self.assertEqual(len(calls), 1)
        self.assertEqual(runner.last_cleanup_status, 'UNKNOWN')

    # Security review v91 F1: a refusal without confirmed process cleanup
    # (the child may still be writing) keeps every write and names the cause.
    def test_a_refusal_without_confirmed_cleanup_keeps_every_write(self):
        for cleanup in ('UNKNOWN', None):
            with self.subTest(cleanup=cleanup):
                self.store.record['developer'] = copy.deepcopy(self.developer)
                self.store.writes.clear()
                written, output = self.refuse(_injected_run(self.root, cleanup))
                self.assert_writes_kept()
                self.assertEqual(written['state'], 'DEVELOPER_UNAVAILABLE')
                self.assertEqual(written['error_code'],
                                 'DEVELOPER_GW_AGENT_BUDGET_EXCEEDED_OUTPUT_TRUNCATED')
                self.assertEqual(written['error_cause'], DIRTY)
                self.assertNotIn(ADDED_LINE, output)

    def test_output_too_large_while_the_child_runs_is_never_restored(self):
        # base._default_runner raises this while reading a still-running
        # child; its lifecycle cleanup can then be UNKNOWN.
        _write_partial(self.root)
        exc = RouteError('ROUTE_OUTPUT_TOO_LARGE')
        exc.execution_facts = _execution_facts('UNKNOWN')
        written, _output = self.refuse(exc)
        self.assert_writes_kept()
        self.assertEqual(written['state'], 'DEVELOPER_UNAVAILABLE')
        self.assertEqual(written['error_cause'], DIRTY)

    def test_a_runner_failure_without_facts_is_never_restored(self):
        _write_partial(self.root)
        written, _output = self.refuse(RouteError(
            'GW_AGENT_RUNNER_FAILED', facts={'exception_type': 'OSError'}))
        self.assert_writes_kept()
        self.assertEqual(written['error_cause'], DIRTY)

    def test_a_returned_result_with_confirmed_cleanup_restores_a_later_refusal(self):
        # A refusal the delegate raises after the route returned carries no
        # execution facts; the returned result's confirmed cleanup is the proof.
        _write_partial(self.root)
        written, _output = self.refuse(RouteError('GW_AGENT_AUDIT_INVALID'),
                                       cleanup_status='CONFIRMED')
        self.assertEqual(self.status(), '')
        self.assertTrue(self.saved.exists())
        self.assertNotIn('error_cause', written)

    def test_a_returned_result_without_confirmed_cleanup_keeps_every_write(self):
        _write_partial(self.root)
        written, _output = self.refuse(RouteError('GW_AGENT_AUDIT_INVALID'),
                                       cleanup_status='UNKNOWN')
        self.assert_writes_kept()
        self.assertEqual(written['error_cause'], DIRTY)

    def test_a_failure_write_without_cleanup_proof_keeps_every_write(self):
        _injected_run(self.root)
        written, _output = self.persist('DEVELOPER_GW_AGENT_BUDGET_EXCEEDED',
                                        'DEVELOPER_UNAVAILABLE', cleanup_status=None)
        self.assert_writes_kept()
        self.assertEqual(written['error_cause'], DIRTY)

    # Acceptance 4: a failed restore deletes nothing more and names the cause.
    def test_a_failed_restore_deletes_nothing_more(self):
        real = partial_restore._restore_one
        calls = []

        def first_fails(*args):
            calls.append(args[1])
            raise partial_restore._Refused

        with patch.object(partial_restore, '_restore_one', side_effect=first_fails):
            written, _output = self.refuse(_injected_run(self.root))
        self.assertEqual(len(calls), 1)
        self.assertIn(ADDED_LINE, Path(self.root, CHANGED).read_text())
        self.assertTrue(Path(self.root, CREATED).is_file())
        self.assertEqual(written['error_cause'], DIRTY)
        self.assertEqual(written['error_code'],
                         'DEVELOPER_GW_AGENT_BUDGET_EXCEEDED_OUTPUT_TRUNCATED')
        self.assertIs(partial_restore._restore_one, real)

    def test_a_restore_failing_midway_stops_there(self):
        real = partial_restore._restore_one
        done = []

        def second_fails(root_fd, parts, change, mode, blob):
            if done:
                raise partial_restore._Refused
            done.append('/'.join(parts))
            return real(root_fd, parts, change, mode, blob)

        with patch.object(partial_restore, '_restore_one', side_effect=second_fails):
            written, _output = self.refuse(_injected_run(self.root))
        # Paths are restored in sorted order: the created file first.
        self.assertEqual(done, [CREATED])
        self.assertFalse(Path(self.root, CREATED).exists())
        self.assertIn(ADDED_LINE, Path(self.root, CHANGED).read_text())
        self.assertEqual(written['error_cause'], DIRTY)

    def test_a_failed_save_restores_nothing(self):
        with patch.object(partial_restore, '_save', side_effect=OSError):
            written, _output = self.refuse(_injected_run(self.root))
        self.assert_writes_kept()
        self.assertEqual(written['error_cause'], DIRTY)

    # Acceptance 5: a change outside the write paths is never restored or removed.
    def test_a_change_outside_the_write_paths_is_never_touched(self):
        Path(self.root, OUTSIDE).write_text('outside changed by the run\n')
        Path(self.root, STRAY).write_text('stray file\n')
        self.refuse(_injected_run(self.root))
        self.assertEqual(Path(self.root, OUTSIDE).read_text(), 'outside changed by the run\n')
        self.assertEqual(Path(self.root, STRAY).read_text(), 'stray file\n')
        self.assertEqual(Path(self.root, CHANGED).read_text(), ORIGINAL)
        self.assertFalse(Path(self.root, CREATED).exists())
        self.assertEqual(sorted(self.status().splitlines()),
                         sorted([f' M {OUTSIDE}', f'?? {STRAY}']))
        diff = json.loads(self.saved.read_text())['diff']
        self.assertNotIn(OUTSIDE, diff)
        self.assertNotIn(STRAY, diff)

    # Acceptance 6: a diff the screen refuses, or one naming a path outside
    # the D6, is never saved, and nothing is deleted.
    def test_a_screen_refused_diff_is_not_saved_and_nothing_is_deleted(self):
        seen = []

        def refuse_screen(text):
            seen.append(text)
            return True

        with patch.object(partial_restore, '_emitted_sensitive', side_effect=refuse_screen):
            written, output = self.refuse(_injected_run(self.root))
        self.assertEqual(len(seen), 1)
        self.assertIn(ADDED_LINE, seen[0])      # the real diff reached the screen
        self.assert_writes_kept()
        self.assertEqual(written['error_cause'], DIRTY)
        self.assertNotIn(ADDED_LINE, output)

    # Security review v92 F1: binary content never reaches the saved diff in
    # an encoded form the screen cannot read; it is refused before the screen.
    def assert_binary_refused(self, output):
        self.assertIn(ADDED_LINE, Path(self.root, CHANGED).read_text(errors='replace'))
        self.assertTrue(Path(self.root, CREATED).is_file())
        self.assertFalse(self.saved.exists())
        self.assertFalse(self.saved.parent.exists() and any(self.saved.parent.iterdir()))
        self.assertNotIn('GIT binary patch', output)

    def test_a_binary_write_path_is_never_saved_or_restored(self):
        body = b'\x00\x01\x02 synthetic non-text body\n'
        for label, created in (('nul bytes', body), ('not utf-8', b'\xff\xfe\xfd plain\n')):
            with self.subTest(label=label):
                self.store.record['developer'] = copy.deepcopy(self.developer)
                self.store.writes.clear()
                _write_partial(self.root)
                Path(self.root, CREATED).write_bytes(created)
                screened = []
                with patch.object(partial_restore, '_emitted_sensitive',
                                  side_effect=lambda text: screened.append(text) or False):
                    written, output = self.refuse(_injected_run_keeping(self.root))
                self.assertEqual(screened, [])
                self.assertEqual(Path(self.root, CREATED).read_bytes(), created)
                self.assert_binary_refused(output)
                self.assertEqual(written['error_cause'], DIRTY)

    def test_a_changed_binary_write_path_is_never_saved_or_restored(self):
        _write_partial(self.root)
        changed = Path(self.root, CHANGED).read_bytes() + b'\x00 tail\n'
        Path(self.root, CHANGED).write_bytes(changed)
        written, output = self.refuse(_injected_run_keeping(self.root))
        self.assertEqual(Path(self.root, CHANGED).read_bytes(), changed)
        self.assert_binary_refused(output)
        self.assertEqual(written['error_cause'], DIRTY)

    def test_a_diff_git_treats_as_binary_is_never_saved(self):
        # A text file Git diffs as binary (a committed binary attribute) is
        # refused at the diff, so no binary patch is ever screened or saved.
        Path(self.root, '.gitattributes').write_text('*.py binary\n')
        _git(self.root, 'add', '.gitattributes')
        _git(self.root, 'commit', '-q', '-m', 'attributes')
        self.head = _git(self.root, 'rev-parse', 'HEAD').strip()
        self.developer = _dispatching(self.head)
        self.store.record['developer'] = copy.deepcopy(self.developer)
        screened = []
        with patch.object(partial_restore, '_emitted_sensitive',
                          side_effect=lambda text: screened.append(text) or False):
            written, output = self.refuse(_injected_run(self.root))
        self.assertEqual(screened, [])
        self.assert_binary_refused(output)
        self.assertEqual(written['error_cause'], DIRTY)

    def test_the_diff_is_never_asked_for_a_binary_patch(self):
        seen = []
        real = partial_restore._git

        def recording(root, args, **kwargs):
            seen.append(tuple(args))
            return real(root, args, **kwargs)

        with patch.object(partial_restore, '_git', side_effect=recording):
            self.refuse(_injected_run(self.root))
        diffs = [args for args in seen if args and args[0] == 'diff']
        self.assertEqual(len(diffs), 2)
        self.assertTrue(all('--binary' not in args for args in diffs))
        self.assertEqual(self.status(), '')

    def test_a_diff_naming_the_d6_root_is_not_saved(self):
        _injected_run(self.root)
        Path(self.root, CREATED).write_text('module at ' + self.root + '\n')
        written, output = self.persist('DEVELOPER_GW_AGENT_BUDGET_EXCEEDED',
                                       'DEVELOPER_UNAVAILABLE')
        self.assertTrue(Path(self.root, CREATED).is_file())
        self.assertIn(ADDED_LINE, Path(self.root, CHANGED).read_text())
        self.assertFalse(self.saved.exists())
        self.assertEqual(written['error_cause'], DIRTY)
        self.assertNotIn(self.root, output)

    def test_a_moved_head_is_never_restored(self):
        _injected_run(self.root)
        Path(self.root, OUTSIDE).write_text('committed elsewhere\n')
        _git(self.root, 'commit', '-q', '-m', 'moved', '--', OUTSIDE)
        written, _output = self.persist('DEVELOPER_GW_AGENT_BUDGET_EXCEEDED',
                                        'DEVELOPER_UNAVAILABLE')
        self.assertIn(ADDED_LINE, Path(self.root, CHANGED).read_text())
        self.assertTrue(Path(self.root, CREATED).is_file())
        self.assertEqual(written['error_cause'], DIRTY)

    def test_settle_never_raises_and_returns_only_the_fixed_code(self):
        _injected_run(self.root)
        for root in (None, 'relative/path', str(Path(self.base) / 'missing')):
            with self.subTest(root=root):
                self.assertEqual(partial_restore.settle(
                    self.store, task_id=TASK_ID, assignment_id=ASSIGNMENT_ID, root=root,
                    start_head=self.head, write_paths=WRITE_PATHS, restore=True), DIRTY)
        self.assert_writes_kept()


class DelegateWiringTests(unittest.TestCase):
    """The delegate gives the writer the hook only once the run may launch."""

    def test_delegate_sets_the_hook_before_the_run_and_clears_it_after(self):
        source = inspect.getsource(submission_cli.run_task_gw_agent_delegate)
        hook = source.index('partial_hook = _gw_agent_partial_hook(')
        self.assertLess(source.index('partial_hook = None'), hook)
        self.assertLess(hook, source.index('result = _run_local_developer_route('))
        self.assertLess(source.index('result = _run_local_developer_route('),
                        source.index('partial_restore=partial_hook)'))
        self.assertLess(source.index('partial_restore=partial_hook)'),
                        source.rindex('partial_hook = None'))
        # #3781 formal review at 36e2b99a, finding 3: the hook stays armed
        # through the result write; a rejected write reads whether the result
        # was recorded and passes that to the writer; the hook is cleared only
        # once the result is recorded (or the write was interrupted).
        write = source.index('developer=developer, completion=completion)')
        recorded = source.index('recorded = _gw_agent_result_recorded(store, task, developer)')
        rejected = source.index('return persist_failure(_GW_AGENT_RESULT_WRITE_REJECTED,')
        self.assertLess(write, recorded)
        self.assertLess(recorded, rejected)
        self.assertLess(rejected, source.index('result_recorded=recorded)'))
        self.assertEqual(source.count('partial_hook = None'), 3)
        self.assertLess(source.index('result_recorded=recorded)'),
                        source.rindex('partial_hook = None'))
        self.assertLess(source.rindex('partial_hook = None'),
                        source.index('return run_task_direct_result_event('))
        between = source[source.index('partial_restore=partial_hook)'):recorded]
        self.assertNotIn('partial_hook = None', between)
        self.assertIn("kwargs.setdefault('partial_restore', partial_hook)", source)

    def test_delegate_passes_the_returned_cleanup_proof_only_after_the_run(self):
        # Security review v91 F1: the returned result's cleanup proof is read
        # only after the route returned, and reaches the route refusal writer.
        source = inspect.getsource(submission_cli.run_task_gw_agent_delegate)
        self.assertLess(source.index('run_cleanup = None'), source.index('result = _run_local_developer_route('))
        assigned = source.index("run_cleanup = getattr(result, 'cleanup_status', None)")
        self.assertLess(source.index('result = _run_local_developer_route('), assigned)
        self.assertLess(assigned, source.index('cleanup_status=run_cleanup,'))
        self.assertLess(source.index('cleanup_status=run_cleanup,'),
                        source.index('partial_restore=partial_hook)'))
        # #3781 finding 1/2: a launched run that raised is judged by its
        # runner's own cleanup proof, and every failure branch gets that proof.
        raised = source.index('run_cleanup = _gw_agent_runner_cleanup(process_runner)')
        self.assertLess(source.index('result = _run_local_developer_route('), raised)
        self.assertLess(raised, assigned)
        self.assertIn("kwargs.setdefault('cleanup_status', run_cleanup)", source)
        self.assertLess(source.index('run_cleanup = None'),
                        source.index('def persist_failure('))
        # Security review v91 (HEAD 463b7565) F1: one runner per invocation,
        # made before the launch and given to run_route.
        self.assertEqual(source.count('process_runner = _gw_agent_invocation_runner()'), 1)
        made = source.index('process_runner = _gw_agent_invocation_runner()')
        self.assertLess(made, source.index('def on_launch():'))
        self.assertIn("{'runner': process_runner} if route_runner is None else {}", source)
        self.assertLess(source.index("{'runner': process_runner}"),
                        source.index('result = _run_local_developer_route('))
        self.assertNotIn('_route_base._default_runner', source)

    def test_every_failure_before_the_result_write_passes_an_unrecorded_result(self):
        # Security review v92 F1 and formal review at 908d9931 F1: no result
        # is recorded before the result write, whether the route returned or
        # raised. Every failure writer the delegate reaches before that write
        # gets result_recorded=False (one fact, never reassigned), so a D6
        # session refusal, a route refusal and an unexpected fault inside or
        # after run_route all settle by the run's cleanup proof alone.
        source = inspect.getsource(submission_cli.run_task_gw_agent_delegate)
        self.assertNotIn('run_returned', source)
        self.assertEqual(source.count('no_result_recorded = '), 1)
        self.assertIn('no_result_recorded = False\n', source)
        self.assertLess(source.index('no_result_recorded = False'),
                        source.index('def persist_failure('))
        self.assertIn("kwargs.setdefault('result_recorded', no_result_recorded)", source)
        self.assertIn('result_recorded=no_result_recorded,', source)
        # The rejected result write still passes what it read from the store.
        self.assertIn('result_recorded=recorded)', source)
        self.assertLess(source.index('result_recorded=no_result_recorded,'),
                        source.index('result_recorded=recorded)'))

    def test_hook_is_armed_only_at_the_launch_boundary(self):
        # A refusal before run_route's launch boundary never calls on_launch,
        # so its failure record keeps main's fields (no restore step and no
        # dirty cause code); test_retry_start_gw_3495_b2c pins those fields.
        source = inspect.getsource(submission_cli.run_task_gw_agent_delegate)
        launch = source.index('def on_launch():')
        hook = source.index('partial_hook = _gw_agent_partial_hook(')
        self.assertLess(launch, source.index('nonlocal partial_hook'))
        self.assertLess(source.index('nonlocal partial_hook'), hook)
        self.assertLess(hook, source.index('_gw_agent_runner_reset_cleanup(process_runner)'))
        self.assertLess(source.index('_gw_agent_runner_reset_cleanup(process_runner)'),
                        source.index('_record_gw_agent_skill_not_delivered(task)'))
        self.assertIn('on_launch=on_launch)', source)
        self.assertEqual(source.count('partial_hook = _gw_agent_partial_hook('), 1)

    def test_writer_without_a_hook_is_unchanged(self):
        signature = inspect.signature(submission_cli._persist_gw_agent_failure)
        self.assertIsNone(signature.parameters['partial_restore'].default)
        signature = inspect.signature(submission_cli._persist_gw_agent_route_refusal)
        self.assertIsNone(signature.parameters['partial_restore'].default)


if __name__ == '__main__':
    unittest.main()
