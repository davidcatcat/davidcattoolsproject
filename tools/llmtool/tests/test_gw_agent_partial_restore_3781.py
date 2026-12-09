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


def _injected_run(root):
    """The stand-in gateway: one write path changed, one created, then budget-exceeded."""
    lines = ORIGINAL.splitlines(keepends=True)
    lines[2:4] = []                                   # 2 removed lines
    lines[4:4] = [f'{ADDED_LINE} {index}\n' for index in range(5)]   # 5 added lines
    Path(root, CHANGED).write_text(''.join(lines))
    Path(root, CREATED).write_text('new module body\n')
    return RouteError('GW_AGENT_BUDGET_EXCEEDED',
                      facts={'gateway_code': 'OUTPUT_TRUNCATED'})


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

    def refuse(self, exc):
        out = io.StringIO()
        with redirect_stdout(out):
            code = submission_cli._persist_gw_agent_route_refusal(
                self.store, self.store.get(TASK_ID), copy.deepcopy(self.developer),
                copy.deepcopy(self.developer), exc, owner_gate_denied=False, route=None,
                partial_restore=self.hook())
        self.assertEqual(code, 1)
        self.assertEqual(len(self.store.writes), 1)
        return self.store.record['developer'], out.getvalue()

    def persist(self, error_code, state):
        out = io.StringIO()
        with redirect_stdout(out):
            code = submission_cli._persist_gw_agent_failure(
                self.store, self.store.get(TASK_ID), copy.deepcopy(self.developer),
                copy.deepcopy(self.developer), error_code, state=state,
                partial_restore=self.hook())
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
                self.assertIs(submission_cli._gw_agent_run_ended(state, code), ended)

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
