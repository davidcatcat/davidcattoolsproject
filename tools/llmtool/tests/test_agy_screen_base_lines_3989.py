"""#3989: the AGY delegate reads the base lines the diff screen needs.

The screen releases a keyword-shaped added line only when Python syntax proves
it is plain code, and that proof needs the file's unchanged lines at the Task's
base. The AGY delegate hands the screen the same base-revision reader as the
OpenCode route.

Test data rule (Owner #763 A): this is a test of the sensitive screen. Every
value is synthetic plain code assembled at run time; no credential is used.
"""

import copy
import sys
import tempfile
import unittest
from argparse import Namespace
from contextlib import ExitStack
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from llmtool import high_debug, task_submission_cli
from llmtool.task_store import TaskStoreConflict

KW = 'to' + 'ken'
VALUE = 'zq' + 'xv' * 6
PY = 'pkg/mod.py'
HEAD = 'd' * 40
SOURCE = (
    '"""Module docstring."""\n'
    '\n'
    'def load(other):\n'
    '    return other\n'
    '\n'
    '\n'
    'def run(other):\n'
    '    first = load(other)\n'
    '    return first\n'
)


def _insert_diff(source, at, added, path=PY):
    """Git-shaped diff adding ``added`` after source line ``at``, 3 context lines."""
    old = source.split('\n')[:-1]
    before, after = old[max(0, at - 3):at], old[at:at + 3]
    start = at - len(before) + 1
    context = len(before) + len(after)
    return (f'diff --git a/{path} b/{path}\n--- a/{path}\n+++ b/{path}\n'
            f'@@ -{start},{context} +{start},{context + len(added)} @@\n'
            + ''.join(' ' + line + '\n' for line in before)
            + ''.join('+' + line + '\n' for line in added)
            + ''.join(' ' + line + '\n' for line in after))


class _Store:
    """The Task store surface the AGY delegate and its screen record use."""

    def __init__(self, root, task):
        self.root = root
        self.task = task

    def task_ids(self):
        return [self.task['task_id']]

    def completion_d6_task_ids(self, _executor_task_id):
        return []

    def get(self, _task_id):
        return copy.deepcopy(self.task)

    def compare_and_update(self, _task_id, *, expected, **updates):
        if any(self.task.get(key) != value for key, value in expected.items()):
            raise TaskStoreConflict()
        self.task.update(copy.deepcopy(updates))
        return copy.deepcopy(self.task)

    def d6_bind_compare_and_update(self, _task_id, *, executor_task_id, expected, **updates):
        return self.compare_and_update(_task_id, expected=expected, **updates)

    def prepare_direct_dispatch(self, _task_id, *, expected_developer, developer):
        return self.compare_and_update(
            _task_id, expected={'developer': expected_developer},
            developer=dict(developer, dispatch_boundary='PREPARED'))

    def authorize_direct_spawn(self, _task_id, *, expected_developer):
        return self.compare_and_update(
            _task_id, expected={'developer': expected_developer},
            developer=dict(expected_developer, dispatch_boundary='STARTING'))


class AgyScreenBaseLinesTests(unittest.TestCase):
    def _run(self, diff, *, source=SOURCE, base_error=False):
        # A distinct Task id keeps this module independent of other tests that
        # use the same screen family in the shared temporary area.
        task_id = '9' * 32
        task = {
            'schema_version': 2, 'task_id': task_id, 'run_id': 'b' * 32,
            'state': 'PM_RESPONDED', 'response': 'PM response', 'request': 'AGY goal',
            'task_binding': {'contract_digest': 'c' * 64},
            'pm_assignment': {'route': 'agy', 'risk': 'LOW', 'goal': 'AGY goal',
                              'acceptance': ['the result is recorded']},
            'developer': None, 'completion': None,
        }
        temporary = tempfile.TemporaryDirectory()
        self.addCleanup(temporary.cleanup)
        sandbox = Path(temporary.name).resolve()
        # The screen record sits beside the store root, in the folder that
        # holds it. One level below the removed temporary folder keeps the
        # record and its history inside this test's own sandbox.
        root = sandbox / 'tasks'
        root.mkdir()
        store = _Store(root, task)
        snapshot = SimpleNamespace(root='/registered/root', common_dir='/repo/.git',
                                   branch='task-branch', head=HEAD, clean=True)
        registration = SimpleNamespace(
            task_id='executor-d6', trusted_agent_id='agy-developer',
            session_ref='session-ref', root=snapshot.root,
            common_dir=snapshot.common_dir, branch=snapshot.branch,
            source_sha=snapshot.head, result_sha=snapshot.head, native_session_id=None)
        result = SimpleNamespace(
            session_id=None, model='gemini-test', exit_code=0, summary='',
            stderr_excerpt=None, stdout_sha256='e' * 64, elapsed_ms=42,
            cleanup_status='CONFIRMED', usage=None)
        allowed = SimpleNamespace(allowed=True, reason_code='OWNER_ASSIGNMENT_MATCHED')
        git_calls = []

        def read_git(_root, argv, limit=None):
            git_calls.append((tuple(argv), limit))
            if base_error:
                raise OSError('base revision unavailable')
            if argv[0] == 'cat-file':
                return b''
            if argv[0] == 'show':
                return source.encode('utf-8')
            if argv[0] == 'ls-tree':
                return b'100644 blob ' + b'a' * 40 + b'\t' + PY.encode('utf-8')
            raise AssertionError('unexpected Git read')

        def route_runner(_route, _request, *, gate, on_launch, **_kwargs):
            decision = gate()
            if decision is False or getattr(decision, 'allowed', False) is not True:
                raise AssertionError('route gate refused')
            on_launch()
            return result

        boundary = SimpleNamespace(
            prepare=lambda *_args: ((), 'f' * 64),
            verify=lambda *_args, **_kwargs: {'verified': True, 'policy_sha256': 'f' * 64})
        args = Namespace(
            task_id=task_id, provider='agy', mode='direct', owner_ref=None,
            context_stdin=False, selection_source='PM',
            acceptance=['the result is recorded'],
            egress_basis='Approved non-sensitive Task context.',
            executor_task='executor-d6', read_path=[PY], write_path=[PY],
            repair_packet=None)

        # One static block: entering every patch on an ExitStack keeps this
        # below Python's statically nested block limit.
        with ExitStack() as stack:
            stack.enter_context(
                patch.object(task_submission_cli, '_delegate_timeout', return_value=60))
            stack.enter_context(
                patch.object(task_submission_cli.repair_policy, 'load_policy',
                             return_value={'repair_max': 5, 'test_fail_max': 5,
                                           'child_max': 3, 'replan_max': 1,
                                           'review_fail_max': 6, 'parent_debug_max': 3,
                                           'group_debug_max': 3,
                                           'waiting_notify_after_hours': 24}))
            stack.enter_context(
                patch.object(task_submission_cli, '_delegate_d6_binding',
                             return_value=(registration, snapshot)))
            stack.enter_context(
                patch.object(task_submission_cli.task_completion,
                             'validate_task_binding'))
            stack.enter_context(
                patch.object(task_submission_cli, '_reject_claude_reserved_d6'))
            stack.enter_context(
                patch.object(task_submission_cli.worker_dispatch, 'evaluate',
                             return_value=allowed))
            stack.enter_context(
                patch.object(task_submission_cli, '_assignment_paths',
                             return_value=([PY], [PY])))
            stack.enter_context(
                patch.object(task_submission_cli, '_validate_delegate_workflow_grants'))
            stack.enter_context(
                patch.object(task_submission_cli, 'load_route_config',
                             return_value={'routes': {'agy': {
                                 'executable': 'agy', 'default_model': 'gemini-test',
                                 'default_effort': 'high', 'denied_dirs': ['.gemini'],
                                 'state_dirs': {'policy': 'private-temp-only'}}}}))
            stack.enter_context(
                patch.object(task_submission_cli, '_agy_developer_profile',
                             return_value=('gemini-test', 'high')))
            stack.enter_context(
                patch.object(task_submission_cli.shutil, 'which',
                             return_value='/usr/bin/agy'))
            stack.enter_context(
                patch.object(task_submission_cli, 'for_platform',
                             return_value=boundary))
            stack.enter_context(
                patch.object(task_submission_cli, '_developer_card_prefix',
                             return_value=('', 'f' * 64)))
            stack.enter_context(
                patch.object(task_submission_cli, '_record_skill_delivery'))
            stack.enter_context(
                patch.object(task_submission_cli, 'resolve_route_max_diff_bytes',
                             return_value=1024 * 1024))
            stack.enter_context(
                patch.object(task_submission_cli, 'resolve_route_max_prompt_bytes',
                             return_value=5 * 1024 * 1024))
            stack.enter_context(
                patch.object(task_submission_cli, '_remote_receipt_test_policy',
                             return_value='LOCAL'))
            stack.enter_context(
                patch.object(task_submission_cli.task_completion,
                             'read_d6_registration', return_value=registration))
            stack.enter_context(
                patch.object(task_submission_cli.task_completion,
                             'bind_executor_task',
                             return_value=(registration, snapshot)))
            stack.enter_context(
                patch.object(task_submission_cli.task_completion,
                             'collect_git_snapshot', return_value=snapshot))
            stack.enter_context(
                patch.object(task_submission_cli.task_completion, '_worktree_diff',
                             return_value=([PY], diff.encode('utf-8'))))
            stack.enter_context(
                patch.object(task_submission_cli.task_completion, '_git',
                             side_effect=read_git))
            stack.enter_context(
                patch.object(task_submission_cli, '_task_view', return_value={}))
            stack.enter_context(
                patch.object(task_submission_cli, 'run_task_direct_result_event',
                             return_value=0))
            status = task_submission_cli.run_task_agy_delegate(
                args, store=store, route_runner=route_runner)
        return status, store.task, git_calls, root

    def test_plain_code_below_unchanged_lines_is_responded(self):
        diff = _insert_diff(SOURCE, 7, [f'    {KW} = load(first)'])
        status, task, git_calls, _root = self._run(diff)
        self.assertEqual(status, 0)
        self.assertEqual(task['developer']['state'], 'DEVELOPER_RESPONDED')
        self.assertIsNone(task['developer']['error_code'])
        self.assertEqual(task['developer']['artifact'], diff)
        self.assertIn((('show', f'{HEAD}:{PY}'), 8 * 1024 * 1024), git_calls)

    def test_quoted_value_is_refused_and_the_screen_record_has_no_text(self):
        diff = _insert_diff(SOURCE, 7, [f'    {KW} = "{VALUE}"'])
        status, task, _git_calls, root = self._run(diff)
        self.assertEqual(status, 1)
        self.assertEqual(task['developer']['state'], 'DEVELOPER_OUTPUT_REJECTED')
        self.assertEqual(task['developer']['error_code'], 'DEVELOPER_OUTPUT_SENSITIVE')
        record = high_debug._read_screen_record(
            task['task_id'], 'developer-output', root)
        self.assertIsNone(record['disposition'])
        self.assertEqual(record['source'], 'DEVELOPER_OUTPUT')
        self.assertNotIn(VALUE, repr(record))
        self.assertNotIn(f'{KW} = "{VALUE}"', repr(record))
        self.assertNotIn(VALUE, repr(task['developer']))
        for path in root.parent.rglob('*'):
            if path.is_file():
                text = path.read_text(encoding='utf-8', errors='replace')
                self.assertNotIn(VALUE, text)
                self.assertNotIn(f'{KW} = "{VALUE}"', text)

    def test_unreadable_base_lines_keep_the_refusal(self):
        diff = _insert_diff(SOURCE, 7, [f'    {KW} = load(first)'])
        status, task, git_calls, _root = self._run(diff, base_error=True)
        self.assertEqual(status, 1)
        self.assertEqual(task['developer']['state'], 'DEVELOPER_OUTPUT_REJECTED')
        self.assertEqual(task['developer']['error_code'], 'DEVELOPER_OUTPUT_SENSITIVE')
        self.assertTrue(git_calls)


if __name__ == '__main__':
    unittest.main()
