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

    def persist(self, error_code, state, cleanup_status='CONFIRMED'):
        out = io.StringIO()
        with redirect_stdout(out):
            code = submission_cli._persist_gw_agent_failure(
                self.store, self.store.get(TASK_ID), copy.deepcopy(self.developer),
                copy.deepcopy(self.developer), error_code, state=state,
                partial_restore=self.hook(), cleanup_status=cleanup_status)
        self.assertEqual(code, 1)
        return self.store.record['developer'], out.getvalue()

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
        for code, state in (('DEVELOPER_INTERRUPTED', 'DEVELOPER_OUTCOME_UNKNOWN'),
                            ('DEVELOPER_GW_AGENT_TIMEOUT', 'DEVELOPER_UNAVAILABLE')):
            with self.subTest(code=code):
                self.store.record['developer'] = copy.deepcopy(self.developer)
                self.store.writes.clear()
                _injected_run(self.root)
                written, _output = self.persist(code, state)
                self.assert_writes_kept()
                self.assertEqual(written['error_cause'], DIRTY)

    def test_a_clean_unknown_outcome_carries_no_dirty_cause(self):
        written, _output = self.persist('DEVELOPER_RESULT_UNKNOWN',
                                        'DEVELOPER_OUTCOME_UNKNOWN')
        self.assertNotIn('error_cause', written)
        self.assertEqual(self.status(), '')

    def test_run_ended_table(self):
        for state, code, ended in (
                ('DEVELOPER_UNAVAILABLE', 'DEVELOPER_GW_AGENT_BUDGET_EXCEEDED', True),
                ('DEVELOPER_UNAVAILABLE',
                 'DEVELOPER_GW_AGENT_BUDGET_EXCEEDED_OUTPUT_TRUNCATED', True),
                ('DEVELOPER_UNAVAILABLE', 'DEVELOPER_GW_AGENT_OUTPUT_INVALID', True),
                ('DEVELOPER_UNAVAILABLE', 'DEVELOPER_GW_AGENT_TIMEOUT', False),
                ('DEVELOPER_OUTCOME_UNKNOWN', 'DEVELOPER_RESULT_UNKNOWN', False),
                ('DEVELOPER_OUTCOME_UNKNOWN', 'DEVELOPER_INTERRUPTED', False)):
            with self.subTest(state=state, code=code):
                self.assertIs(
                    submission_cli._gw_agent_run_ended(state, code, 'CONFIRMED'), ended)
                # Security review v91 F1: without confirmed cleanup, no code
                # is proof that the run ended.
                for cleanup in (None, 'UNKNOWN', 'confirmed', True):
                    self.assertIs(
                        submission_cli._gw_agent_run_ended(state, code, cleanup), False)
                self.assertIs(submission_cli._gw_agent_run_ended(state, code), False)

    def test_cleanup_status_is_read_only_from_confirmed_execution_facts(self):
        read = submission_cli._gw_agent_cleanup_status
        self.assertEqual(read(_injected_run(self.root)), 'CONFIRMED')
        self.assertEqual(read(_injected_run(self.root, 'UNKNOWN')), 'UNKNOWN')
        self.assertEqual(read(_injected_run(self.root, None)), 'UNKNOWN')
        self.assertEqual(read(object()), 'UNKNOWN')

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
        self.assertLess(hook, source.index('result = execute('))
        self.assertLess(source.index('result = execute('),
                        source.index('partial_restore=partial_hook)'))
        self.assertLess(source.index('partial_restore=partial_hook)'),
                        source.rindex('partial_hook = None'))
        self.assertLess(source.rindex('partial_hook = None'),
                        source.index("'DEVELOPER_RESULT_PERSISTENCE_REJECTED'"))
        self.assertIn("kwargs.setdefault('partial_restore', partial_hook)", source)

    def test_delegate_passes_the_returned_cleanup_proof_only_after_the_run(self):
        # Security review v91 F1: the returned result's cleanup proof is read
        # only after the route returned, and reaches the route refusal writer.
        source = inspect.getsource(submission_cli.run_task_gw_agent_delegate)
        self.assertLess(source.index('run_cleanup = None'), source.index('result = execute('))
        assigned = source.index("run_cleanup = getattr(result, 'cleanup_status', None)")
        self.assertLess(source.index('result = execute('), assigned)
        self.assertLess(assigned, source.index('cleanup_status=run_cleanup,'))
        self.assertLess(source.index('cleanup_status=run_cleanup,'),
                        source.index('partial_restore=partial_hook)'))

    def test_hook_is_armed_only_at_the_launch_boundary(self):
        # A refusal before run_route's launch boundary never calls on_launch,
        # so its failure record keeps main's fields (no restore step and no
        # dirty cause code); test_retry_start_gw_3495_b2c pins those fields.
        source = inspect.getsource(submission_cli.run_task_gw_agent_delegate)
        launch = source.index('def on_launch():')
        hook = source.index('partial_hook = _gw_agent_partial_hook(')
        self.assertLess(launch, source.index('nonlocal partial_hook'))
        self.assertLess(source.index('nonlocal partial_hook'), hook)
        self.assertLess(hook, source.index('_record_gw_agent_skill_not_delivered(task)'))
        self.assertIn('on_launch=on_launch)', source)
        self.assertEqual(source.count('partial_hook = _gw_agent_partial_hook('), 1)

    def test_writer_without_a_hook_is_unchanged(self):
        signature = inspect.signature(submission_cli._persist_gw_agent_failure)
        self.assertIsNone(signature.parameters['partial_restore'].default)
        signature = inspect.signature(submission_cli._persist_gw_agent_route_refusal)
        self.assertIsNone(signature.parameters['partial_restore'].default)


if __name__ == '__main__':
    unittest.main()
